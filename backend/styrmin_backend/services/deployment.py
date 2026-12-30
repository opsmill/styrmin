from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Literal, overload
from uuid import UUID, uuid4

from fast_depends import Depends, inject
from loguru import logger
from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version
from prefect.states import format_exception

from styrmin_backend.agent.service.kubernetes.exceptions import CustomResourceNotFound
from styrmin_backend.agent.service.kubernetes.primitives import patch_custom_resource
from styrmin_backend.agent.service.kubernetes.utils import get_kubernetes_reference
from styrmin_backend import config as styrmin_config
from styrmin_backend.context.exceptions import InvalidDeploymentContextError
from styrmin_backend.context.models.components import (
    driver_version_label,
    parse_stored_replica_declaration,
)
from styrmin_backend.context.validators import validate_deployment_config
from styrmin_backend.domain import steps
from styrmin_backend.domain.models import (
    Component,
    Deployment,
    DeploymentState,
    StepParent,
    Task,
    TaskStatus,
    TaskType,
)
from styrmin_backend.domain.utils import (
    generate_deployment_name,
    validate_deployment_name,
)
from styrmin_backend.context.models.config import (
    ClusterConfig,
    DedicatedIngressConfig,
    EnvironmentConfig,
)
from styrmin_backend.db.models import (
    ApplicationDriver,
    ApplicationDriverVersion,
    ComponentConfig,
)
from styrmin_backend.operator.config import CRD_GROUP, CRD_PLURAL, CRD_VERSION
from styrmin_backend.services.container_overrides.exceptions import (
    UnknownComponentContainerOverrideError,
)
from styrmin_backend.services.container_overrides.validator import (
    validate_container_override,
)
from styrmin_backend.services.env_vars.exceptions import (
    ComponentContainerNotDeclaredError,
    ComponentContainerSlot,
    UnknownComponentEnvVarError,
)
from styrmin_backend.services.env_vars.validator import validate_env_vars_dict
from styrmin_backend.services.driver.exceptions import ActionNotRegisteredError
from styrmin_backend.services.driver.hooks import resolve_upgrade_hooks
from styrmin_backend.services.image_overrides.reference import validate_reference
from styrmin_backend.services.image_overrides.validator import (
    prevalidate_image_overrides,
    validate_image_override_targets,
)
from styrmin_backend.services.exceptions import (
    ApplicationDriverNotFoundError,
    DeploymentNameConflictError,
    DeploymentNameValidationError,
    DeploymentNotFoundError,
    DeploymentRestoringError,
    DeploymentRolloutInProgressError,
    DriverVersionNotFoundError,
    EnvironmentNotFoundError,
    IngressControllerNotHealthyError,
    InvalidContextError,
    InvalidVersionError,
    InvalidVersionSyntaxError,
)
from styrmin_backend.services.ingress_controller.driver import INTERNAL_DRIVER_NAME
from styrmin_backend.services.parameters import (
    parse_parameter_definitions,
    validate_parameter_values,
)
from styrmin_backend.services.parameters.retired import drop_retired_parameters
from styrmin_backend.services.reconciliation import (
    apply_state,
    generate_instance_from_deployment,
)
from styrmin_backend.services.replicas.validator import (
    has_replica_overrides,
    validate_replica_overrides,
)
from styrmin_backend.services.resources.validator import (
    validate_effective_resource_limits,
    validate_level_resource_limits,
    validate_submitted_resources,
)
from styrmin_backend.services.service_ingress.validator import (
    DeclaredService,
    has_service_ingress_overrides,
    validate_service_ingress_overrides,
)
from styrmin_backend.services.context import check_deployment_scheduling
from styrmin_backend.services.scheduling.references import bind_deployment_references
from deepdiff import DeepDiff

from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.domain.models import Instance, InstanceStatus
from styrmin_backend.services.driver.models.resources.services import (
    ServiceDefinition,
)
from styrmin_backend.services.services_discovery import (
    create_services_for_deployment,
    delete_services_for_deployment,
    parse_service_definitions,
    reconcile_services_on_upgrade,
    resolve_service_names,
)
from styrmin_backend.services.steps.recorder import (
    add_pending_steps,
    fail_step,
    open_step,
    succeed_step,
    supersede_operator_steps,
)
from styrmin_backend.services.steps.reads import check_starting_step
from styrmin_backend.services.unit_of_work import UnitOfWork
from styrmin_backend.workflows.dependency import get_manager
from styrmin_backend.workflows.manager import PrefectManager


def _validate_component_env_var_targets(
    deployment_config: dict | None,
    known_component_names: list[str],
    checked_against: str = "",
) -> None:
    """Reject ``config.components.<name>.env_vars`` targeting unknown components.

    Raised at the service-layer entry point ahead of Pydantic-driven
    ``DeploymentConfig`` validation so the typed
    :class:`UnknownComponentEnvVarError` surfaces directly to the GraphQL
    caller (mapped to ``extensions.code = "UNKNOWN_COMPONENT_ENV_VAR"``)
    instead of being collapsed into ``ValidationError`` and re-wrapped as the
    generic ``INVALID_CONTEXT`` error code (008-deployment-env-vars / FR-010).
    The known-components list is sourced from the driver version the
    deployment is pinned to after the write and surfaced in the error
    metadata so operators can fix the typo without a round-trip.

    Read-vs-write asymmetry (US5 / FR-029..FR-033): this validator runs on
    the **write** path only (``deploy``, ``update_deployment``,
    ``update_deployment_version``). The read path
    (``EnvVarsResolver.resolve_for_deployment`` consumed by
    ``Deployment.componentEnvVars``) does NOT raise on unknown components —
    it tolerates orphan state and exposes ``ComponentEnvVars.isOrphaned=true``
    for blocks whose target component the current driver no longer declares.
    This split lets a driver upgrade that renames or removes a component
    succeed (the existing block becomes visibly orphaned and stops being
    injected) while still blocking new typos at the boundary.
    """
    if not deployment_config:
        return
    components_block = deployment_config.get("components")
    if not isinstance(components_block, dict) or not components_block:
        return
    known = set(known_component_names)
    for name, block in components_block.items():
        if name in known:
            continue
        # Only fail when the offending block actually carries env vars (the
        # block could be empty in transient client payloads); other future
        # per-component slots will get their own typed errors.
        if isinstance(block, dict) and block.get("env_vars"):
            raise UnknownComponentEnvVarError(
                component_name=name,
                known_components=sorted(known),
                checked_against=checked_against,
            )


def _containers_by_component(
    driver_version: ApplicationDriverVersion,
) -> dict[str, str | None]:
    """Map each declared component to its component container (``None`` if undeclared)."""
    containers: dict[str, str | None] = {}
    for component_config in driver_version.component_configs or []:
        config = component_config.config
        container = config.get("container") if isinstance(config, dict) else None
        containers[component_config.name] = container
    return containers


def _slot_adds_or_changes(
    slot: ComponentContainerSlot, submitted_block: object, stored_block: object
) -> bool:
    """Return whether ``submitted_block`` adds or changes ``slot`` relative to ``stored_block``.

    ``image``, ``command`` and ``args`` are whole values: any submitted value other than the
    stored one is a change. Env vars compare key by key, so removing keys is not a change.
    """
    submitted = submitted_block.get(slot) if isinstance(submitted_block, dict) else None
    stored = stored_block.get(slot) if isinstance(stored_block, dict) else None
    if slot != "env_vars":
        return submitted is not None and submitted != stored
    if not isinstance(submitted, dict) or not submitted:
        return False
    if not isinstance(stored, dict):
        stored = {}
    return any(
        key not in stored or stored[key] != value for key, value in submitted.items()
    )


def _validate_component_container_targets(
    submitted_config: dict | None,
    stored_config: dict | None,
    containers_by_component: dict[str, str | None],
    slots: tuple[ComponentContainerSlot, ...] = (
        "env_vars",
        "image",
        "command",
        "args",
    ),
    checked_against: str = "",
) -> None:
    """Reject added or changed component-container overrides on containerless components.

    Covers env vars, the image and the container ``command``/``args``, which all reach the pod
    through the component container (022 FR-007). ``containers_by_component`` comes from the
    driver version the deployment is pinned to after the write. Removals and unchanged
    re-submissions pass so values stored before a driver upgrade can still be cleaned up
    (017 FR-003, 018 FR-005). Unknown components are left to the per-slot target checks.
    """
    submitted_components = (submitted_config or {}).get("components")
    if not isinstance(submitted_components, dict):
        return
    stored_components = (stored_config or {}).get("components")
    if not isinstance(stored_components, dict):
        stored_components = {}
    for name, block in submitted_components.items():
        if name not in containers_by_component or containers_by_component[name]:
            continue
        for slot in slots:
            if _slot_adds_or_changes(slot, block, stored_components.get(name)):
                raise ComponentContainerNotDeclaredError(
                    component_name=name,
                    components_with_container=[
                        component
                        for component, container in containers_by_component.items()
                        if container
                    ],
                    override=slot,
                    checked_against=checked_against,
                )


def _validate_image_overrides_for_version(
    stored_config: dict | None,
    containers_by_component: dict[str, str | None],
    version: str,
) -> None:
    """Re-validate stored image overrides that apply under ``containers_by_component``.

    Runs before a version change dispatches anything, so the driver's upgrade action never
    stops components for a reference that cannot render (018 FR-009). Containerless and
    orphaned components are skipped: their override is never rendered.
    """
    stored_components = (stored_config or {}).get("components")
    if not isinstance(stored_components, dict):
        return
    for name, container in containers_by_component.items():
        block = stored_components.get(name)
        image = block.get("image") if isinstance(block, dict) else None
        if container and image is not None:
            validate_reference(image, version=version, component_name=name)


def _prevalidate_deployment_env_vars(deployment_config: dict | None) -> None:
    """Run typed env-var validation ahead of Pydantic model construction.

    Pydantic's ``DeploymentConfig.env_vars`` field validators raise the same
    typed :class:`ServiceError` subclasses (``InvalidEnvVarNameError``,
    ``EnvVarSizeLimitExceededError``, ``DuplicateEnvVarNameError``), but
    :class:`pydantic.ValidationError` wraps them on the way out and
    :func:`context.validators.validate_deployment_config` rewraps that into a
    generic ``InvalidDeploymentContextError`` — collapsing the precise
    ``extensions.code`` to ``INVALID_CONTEXT``. Calling
    :func:`validate_env_vars_dict` directly here lets the typed errors
    propagate to Strawberry untouched, restoring the operator-visible codes
    promised by FR-006/FR-007/FR-008/FR-009 and SC-003.
    """
    if not deployment_config:
        return
    deployment_env = deployment_config.get("env_vars")
    if isinstance(deployment_env, dict):
        validate_env_vars_dict("deployment", deployment_env)
    components_block = deployment_config.get("components")
    if isinstance(components_block, dict):
        for _name, block in components_block.items():
            if not isinstance(block, dict):
                continue
            comp_env = block.get("env_vars")
            if isinstance(comp_env, dict):
                validate_env_vars_dict("component", comp_env)


def _validate_component_container_overrides(
    deployment_config: dict | None,
    known_component_names: list[str],
    checked_against: str = "",
) -> None:
    """Reject malformed / mis-targeted ``command``/``args`` overrides at the write boundary.

    Runs ahead of Pydantic-driven ``DeploymentConfig`` validation (like
    :func:`_validate_component_env_var_targets` /
    :func:`_prevalidate_deployment_env_vars`) so the typed
    :class:`UnknownComponentContainerOverrideError` /
    :class:`InvalidContainerCommandError` / :class:`InvalidContainerArgsError`
    reach the GraphQL caller intact instead of collapsing into
    ``INVALID_CONTEXT`` (014-component-container-overrides / FR-004, FR-006).

    For each ``components[<name>]`` block carrying a non-null ``command`` or
    ``args``:

    * if ``<name>`` is not declared by the checked driver version →
      :class:`UnknownComponentContainerOverrideError` (FR-004, US4 Sc.1) — no
      reconcile is planned on rejection;
    * each present ``command``/``args`` is shape-validated via
      :func:`validate_container_override` (non-empty list-of-string;
      empty-string elements accepted; ``[]`` rejected — FR-006, US4 Sc.2/Sc.3).

    Read-vs-write asymmetry (US5 / FR-005): this validator runs on the **write**
    path only. The read path (``Deployment.componentContainerOverrides``)
    tolerates orphaned blocks and exposes ``isOrphaned=true`` so a driver
    upgrade that renames/removes a component succeeds, while new typos are
    blocked at the boundary.
    """
    if not deployment_config:
        return
    components_block = deployment_config.get("components")
    if not isinstance(components_block, dict) or not components_block:
        return
    known = set(known_component_names)
    for name, block in components_block.items():
        if not isinstance(block, dict):
            continue
        command = block.get("command")
        args = block.get("args")
        has_command = command is not None
        has_args = args is not None
        if not has_command and not has_args:
            continue
        # Unknown-component rejection fires before shape validation so the
        # operator learns the component is undeclared rather than getting a
        # shape error for a block that could never apply (US4 Sc.1).
        if name not in known:
            raise UnknownComponentContainerOverrideError(
                component_name=name,
                known_components=sorted(known),
                checked_against=checked_against,
            )
        if has_command:
            validate_container_override("command", command, component_name=name)
        if has_args:
            validate_container_override("args", args, component_name=name)


def _checked_against(
    driver_name: str, driver_version: ApplicationDriverVersion, application_version: str
) -> str:
    """Name the driver version and application version a config write is checked against."""
    return (
        f"driver {driver_name} version {driver_version.version} "
        f"(application version {application_version})"
    )


def _validate_replica_overrides(
    config: dict | None,
    *,
    stored_config: dict | None,
    driver_version: ApplicationDriverVersion,
    checked_against: str,
) -> None:
    """Check replica overrides against the component declarations of ``driver_version`` (023)."""
    if not has_replica_overrides(config):
        return
    label = driver_version_label(driver_version.id)
    declarations = {
        cc.name: parse_stored_replica_declaration(
            cc.config, component=cc.name, driver_version=label
        )
        for cc in driver_version.component_configs or []
    }
    validate_replica_overrides(
        config,
        components=declarations,
        stored_config=stored_config,
        checked_against=checked_against,
        max_replica_count=styrmin_config.SETTINGS.max_replica_count,
    )


def _validate_service_ingress_overrides(
    config: dict | None,
    *,
    stored_config: dict | None,
    driver_version: ApplicationDriverVersion,
    checked_against: str,
    current_driver_version: ApplicationDriverVersion | None = None,
) -> None:
    """Check ingress overrides against the services of ``driver_version`` (#598).

    ``current_driver_version`` is the driver version the deployment is bound to before the
    write. When it differs from ``driver_version``, a stored override that the target version
    removes or declares internal is refused instead of dropped (FR-010).
    """
    if not has_service_ingress_overrides(config):
        return
    changes_version = (
        current_driver_version is not None
        and current_driver_version.id != driver_version.id
    )
    validate_service_ingress_overrides(
        config,
        services={
            service.name: DeclaredService(scope=service.scope, kind=service.kind)
            for service in parse_service_definitions(driver_version.services)
        },
        stored_config=stored_config,
        checked_against=checked_against,
        current_version=(
            current_driver_version.version
            if changes_version and current_driver_version is not None
            else None
        ),
        target_version=driver_version.version,
    )


def _validate_config_write(
    deployment_config: dict,
    *,
    stored_config: dict | None,
    driver_name: str,
    driver_version: ApplicationDriverVersion,
    application_version: str,
    current_driver_version: ApplicationDriverVersion | None = None,
    config_is_captured: bool = False,
) -> None:
    """Validate a config write against the versions the deployment runs after it.

    ``current_driver_version`` is the version the deployment is bound to before the write, passed
    by ``updateDeploymentVersion`` so that a driver version change that would drop a stored
    service ingress override is refused (#598).

    ``config_is_captured`` marks the configuration that a clone copies from its source, which the
    resource override and quantity rules accept as it is (035).

    The typed checks run ahead of Pydantic validation so their error codes reach the
    GraphQL caller instead of collapsing into ``INVALID_CONTEXT`` (008, 014, 018).
    """
    checked_against = _checked_against(driver_name, driver_version, application_version)
    known_names = [cc.name for cc in (driver_version.component_configs or [])]
    _validate_component_env_var_targets(deployment_config, known_names, checked_against)
    _validate_component_container_overrides(
        deployment_config, known_names, checked_against
    )
    # Unknown component first, then grammar and substitution, so the error names the
    # component. Unchanged references skip the grammar check (018).
    validate_image_override_targets(deployment_config, known_names, checked_against)
    prevalidate_image_overrides(
        deployment_config, version=application_version, stored_config=stored_config
    )
    _prevalidate_deployment_env_vars(deployment_config)
    # Before Pydantic validation, so that a malformed quantity keeps its own error code.
    if not config_is_captured:
        validate_submitted_resources(
            deployment_config,
            level="deployment",
            containers_by_component=_containers_by_component(driver_version),
            stored_config=stored_config,
            checked_against=checked_against,
        )
    try:
        validate_deployment_config(context=deployment_config)
    except InvalidDeploymentContextError as e:
        raise InvalidContextError(str(e)) from e
    # After the config is parsed, so a count below 1 reports INVALID_REPLICA_COUNT first.
    _validate_replica_overrides(
        deployment_config,
        stored_config=stored_config,
        driver_version=driver_version,
        checked_against=checked_against,
    )
    _validate_service_ingress_overrides(
        deployment_config,
        stored_config=stored_config,
        driver_version=driver_version,
        checked_against=checked_against,
        current_driver_version=current_driver_version,
    )
    _validate_component_container_targets(
        deployment_config,
        stored_config,
        _containers_by_component(driver_version),
        checked_against=checked_against,
    )


def _validate_resource_limits(
    submitted_config: dict | None,
    *,
    environment_config: dict | None,
    deployment_config: dict | None,
    component_configs: Mapping[str, dict],
    deployment: Deployment | None = None,
    config_is_captured: bool = False,
) -> None:
    """Refuse a request above its limit in what a deployment write submits and in what it applies.

    ``submitted_config`` is checked alone, and is ``None`` when the write sends no configuration.
    ``deployment_config`` is the configuration that will be in effect, compared with the other
    levels for each of ``component_configs``. ``deployment`` is the one the error names, ``None``
    when the write creates it. A clone passes ``config_is_captured``, which leaves out the values
    that cannot be read (035).
    """
    deployment_id = deployment.id if deployment is not None else None
    deployment_name = deployment.name if deployment is not None else None
    validate_level_resource_limits(
        submitted_config,
        level="deployment",
        deployment_id=deployment_id,
        deployment_name=deployment_name,
        skip_unreadable=config_is_captured,
    )
    validate_effective_resource_limits(
        environment_config=environment_config,
        deployment_config=deployment_config,
        component_configs=component_configs,
        deployment_id=deployment_id,
        deployment_name=deployment_name,
        skip_unreadable=config_is_captured,
    )


async def _validate_new_name(
    deployment: Deployment, deployment_name: str, uow: UnitOfWork
) -> str:
    """Return the validated name, rejecting a name another deployment of the environment uses."""
    try:
        validated_name = validate_deployment_name(deployment_name)
    except ValueError as e:
        raise DeploymentNameValidationError(str(e)) from e
    if validated_name != deployment.name:
        existing = await uow.deployments.get_by_name(
            validated_name, deployment.environment_id
        )
        if existing is not None:
            raise DeploymentNameConflictError(
                f"A deployment named '{validated_name}' already exists "
                "in this environment"
            )
    return validated_name


# Volatile / per-generation instance fields that are never part of the desired
# state and must be ignored when deciding whether an update is a no-op:
# the instance's own ``id`` / generated ``name`` / runtime ``status`` /
# ``sequence``, plus the synthetic ``context.instance.id`` that
# ``generate_instance_from_deployment`` stamps onto every freshly-built candidate.
_NOOP_EXCLUDE_PATHS = frozenset(
    {
        "root['id']",
        "root['name']",
        "root['status']",
        "root['sequence']",
        "root['context']['instance']['id']",
    }
)


def _update_is_noop(
    *,
    current_instance: Instance | None,
    new_instance: Instance,
) -> bool:
    """Return True when the freshly-generated candidate resolves to the current
    realised instance — i.e. the update changes nothing (spec 014, FR-001/002).

    This compares the **raw structural diff** of the two resolved instances
    (``DeepDiff`` emptiness after excluding the volatile fields above), NOT the
    remediation-oriented ``Comparator.compare().diff``. The latter is unsafe as
    a no-op signal: its serializer only renders the ``values_changed`` DeepDiff
    category, so config *additions* — a first env var, ip-whitelist, or
    scheduling block, which DeepDiff classifies as ``type_changes``
    (``None`` → value) or ``dictionary_item_added`` (``{}`` → ``{...}``) —
    produce empty serialized diffs and would be falsely reported as a no-op,
    silently dropping a real change. Raw-diff emptiness catches every category.

    A ``None`` current instance means there is no realised state to match
    against (e.g. a failed initial deploy left none) → treated as a change.
    """
    if current_instance is None:
        return False

    # ``mode="json"`` normalises representation on both sides (UUID/datetime/
    # enum → their JSON primitives) so that a value persisted+reloaded as a
    # string and the same value freshly built as a ``UUID`` object (e.g.
    # ``context.labels.environment_id`` / ``deployment_id``) compare equal
    # instead of surfacing a spurious ``type_changes`` diff.
    raw_diff = DeepDiff(
        t1=current_instance.model_dump(mode="json"),
        t2=new_instance.model_dump(mode="json"),
        ignore_order=True,
        exclude_paths=set(_NOOP_EXCLUDE_PATHS),
    ).to_dict()
    return not raw_diff


async def get_deployment(
    deployment_id: UUID,
    uow: UnitOfWork,
) -> Deployment:
    """Get a deployment by its ID."""
    async with uow:
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )
        return deployment


async def get_deployment_by_name(
    *,
    name: str,
    environment_id: UUID,
    uow: UnitOfWork,
) -> Deployment | None:
    """Look up a deployment by its natural identity ``(name, environment_id)``.

    Returns the matching :class:`Deployment` if and only if it is non-internal
    and not soft-deleted. Returns ``None`` for not-found, internal-hidden, or
    tombstoned rows — no exceptions on miss. The repository call is bounded by
    the existing ``unique_deployment_name_per_environment`` index.
    """
    async with uow:
        deployment = await uow.deployments.find_one_by_name_and_environment(
            name=name, environment_id=environment_id
        )
        if (
            deployment is None
            or deployment.internal
            or deployment.deleted_at is not None
        ):
            return None
        return deployment


async def update_deployment(
    deployment_id: UUID,
    uow: UnitOfWork,
    deployment_config: dict | None = None,
    deployment_parameters: dict | None = None,
    deployment_name: str | None = None,
    service_name_overrides: dict[str, str] | None = None,
) -> Task | None:
    """Update a deployment with the given configuration and/or name.

    Args:
        deployment_id: The ID of the deployment to update.
        uow: The unit of work to use.
        deployment_config: The new configuration for the deployment (optional).
        deployment_parameters: Parameter values to merge with existing parameters.
        deployment_name: New name for the deployment (optional).
        service_name_overrides: Optional mapping of driver service name → desired
            resolved name. Renames the corresponding DeployedService rows before
            instance generation so the new instance context carries the updated names.

    Raises:
        InvalidContextError: If the context is invalid.
        InvalidReplicaCountError, UnknownComponentReplicaOverrideError,
        SingletonReplicaOverrideError: If a replica override is not an integer
            of 1 or more, or the pinned driver version cannot apply it.
        UnknownServiceIngressOverrideError, ServiceIngressNotBuiltError: If a service
            ingress override targets a service the pinned driver version does not
            declare, or declares with a scope other than external (#598).
        DeploymentNameValidationError: If the provided name is invalid.
        DeploymentNameConflictError: If the provided name is already in use.
        UnresolvableAffinityReferenceError: If an affinity term of the deployment's
            config, of the environment's config or of a component's config names a
            deployment that is not a live deployment of the environment. Nothing is saved.
        UnknownComponentResourceOverrideError, ComponentContainerNotDeclaredError: If
            an added or changed resource override is on a component that the pinned
            driver version cannot apply it to.
        InvalidResourceQuantityError: If a submitted resource quantity breaks a write
            rule, or a stored one that is compared cannot be read.
        ResourceRequestExceedsLimitError: If a resource request is above its limit, in
            the submitted configuration or in the values that a component would get,
            also when the write sends no configuration (035).

    Returns:
        Task | None: The task created for the deployment update, or ``None``
            when the submitted desired state resolves to the current realised
            instance (a no-op — no instance persisted, no reconcile dispatched).
    """
    logger.info("Updating deployment for deployment_id={}", deployment_id)

    async with uow:
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )

        logger.info(
            "Deployment found: id={} current_version={}",
            deployment.id,
            deployment.application_version,
        )

        # ---- Phase 1: validate + write user intent to the DB ----
        # Everything that affects the *desired-state context* must land here
        # so that `generate_instance_from_deployment` in phase 2 reads
        # already-committed rows. This is the #237 fix: the previous ordering
        # ran reconcile_services_on_upgrade AFTER instance generation, so the
        # context carried the old service name.

        if deployment_config is not None:
            # updateDeployment never switches driver versions, so the pinned
            # version is the one the deployment keeps after this write (FR-003).
            adv = await uow.application_driver_versions.get(
                id=deployment.application_driver_version_id
            )
            assert adv is not None, "Application driver version not found"
            application_driver = await uow.application_drivers.get(
                id=adv.application_driver_id
            )
            assert application_driver is not None, "Application driver not found"
            _validate_config_write(
                deployment_config,
                stored_config=deployment.config,
                driver_name=application_driver.name,
                driver_version=adv,
                application_version=deployment.application_version,
            )

        # Before the rename, so that the error names the stored name. A write without a
        # configuration compares the stored values (035, FR-007).
        environment = await uow.environments.get(deployment.environment_id)
        environment_config = environment.config if environment is not None else None
        _validate_resource_limits(
            deployment_config,
            environment_config=environment_config,
            deployment_config=(
                deployment.config if deployment_config is None else deployment_config
            ),
            component_configs={c.name: c.config for c in deployment.components},
            deployment=deployment,
        )

        if deployment_name is not None:
            deployment.name = await _validate_new_name(deployment, deployment_name, uow)

        if deployment_config is not None:
            deployment.config = deployment_config

        # After the rename, so a term resolves the new name (FR-007), and before
        # anything is saved or dispatched, so a refused term saves nothing (FR-002).
        deployment.config = await bind_deployment_references(
            uow,
            deployment.environment_id,
            deployment.config,
            path_prefix="deployment.config",
            upcoming_deployments={deployment.id: deployment.name},
        )
        # Phase 2 resolves every level's terms; a term of the environment's config or of
        # a component that names a deleted deployment must refuse the update before the save.
        await check_deployment_scheduling(uow, deployment, environment_config)

        await _ensure_ingress_controller(
            environment_id=deployment.environment_id,
            uow=uow,
            created_by_user_id=deployment.created_by_user_id,
        )

        if deployment_parameters is not None:
            application_driver_version = await uow.application_driver_versions.get(
                id=deployment.application_driver_version_id
            )
            assert application_driver_version is not None, (
                "Application driver version not found"
            )
            merged_parameters = {
                **deployment.parameters,
                **deployment_parameters,
            }
            definitions = parse_parameter_definitions(
                application_driver_version.parameters
            )
            deployment.parameters = validate_parameter_values(
                definitions=definitions,
                values=merged_parameters,
            )

        if service_name_overrides is not None:
            adv_for_services = await uow.application_driver_versions.get(
                id=deployment.application_driver_version_id
            )
            assert adv_for_services is not None
            service_defs = parse_service_definitions(adv_for_services.services)
            if service_defs:
                await reconcile_services_on_upgrade(
                    deployment_id=deployment.id,
                    environment_id=deployment.environment_id,
                    new_service_definitions=service_defs,
                    uow=uow,
                    service_name_overrides=service_name_overrides,
                )

        await uow.deployments.save(deployment=deployment)
        await uow.commit()
        logger.info(
            "Phase 1 committed: deployment_id={} (intent written to DB)",
            deployment.id,
        )

    # ---- Phase 2: regenerate instance against the freshly-committed DB ----
    # Re-entry is a logical boundary, NOT a new session. SqlModelUnitOfWork is
    # not nest-safe — __aenter__ rebuilds repository handles on the same
    # underlying AsyncSession. The phase separation is enforced by the
    # commit() above, which finalises phase 1's writes so that the find()
    # below performs a real DB round-trip and reads the post-commit state.

    async with uow:
        deployment = await uow.deployments.find(id=deployment_id)
        assert deployment is not None, (
            "Deployment vanished between phase 1 commit and phase 2 load"
        )

        current_instance = deployment.active_instance
        new_instance = await generate_instance_from_deployment(
            deployment=deployment,
            uow=uow,
        )

        # No-op detection (spec 014 / FR-001): if the freshly-generated
        # candidate instance resolves to the current realised state, short
        # circuit before any side effect. The candidate is in-memory only
        # (generate_instance_from_deployment does not session.add), so
        # returning here leaves no orphan instance, dispatches no reconcile,
        # and leaves status + the active-instance pointer untouched.
        if _update_is_noop(
            current_instance=current_instance, new_instance=new_instance
        ):
            logger.info(
                "Update is a no-op for deployment_id={}; no instance persisted, "
                "no reconcile dispatched",
                deployment.id,
            )
            return None

        deployment.set_active_instance(instance=new_instance)
        deployment.set_status(DeploymentState.PENDING)
        logger.info("New instance set as active: instance_id={}", new_instance.id)

        await uow.deployments.save(deployment=deployment)
        task = await apply_state(
            deployment=deployment,
            current_instance=current_instance,
            uow=uow,
            task_type=TaskType.UPDATE_INSTANCE,
        )
        await uow.tasks.save(task=task)
        await uow.commit()

        logger.info("Deployment config update committed, task_id={}", task.id)

        result = await uow.tasks.find(id=task.id)
        assert result is not None, "Task not found"
        return result


def _driver_version_sort_key(
    driver_version: ApplicationDriverVersion,
) -> tuple[int, Version, float, UUID]:
    """Total "latest-wins" ordering key for application driver versions.

    Sorted descending (``max`` wins), the latest driver version is:

    1. the one with the highest *parseable* ``version`` string
       (:class:`packaging.version.Version`); unparseable version strings sort
       below all parseable ones;
    2. ties broken by ``created_on`` descending — most recently loaded wins
       (``None`` sorts oldest);
    3. final tie-break on ``id`` for a stable, total order.
    """
    try:
        parsed = Version(driver_version.version)
        parseable = 1
    except InvalidVersion:
        # Placeholder keeps the tuple comparable across rows; the
        # ``parseable`` flag guarantees unparseable rows never outrank
        # parseable ones.
        parsed = Version("0")
        parseable = 0
    created_ts = (
        driver_version.created_on.timestamp()
        if driver_version.created_on is not None
        else float("-inf")
    )
    return (parseable, parsed, created_ts, driver_version.id)


def _parse_application_version(version: str) -> Version:
    """Parse a user-supplied application version string.

    ``packaging.version.InvalidVersion`` is a third-party exception: left
    uncaught it escapes the resolver and the API masks it as an internal
    error. Re-raise it as the typed :class:`InvalidVersionSyntaxError`
    (``VALIDATION_ERROR``) so the client learns which value was rejected.
    """
    try:
        return Version(version)
    except InvalidVersion as e:
        raise InvalidVersionSyntaxError(
            f"Version {version!r} is not a valid application version "
            f"(Styrmin reads application versions as PEP 440 versions, "
            f"for example 1.0.0, 1.0.0rc1 or 2026.8.5)"
        ) from e


def _supported_ranges(application_driver: ApplicationDriver) -> str:
    """The driver's supported version ranges, for an error message.

    Each range appears once, ordered by the driver version that declares it,
    latest first (:func:`_driver_version_sort_key`). A range can hold commas
    (``>=1.0,<2.0``), so the ranges are separated with ``;``.
    """
    ranges: list[str] = []
    for driver_version in sorted(
        application_driver.versions, key=_driver_version_sort_key, reverse=True
    ):
        if driver_version.application_supported_versions not in ranges:
            ranges.append(driver_version.application_supported_versions)
    return "; ".join(ranges) if ranges else "none"


def _resolve_latest_matching_version(
    application_driver: ApplicationDriver,
    app_version: str,
) -> ApplicationDriverVersion | None:
    """Return the latest driver version supporting ``app_version``, if any.

    Among the driver's versions whose ``application_supported_versions``
    specifier matches the requested application version, pick the latest by
    :func:`_driver_version_sort_key` — never the implicit DB insertion order.
    """
    target = _parse_application_version(app_version)
    candidates = [
        driver_version
        for driver_version in application_driver.versions
        if target in SpecifierSet(driver_version.application_supported_versions)
    ]
    if not candidates:
        return None
    return max(candidates, key=_driver_version_sort_key)


async def _load_pinned_driver_version(
    driver_version_id: UUID,
    application_driver: ApplicationDriver,
    uow: UnitOfWork,
) -> ApplicationDriverVersion:
    """Load an explicitly pinned driver version and check driver ownership."""
    pinned = await uow.application_driver_versions.get(id=driver_version_id)
    if pinned is None:
        raise DriverVersionNotFoundError(
            f"Application driver version {driver_version_id} not found"
        )
    if pinned.application_driver_id != application_driver.id:
        raise InvalidVersionError(
            f"Driver version {driver_version_id} does not belong to application "
            f"driver {application_driver.name}; cross-driver moves are not supported"
        )
    return pinned


def _ensure_pin_supports_version(
    pinned: ApplicationDriverVersion, version: str
) -> None:
    """Reject a pin whose specifier does not cover the requested version."""
    if _parse_application_version(version) not in SpecifierSet(
        pinned.application_supported_versions
    ):
        raise InvalidVersionError(
            f"Version {version} is not supported by driver version {pinned.id} "
            f"(supports {pinned.application_supported_versions})"
        )


# ``cast=False``: the arguments reach the function as given, as before it took a
# dependency; fast_depends would otherwise copy and validate each one.
@inject(cast=False, cast_result=False)  # type: ignore[arg-type]
async def update_deployment_version(
    deployment_id: UUID,
    version: str,
    uow: UnitOfWork,
    deployment_parameters: dict | None = None,
    driver_version_id: UUID | None = None,
    started_by_step_id: UUID | None = None,
    deployment_config: dict | None = None,
    parameter_updates: dict | None = None,
    deployment_name: str | None = None,
    service_name_overrides: dict[str, str] | None = None,
    prefect_manager: PrefectManager = Depends(get_manager),
) -> Task | None:
    """Update a deployment's application version and driver-version binding.

    The config, name, parameters and service names given with the version are
    validated against the target driver version and written in the same
    transaction, so a single task reconciles them (#388). The task is an
    ``UPGRADE_INSTANCE`` when the application version or the driver binding
    changes, otherwise an ``UPDATE_INSTANCE``, as on :func:`update_deployment`.

    The driver binding is always re-resolved: without an explicit pin the
    latest driver version (per :func:`_driver_version_sort_key`) whose
    specifier matches ``version`` is bound — so calling with the deployment's
    current application version moves it onto a newly loaded overlapping
    driver build.

    Returns ``None`` without dispatching a Task when the requested state
    already matches the persisted deployment (no-op detection, FR-002 /
    FR-006). A change that the instance does not carry, such as a rename, is
    then written without a task, as :func:`update_deployment` writes it.

    When the application version changes, which is when the flow runs the
    upgrade hook, the target driver version's upgrade actions must have a
    registered flow (spec 029, research R-009). If one has none, the function
    changes nothing on the deployment, starts no flow run, and returns a
    failed ``UPGRADE_INSTANCE`` task whose hook step holds the error, so the
    same request can be sent again after the driver is loaded again.

    Args:
        deployment_id (UUID): The ID of the deployment to update.
        version (str): The target application version.
        uow (UnitOfWork): The unit of work to use.
        deployment_parameters (dict | None): Parameter values to validate and
            persist; falls back to the deployment's current parameters.
        driver_version_id (UUID | None): Pin a specific driver version instead
            of latest-wins resolution. Must belong to the deployment's driver
            and support ``version``.
        started_by_step_id (UUID | None): The hook step that starts the task.
        deployment_config (dict | None): Replaces the deployment config, as in
            :func:`update_deployment`.
        parameter_updates (dict | None): Parameter values merged on top of the
            ``deployment_parameters`` (or the current parameters).
        deployment_name (str | None): New name for the deployment.
        service_name_overrides (dict[str, str] | None): Replaces the service
            name overrides; omitted, the current overrides are kept.
        prefect_manager (PrefectManager): Looks up the registered flows of the
            target driver version's upgrade actions.

    Raises:
        InvalidContextError: If the context is invalid.
        DriverVersionNotFoundError: If the pinned driver version does not exist.
        InvalidVersionSyntaxError: If ``version`` is not a parseable application
            version string.
        InvalidVersionError: If no driver version (or the pinned one) supports
            ``version``, or the pin belongs to a different driver.
        InvalidImageReferenceError: If an image override applicable in the
            target driver version is invalid at ``version``.
        UnknownComponentEnvVarError, UnknownComponentContainerOverrideError,
        UnknownComponentResourceOverrideError, ComponentContainerNotDeclaredError: If
            ``deployment_config`` targets a component the target driver version cannot
            apply it to.
        InvalidResourceQuantityError: If a submitted resource quantity breaks a write
            rule, or a stored one that is compared cannot be read.
        ResourceRequestExceedsLimitError: If a resource request is above its limit, in
            the submitted configuration or in the values that a component of the target
            driver version would get.
        InvalidReplicaCountError, UnknownComponentReplicaOverrideError,
        SingletonReplicaOverrideError: If a submitted replica override is invalid,
            or a submitted or stored one breaks the target driver version's rules.
        UnknownServiceIngressOverrideError, ServiceIngressNotBuiltError: If a submitted
            service ingress override targets a service the target driver version does
            not declare, or declares with a scope other than external (#598).
        ServiceIngressOverrideWouldBeDroppedError: If the driver version changes and a
            stored service ingress override targets a service the target driver version
            removes or declares internal, and the request does not clear it (#598).
        RetiredParameterValueError: If the driver version changes and a parameter the
            target no longer declares holds a value other than its current default.
        DeploymentNameValidationError, DeploymentNameConflictError: If
            ``deployment_name`` is invalid or used by another deployment.
        UnresolvableAffinityReferenceError: If an affinity term in the config, or
            in a component config of a new driver version, names a deployment
            that is not a live deployment of the environment.
        InvalidServiceOverrideError, ServiceNameConflictError: If a service
            name override names no service of the target driver version, or
            its name is in use in the environment.
        StepNotFoundError: If ``started_by_step_id`` names no step, also on a
            no-op.
        InvalidStartingStepError: If the step is not a step of a task of the
            deployment, also on a no-op.

    Returns:
        Task | None: The task created for the deployment update, or ``None``
            when the instance matches the current one (no-op). A failed task
            without a flow run when an upgrade action has no registered flow.
    """

    logger.info(
        "Upgrading deployment version: deployment_id={} target_version={}",
        deployment_id,
        version,
    )

    async with uow:
        # Get the deployment
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )

        logger.info(
            "Deployment found: id={} current_version={}",
            deployment.id,
            deployment.application_version,
        )
        # Before the ingress controller dispatch and the no-op return below.
        await check_starting_step(started_by_step_id, deployment.id, uow)

        # Get the application driver version
        application_driver_version = await uow.application_driver_versions.get(
            id=deployment.application_driver_version_id
        )
        assert application_driver_version is not None, "Version not found"

        # Resolve the target driver version. With an explicit pin, validate
        # it; otherwise always re-resolve to the latest driver version (per
        # _driver_version_sort_key) whose specifier matches the requested
        # application version — even when the currently bound version still
        # matches, so a newly loaded overlapping driver build is picked up.
        application_driver = await uow.application_drivers.get(
            id=application_driver_version.application_driver_id
        )
        assert application_driver is not None, "Application driver not found"

        if driver_version_id is not None:
            target_driver_version = await _load_pinned_driver_version(
                driver_version_id=driver_version_id,
                application_driver=application_driver,
                uow=uow,
            )
            _ensure_pin_supports_version(target_driver_version, version)
            logger.info(
                "Pinned driver version: id={} supports={}",
                target_driver_version.id,
                target_driver_version.application_supported_versions,
            )
        else:
            target_driver_version = _resolve_latest_matching_version(
                application_driver=application_driver,
                app_version=version,
            )
            if target_driver_version is None:
                raise InvalidVersionError(
                    f"Version {version} is not supported by the application driver "
                    f"{application_driver.name} "
                    f"(supported: {_supported_ranges(application_driver)})"
                )
            logger.info(
                "Resolved latest matching driver version: id={} supports={}",
                target_driver_version.id,
                target_driver_version.application_supported_versions,
            )

        # Validate everything against the target versions before anything is dispatched.
        effective_config = deployment.config
        if deployment_config is not None:
            _validate_config_write(
                deployment_config,
                stored_config=deployment.config,
                driver_name=application_driver.name,
                driver_version=target_driver_version,
                application_version=version,
                current_driver_version=application_driver_version,
            )
            effective_config = deployment_config
        else:
            # Stored replica overrides must hold in the target driver version (023 D-006).
            _validate_replica_overrides(
                deployment.config,
                stored_config=deployment.config,
                driver_version=target_driver_version,
                checked_against=_checked_against(
                    application_driver.name, target_driver_version, version
                ),
            )
            # Stored ingress overrides must hold in the target driver version: refused, never
            # dropped silently, before any pod changes (#598, FR-010). A call that keeps the
            # driver version writes no override, so it checks nothing.
            if target_driver_version.id != application_driver_version.id:
                _validate_service_ingress_overrides(
                    deployment.config,
                    stored_config=deployment.config,
                    driver_version=target_driver_version,
                    checked_against=_checked_against(
                        application_driver.name, target_driver_version, version
                    ),
                    current_driver_version=application_driver_version,
                )
        # Overrides applicable in the target driver version must still resolve at the
        # target application version (018 FR-009).
        _validate_image_overrides_for_version(
            effective_config, _containers_by_component(target_driver_version), version
        )
        new_name = (
            await _validate_new_name(deployment, deployment_name, uow)
            if deployment_name is not None
            else deployment.name
        )
        # Before the no-op comparison below, which compares stored (bound) configs.
        upcoming = {deployment.id: new_name}
        effective_config = await bind_deployment_references(
            uow,
            deployment.environment_id,
            effective_config,
            path_prefix="deployment.config",
            upcoming_deployments=upcoming,
        )
        values_to_validate = (
            deployment_parameters
            if deployment_parameters is not None
            else deployment.parameters
        )
        if parameter_updates is not None:
            values_to_validate = {**values_to_validate, **parameter_updates}
        driver_changed = (
            target_driver_version.id != deployment.application_driver_version_id
        )
        if driver_changed:
            # Parameters the target no longer declares: drop a default, reject a change (023 D-007).
            values_to_validate = drop_retired_parameters(
                values_to_validate or {},
                current_definitions=parse_parameter_definitions(
                    application_driver_version.parameters
                ),
                target_definitions=parse_parameter_definitions(
                    target_driver_version.parameters
                ),
                checked_against=_checked_against(
                    application_driver.name, target_driver_version, version
                ),
                deployment_id=deployment.id,
            )
        resolved_parameters = validate_parameter_values(
            definitions=parse_parameter_definitions(target_driver_version.parameters),
            values=values_to_validate,
        )
        service_definitions = parse_service_definitions(target_driver_version.services)
        service_overrides, service_names_change = await _resolve_service_overrides(
            deployment=deployment,
            service_definitions=service_definitions,
            service_name_overrides=service_name_overrides,
            uow=uow,
        )
        reconcile_services = driver_changed or service_names_change
        component_configs = (
            await _bind_component_configs(
                uow,
                deployment.environment_id,
                target_driver_version.component_configs,
                upcoming,
            )
            if driver_changed
            else {}
        )
        # Before the upgrade hook and the ingress controller, so that a refused change starts
        # nothing. The values are compared for the components after the write (035, FR-007).
        environment = await uow.environments.get(deployment.environment_id)
        _validate_resource_limits(
            deployment_config,
            environment_config=environment.config if environment is not None else None,
            deployment_config=effective_config,
            component_configs=(
                component_configs
                if driver_changed
                else {c.name: c.config for c in deployment.components}
            ),
            deployment=deployment,
        )

        # Spec 029 (research R-009): the flow runs the upgrade hook when the
        # application version changes (``ApplicationVersionChange``). Check its
        # actions here, before the first write: refused here, the deployment
        # keeps its version and active instance, so the same request is not a
        # no-op once the driver is loaded again (FR-007). The flow checks again
        # when it plans.
        active_instance = deployment.active_instance
        runs_upgrade_hook = (
            active_instance is not None
            and active_instance.application_version != version
        )
        if runs_upgrade_hook:
            try:
                await resolve_upgrade_hooks(
                    target_driver_version,
                    application_driver.name,
                    uow=uow,
                    prefect_manager=prefect_manager,
                )
            except ActionNotRegisteredError as exc:
                return await _fail_upgrade_of_unregistered_action(
                    deployment_id=deployment.id,
                    error=exc,
                    started_by_step_id=started_by_step_id,
                    uow=uow,
                )

        # After validation: creating the ingress deployment dispatches its flow run immediately.
        await _ensure_ingress_controller(
            environment_id=deployment.environment_id,
            uow=uow,
            created_by_user_id=deployment.created_by_user_id,
        )

        if driver_changed:
            # Store components state
            components_state = {}
            for component in deployment.components:
                components_state[component.name] = component.enabled

            # Recreate the components from the target driver version,
            # preserving the enabled state of same-named components.
            deployment.set_components(
                [
                    Component.create(
                        name=component_config.name,
                        config=component_configs[component_config.name],
                        enabled=components_state.get(component_config.name, True),
                    )
                    for component_config in target_driver_version.component_configs
                ]
            )

            # Bind the new version to the deployment
            deployment.application_driver_version_id = target_driver_version.id
            logger.info(
                "Switched driver version: old={} new={} ({} components recreated with preserved state)",
                application_driver_version.id,
                target_driver_version.id,
                len(target_driver_version.component_configs),
            )
        else:
            logger.info(
                "Driver version binding unchanged: id={}",
                target_driver_version.id,
            )

        # Only a new application version or driver binding is an upgrade; a change of
        # config, name or parameters alone is an update, as on updateDeployment.
        is_upgrade = driver_changed or version != deployment.application_version

        # Snapshot the pre-mutation desired-state fields so the no-op path can
        # leave the deployment exactly as it found it (FR-002 / FR-006).
        status_before = deployment.status
        version_before = deployment.application_version
        parameters_before = deployment.parameters
        config_before = deployment.config
        name_before = deployment.name

        deployment.parameters = resolved_parameters
        deployment.config = effective_config
        deployment.name = new_name
        deployment.application_version = version
        deployment.set_status(
            DeploymentState.DEPLOYING if is_upgrade else DeploymentState.PENDING
        )

        if reconcile_services:
            # Before instance generation, so the context carries the services and
            # names of the target driver version (#237).
            await _reconcile_services_for_version(
                deployment=deployment,
                service_definitions=service_definitions,
                service_name_overrides=service_overrides,
                uow=uow,
            )

        # Get the current instance
        current_instance = deployment.active_instance

        # Generate the instance from the updated deployment
        logger.info(
            "Generating new instance for version upgrade: {} -> {}",
            current_instance.application_version if current_instance else "None",
            version,
        )
        new_instance = await generate_instance_from_deployment(
            deployment=deployment,
            uow=uow,
        )

        # No-op detection (spec 014 / FR-002): the candidate resolves to the current
        # realised instance, so no instance is persisted and no reconcile dispatched.
        # A driver or service change always reaches the instance, so nothing above
        # wrote to the database yet.
        if not reconcile_services and _update_is_noop(
            current_instance=current_instance, new_instance=new_instance
        ):
            deployment.application_version = version_before
            deployment.set_status(status_before)
            if (new_name, effective_config, resolved_parameters) == (
                name_before,
                config_before,
                parameters_before,
            ):
                logger.info(
                    "Version update is a no-op for deployment_id={} version={}; "
                    "no instance persisted, no reconcile dispatched",
                    deployment.id,
                    version,
                )
                return None
            # A write the instance does not carry, such as a rename, is kept without
            # a task, as updateDeployment keeps it.
            await uow.deployments.save(deployment=deployment)
            await uow.commit()
            logger.info(
                "Deployment row updated without a reconcile: deployment_id={}",
                deployment.id,
            )
            return None

        # Set the new instance as the active one
        deployment.set_active_instance(instance=new_instance)
        logger.info("New instance set as active: instance_id={}", new_instance.id)

        await uow.deployments.save(deployment=deployment)

        # Get the task from the reconciliation workflow
        task = await apply_state(
            deployment=deployment,
            current_instance=current_instance,
            uow=uow,
            task_type=(
                TaskType.UPGRADE_INSTANCE if is_upgrade else TaskType.UPDATE_INSTANCE
            ),
            started_by_step_id=started_by_step_id,
        )
        await uow.tasks.save(task=task)
        await uow.commit()

        logger.info(
            "Version upgrade committed: deployment_id={} version={} task_id={}",
            deployment.id,
            version,
            task.id,
        )

        result = await uow.tasks.find(id=task.id)
        assert result is not None, "Task not found"
        return result


async def _fail_upgrade_of_unregistered_action(
    *,
    deployment_id: UUID,
    error: ActionNotRegisteredError,
    started_by_step_id: UUID | None,
    uow: UnitOfWork,
) -> Task:
    """Save a failed upgrade task whose hook step holds ``error``, and commit.

    Spec 029 (FR-005, research R-009). The task has no flow run and no
    instance, and the deployment is not written, so it keeps its version,
    driver binding, status and active instance. The task message is the
    error text; the step of the error's hook and mode fails with the error.
    """
    task = Task.create(
        type=TaskType.UPGRADE_INSTANCE,
        deployment_id=deployment_id,
        status=TaskStatus.FAILED,
        started_by_step_id=started_by_step_id,
    ).model_copy(update={"message": str(error)})
    await uow.tasks.save(task=task)
    failed_at = datetime.now(UTC)
    step = await open_step(
        StepParent.of_task(task.id),
        *steps.hook_step(error.hook, error.mode),
        failed_at,
        uow=uow,
    )
    await fail_step(step, format_exception(error), failed_at, uow=uow)
    await uow.commit()
    logger.warning(
        "Upgrade failed before any write, an upgrade action has no registered "
        "flow: deployment_id={} task_id={} hook={} mode={} actions={}",
        deployment_id,
        task.id,
        error.hook.value,
        error.mode,
        error.actions,
    )

    result = await uow.tasks.find(id=task.id)
    assert result is not None, "Task not found"
    return result


async def _resolve_service_overrides(
    *,
    deployment: Deployment,
    service_definitions: list[ServiceDefinition],
    service_name_overrides: dict[str, str] | None,
    uow: UnitOfWork,
) -> tuple[dict[str, str], bool]:
    """Check the deployed services ``service_definitions`` give, without writing.

    Returns the service name overrides to reconcile with, which are the overrides in
    effect when ``service_name_overrides`` is ``None``, and whether a resolved name changes.
    """
    existing_services = await uow.deployed_services.get_by_deployment_id(deployment.id)
    current_names = {
        svc.driver_service_name: svc.resolved_name for svc in existing_services
    }
    if service_name_overrides is None:
        service_name_overrides = {
            name: resolved
            for name, resolved in current_names.items()
            if name != resolved
        }
    if not service_definitions:
        return service_name_overrides, bool(current_names)
    desired_names = await resolve_service_names(
        deployment_id=deployment.id,
        environment_id=deployment.environment_id,
        service_definitions=service_definitions,
        uow=uow,
        service_name_overrides=service_name_overrides,
    )
    return service_name_overrides, desired_names != current_names


async def _reconcile_services_for_version(
    *,
    deployment: Deployment,
    service_definitions: list[ServiceDefinition],
    service_name_overrides: dict[str, str],
    uow: UnitOfWork,
) -> None:
    """Recreate the deployed services from ``service_definitions``."""
    if service_definitions:
        await reconcile_services_on_upgrade(
            deployment_id=deployment.id,
            environment_id=deployment.environment_id,
            new_service_definitions=service_definitions,
            uow=uow,
            service_name_overrides=service_name_overrides or None,
        )
    else:
        await delete_services_for_deployment(deployment_id=deployment.id, uow=uow)


async def adopt_restored_instance(
    deployment_id: UUID,
    instance_id: UUID,
    uow: UnitOfWork,
) -> bool:
    """Record the instance a restore put back as the deployment's active instance.

    An in-place restore of the backup of an earlier instance puts that
    instance's ``StyrminDeployment`` and ``HelmRelease`` back, so the cluster
    runs that instance's application version and config. This writes the same
    state to the database, so that the deployment's version, config and
    parameters, its driver binding and its active instance match what runs.
    Without it, the next update builds its instance from the later state and
    applies it over the restored one.

    Nothing is applied to the cluster: it already runs the instance. When the
    instance is bound to another driver version than the deployment, the
    deployment's components and deployed services are set to that driver
    version's, with the service names the deployment has.

    Args:
        deployment_id: The deployment the restore went into.
        instance_id: The instance the restored backup was taken of.
        uow: The unit of work to use.

    Returns:
        bool: ``True`` when the active instance changed, ``False`` when the
            instance already was the active one, the deployment has no active
            instance, or the instance does not belong to the deployment.
    """
    async with uow:
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )
        instance_model = await uow.application_instances.get(instance_id)
        if instance_model is None or instance_model.deployment_id != deployment.id:
            logger.warning(
                "Restored instance {} does not belong to deployment {}; "
                "the active instance is left as it is",
                instance_id,
                deployment.id,
            )
            return False
        instance = Instance(
            id=instance_model.id,
            name=instance_model.name,
            application_version=instance_model.application_version,
            status=InstanceStatus(instance_model.status.value),
            context=GlobalContext.model_validate(instance_model.context),
            application_driver_version_id=instance_model.application_driver_version_id,
            deployment_id=instance_model.deployment_id,
            sequence=instance_model.sequence,
        )
        active_instance = deployment.active_instance
        if active_instance is None or active_instance.id == instance.id:
            # A deployment without an active instance is not given one by a restore.
            return False

        if (
            instance.application_driver_version_id
            != deployment.application_driver_version_id
        ):
            driver_version = await uow.application_driver_versions.get(
                id=instance.application_driver_version_id
            )
            assert driver_version is not None, "Driver version not found"
            deployment.set_components(
                [
                    Component.create(
                        name=name,
                        config=component.config.model_dump(
                            mode="json", exclude_none=True
                        ),
                        enabled=component.enabled,
                    )
                    for name, component in (
                        instance.context.components.items()
                        if instance.context.components is not None
                        else []
                    )
                ]
            )
            service_definitions = parse_service_definitions(driver_version.services)
            service_overrides, _ = await _resolve_service_overrides(
                deployment=deployment,
                service_definitions=service_definitions,
                service_name_overrides=None,
                uow=uow,
            )
            await _reconcile_services_for_version(
                deployment=deployment,
                service_definitions=service_definitions,
                service_name_overrides=service_overrides,
                uow=uow,
            )
            deployment.application_driver_version_id = (
                instance.application_driver_version_id
            )

        deployment.application_version = instance.application_version
        deployment.config = (
            instance.context.deployment.config.model_dump(
                mode="json", exclude_none=True
            )
            or None
        )
        deployment.parameters = dict(instance.context.parameters)
        deployment.set_active_instance(instance=instance)

        await uow.deployments.save(deployment=deployment)
        await uow.commit()
        logger.info(
            "Restored instance {} (version {}) is now the active instance of "
            "deployment {}; it was {}",
            instance.id,
            instance.application_version,
            deployment.id,
            active_instance.id,
        )
        return True


async def redeploy_for_environment_update(
    deployment: Deployment,
    uow: UnitOfWork,
) -> Task | None:
    """Redeploy a deployment in response to an environment-config change.

    Generates a new :class:`ApplicationInstance` from the deployment (which
    now resolves against the just-updated environment config flowing through
    :func:`_resolve_instance_context`), sets it as the active instance,
    transitions the deployment into ``DEPLOYING``, dispatches the
    reconciliation Task via :func:`apply_state`, and persists the deployment.
    Returns the dispatched Task so the caller (the env-config fanout in
    :func:`services.environments.update_environment`) can collect it.

    The helper does NOT change the deployment's ``application_version``,
    ``parameters``, or service overrides — it only regenerates the active
    instance against the deployment's current bound driver. This is the
    "redeploy at the current version" primitive that the env-config fanout
    needs (data-model.md §2.3 / FR-006/FR-010).

    Mirrors the post-version-decision portion of
    :func:`update_deployment_version` (the steps that run after the version
    is decided and the new driver/components are bound). Kept as a separate
    function rather than refactoring ``update_deployment_version`` to call
    it: ``update_deployment_version`` carries extra version-specific
    bookkeeping (service-overrides preservation, services-discovery
    reconcile on driver change) that is not relevant to a same-version
    redeploy. The duplication is intentional and bounded — see the comment
    inside ``update_deployment_version`` for the cross-reference.

    Returns ``None`` without touching the deployment when it is ``RESTORING``:
    a restore is about to delete and recreate that namespace wholesale, so a
    concurrent ``apply_state`` races Velero for the same objects with an
    undefined outcome. ``restore_environment_backup`` already excludes the
    deployments it is restoring by construction; this guard closes the gap
    ADR-055 flagged for restores started outside the current fan-out — and it
    is what protects a clone's counterparts, which sit in ``RESTORING`` until
    their cross-target restore lands (research D8).
    """
    if deployment.status == DeploymentState.RESTORING:
        logger.info(
            "redeploy_skipped_restoring deployment_id={} environment_id={}",
            deployment.id,
            deployment.environment_id,
        )
        return None

    current_instance = deployment.active_instance

    new_instance = await generate_instance_from_deployment(
        deployment=deployment,
        uow=uow,
    )
    deployment.set_active_instance(instance=new_instance)
    deployment.set_status(DeploymentState.DEPLOYING)

    await uow.deployments.save(deployment=deployment)
    task = await apply_state(
        deployment=deployment,
        current_instance=current_instance,
        uow=uow,
        task_type=TaskType.UPDATE_INSTANCE,
    )
    await uow.tasks.save(task=task)

    return task


def effective_dedicated_ingress(
    environment_config: EnvironmentConfig, cluster_config: ClusterConfig
) -> DedicatedIngressConfig | None:
    """The environment's own ``dedicated_ingress``, else the cluster's.

    Any object, including ``{}``, enables the controller; only an absent or null
    key disables it.
    """
    if environment_config.dedicated_ingress is not None:
        return environment_config.dedicated_ingress
    return cluster_config.dedicated_ingress


async def _resolve_dedicated_ingress(
    environment_id: UUID,
    uow: UnitOfWork,
) -> DedicatedIngressConfig | None:
    """Load the environment and its cluster, and return their :func:`effective_dedicated_ingress`."""
    environment = await uow.environments.get(environment_id)
    if environment is None:
        return None
    cluster = await uow.clusters.get(environment.cluster_id)
    return effective_dedicated_ingress(
        EnvironmentConfig.model_validate(environment.config or {}),
        ClusterConfig.model_validate(
            cluster.config or {} if cluster is not None else {}
        ),
    )


async def _bind_component_configs(
    uow: UnitOfWork,
    environment_id: UUID,
    component_configs: Iterable[ComponentConfig],
    upcoming_deployments: Mapping[UUID, str],
) -> dict[str, dict]:
    """Bind the deployment references of the component configs a driver version gives, by component name."""
    return {
        component.name: await bind_deployment_references(
            uow,
            environment_id,
            component.config,
            path_prefix=f"component[{component.name}].config",
            upcoming_deployments=upcoming_deployments,
        )
        for component in component_configs
    }


async def _ensure_ingress_controller(
    environment_id: UUID,
    uow: UnitOfWork,
    created_by_user_id: UUID,
) -> None:
    """Ensure a dedicated ingress controller is deployed for the environment.

    If dedicated_ingress is configured and no internal deployment exists,
    creates one. If one exists but is not healthy, raises an error.
    If dedicated_ingress is not configured, does nothing.

    Args:
        created_by_user_id: Attribution for the system-managed internal
            deployment when it must be created. Threaded through from the
            outer mutation so the FK to ``user`` is satisfied.
    """
    dedicated_ingress = await _resolve_dedicated_ingress(environment_id, uow)
    if dedicated_ingress is None:
        return

    # Check for existing internal ingress deployment
    existing = await uow.deployments.find_internal_by_environment(environment_id)
    if existing is not None:
        if existing.status == DeploymentState.RUNNING:
            return
        if existing.status == DeploymentState.FAILED:
            raise IngressControllerNotHealthyError(
                "The dedicated ingress controller has failed. "
                "Resolve the ingress controller issue before deploying applications."
            )
        if existing.status == DeploymentState.DELETING:
            # A second controller would collide with the old one's pinned node
            # port or load balancer IP, so wait for the teardown to finish.
            raise IngressControllerNotHealthyError(
                "The dedicated ingress controller is being removed. "
                "Retry once the removal completes."
            )
        # PENDING — still deploying, let it proceed
        return

    await create_ingress_controller(environment_id, uow, created_by_user_id)


async def create_ingress_controller(
    environment_id: UUID,
    uow: UnitOfWork,
    created_by_user_id: UUID,
) -> Deployment:
    """Create the environment's internal ingress controller deployment and dispatch it.

    Callers check first that no live controller exists for the environment.
    """
    ingress_driver = await uow.application_drivers.get_by_name(
        name=INTERNAL_DRIVER_NAME
    )
    if ingress_driver is None:
        raise ApplicationDriverNotFoundError(
            f"Internal driver '{INTERNAL_DRIVER_NAME}' not found. "
            "Ensure Styrmin startup completed successfully."
        )

    # Find the driver version (latest by the canonical ordering)
    if not ingress_driver.versions:
        raise ApplicationDriverNotFoundError(
            f"No version found for internal driver '{INTERNAL_DRIVER_NAME}'"
        )
    ingress_driver_version = max(ingress_driver.versions, key=_driver_version_sort_key)

    logger.info(
        "Creating internal ingress controller deployment for environment={}",
        environment_id,
    )

    existing_names = await uow.deployments.find_names_with_prefix(
        INTERNAL_DRIVER_NAME, environment_id
    )
    ingress_name = generate_deployment_name(INTERNAL_DRIVER_NAME, existing_names)

    ingress_deployment = Deployment.create(
        application_version=ingress_driver_version.version,
        application_driver_version_id=ingress_driver_version.id,
        environment_id=environment_id,
        created_by_user_id=created_by_user_id,
        internal=True,
        name=ingress_name,
    )

    current_instance = ingress_deployment.active_instance
    instance = await generate_instance_from_deployment(
        deployment=ingress_deployment,
        uow=uow,
    )
    ingress_deployment.set_active_instance(instance=instance)

    await uow.deployments.save(ingress_deployment)
    ingress_task = await apply_state(
        deployment=ingress_deployment,
        current_instance=current_instance,
        uow=uow,
        task_type=(
            TaskType.CREATE_INSTANCE
            if current_instance is None
            else TaskType.UPDATE_INSTANCE
        ),
    )
    await uow.tasks.save(ingress_task)
    return ingress_deployment


@overload
async def deploy_application(
    driver_name: str,
    version: str | None,
    environment_id: UUID,
    uow: UnitOfWork,
    created_by_user_id: UUID,
    deployment_config: dict | None = ...,
    deployment_parameters: dict | None = ...,
    deployment_name: str | None = ...,
    service_name_overrides: dict[str, str] | None = ...,
    driver_version_id: UUID | None = ...,
    skip_initial_reconcile: Literal[False] = ...,
    release_reference: str | None = ...,
    deployment_id: UUID | None = ...,
    upcoming_deployments: Mapping[UUID, str] | None = ...,
    config_is_captured: bool = ...,
) -> Task: ...


@overload
async def deploy_application(
    driver_name: str,
    version: str | None,
    environment_id: UUID,
    uow: UnitOfWork,
    created_by_user_id: UUID,
    deployment_config: dict | None = ...,
    deployment_parameters: dict | None = ...,
    deployment_name: str | None = ...,
    service_name_overrides: dict[str, str] | None = ...,
    driver_version_id: UUID | None = ...,
    *,
    skip_initial_reconcile: Literal[True],
    release_reference: str | None = ...,
    deployment_id: UUID | None = ...,
    upcoming_deployments: Mapping[UUID, str] | None = ...,
    config_is_captured: bool = ...,
) -> UUID: ...


async def deploy_application(
    driver_name: str,
    version: str | None,
    environment_id: UUID,
    uow: UnitOfWork,
    created_by_user_id: UUID,
    deployment_config: dict | None = None,
    deployment_parameters: dict | None = None,
    deployment_name: str | None = None,
    service_name_overrides: dict[str, str] | None = None,
    driver_version_id: UUID | None = None,
    skip_initial_reconcile: bool = False,
    release_reference: str | None = None,
    deployment_id: UUID | None = None,
    upcoming_deployments: Mapping[UUID, str] | None = None,
    config_is_captured: bool = False,
) -> Task | UUID:
    """Instantiate an application in the given environment.

    Args:
        driver_name: The name of the application driver.
        version: The version of the application. If None or empty, the driver's
            default_version is used (from the pinned driver version when one is
            given, otherwise from the latest driver version declaring one).
        environment_id: The id of the environment to instantiate the application in.
        uow: The unit of work to use.
        created_by_user_id: The id of the user creating the deployment. Used for
            audit attribution exposed via ``Deployment.createdBy`` in the API.
        deployment_config: Optional deployment configuration.
        deployment_parameters: Optional parameter values.
        deployment_name: Optional custom name for the deployment. If not provided,
            a name is auto-generated as <driver_name>-<N>.
        driver_version_id: Pin a specific driver version instead of latest-wins
            resolution. Must belong to ``driver_name`` and support the resolved
            application version.
        skip_initial_reconcile: Create the deployment without dispatching the
            initial ``apply_state`` reconciliation, and start it in the
            ``RESTORING`` state instead of ``PENDING``. Used for an
            environment clone's counterpart deployments (research D5): the
            cross-target restore rebuilds their namespace from the capture and
            deletes whatever is in it first, so reconciling here would only
            create resources the restore immediately destroys. Everything
            else still runs — ``_ensure_ingress_controller`` (whose internal
            ingress deployment is never part of a capture),
            ``create_services_for_deployment`` and
            ``generate_instance_from_deployment`` — because the counterpart's
            service rows and instance context are what the restore's recovery
            step builds its CR body from. Returns the deployment's id in this
            mode, since no Task is dispatched. The ``RESTORING`` state also
            makes the existing restoring-deployment mutation guards protect the
            counterpart until its restore lands (research D8).
        release_reference: Pin the deployment's Helm release name instead of
            deriving ``styrmin-<deployment id>``. Only the clone flow passes
            it: a counterpart **adopts the source's release name** so the
            restored Helm release, its storage record and the
            ``meta.helm.sh/release-*`` ownership annotations on the restored
            chart objects all agree, and Flux performs an *upgrade* rather
            than an install that would fail Helm's ownership check (research
            D2). The value sticks for the deployment's whole life — see
            ``services.context._resolve_release_reference``.
        deployment_id: The id to give the new deployment, when the caller chose
            it in advance (an environment clone's counterpart); a new id otherwise.
        upcoming_deployments: The other deployments that the caller's operation
            is about to create, by id, with their names. An affinity term may name
            them and the new deployment itself.
        config_is_captured: The configuration is one that an environment clone copies
            from its source. The resource override and quantity rules do not apply
            to it, so that the counterpart can hold what the source holds (035).

    Raises:
        InvalidContextError: If the context is invalid.
        InvalidReplicaCountError, UnknownComponentReplicaOverrideError,
        SingletonReplicaOverrideError: If a replica override is not an integer
            of 1 or more, or the driver version cannot apply it.
        UnknownServiceIngressOverrideError, ServiceIngressNotBuiltError: If a service
            ingress override targets a service the driver version does not declare, or
            declares with a scope other than external (#598).
        DeploymentNameValidationError: If the provided name is invalid.
        DeploymentNameConflictError: If the provided name is already in use.
        UnresolvableAffinityReferenceError: If an affinity term in the config, or
            in a component config of the driver version, names a deployment that
            is not a live deployment of the environment.
        UnknownComponentResourceOverrideError, ComponentContainerNotDeclaredError: If
            a resource override is on a component that the driver version cannot
            apply it to.
        InvalidResourceQuantityError: If a resource quantity breaks a write rule.
        ResourceRequestExceedsLimitError: If a resource request is above its limit,
            in the configuration or in the values that a component would get.
        DriverVersionNotFoundError: If the pinned driver version does not exist.
        InvalidVersionSyntaxError: If ``version`` is not a parseable application
            version string.
        InvalidVersionError: If no driver version (or the pinned one) supports
            the resolved version, or the pin belongs to a different driver.

    Returns:
        Task: the task created for the application instantiation, or the
        created deployment's id when ``skip_initial_reconcile`` is set. The
        clone finds its counterpart by this id, because a user can rename the
        deployment as soon as it is committed (#493).
    """

    if deployment_config is None:
        deployment_config = {}

    # Pydantic validation runs after driver lookup so we can surface the
    # typed ``UnknownComponentEnvVarError`` (FR-010) ahead of the generic
    # context-validation error.

    # Treat empty string as no version provided
    if version is not None and version.strip() == "":
        version = None

    async with uow:
        # Get the application
        application = await uow.application_drivers.get_by_name(name=driver_name)
        if application is None:
            raise ApplicationDriverNotFoundError(
                f"Application driver {driver_name} not found in the database"
            )

        # Explicit pin: validate ownership, derive the version from the pin's
        # default when none was provided, then check the pin's specifier.
        pinned_driver_version = None
        if driver_version_id is not None:
            pinned_driver_version = await _load_pinned_driver_version(
                driver_version_id=driver_version_id,
                application_driver=application,
                uow=uow,
            )
            if version is None:
                version = pinned_driver_version.default_version
                if version is None:
                    raise InvalidVersionError(
                        f"No version specified and pinned driver version "
                        f"{pinned_driver_version.id} declares no default version"
                    )
            _ensure_pin_supports_version(pinned_driver_version, version)

        # If no version provided, resolve the default_version declared by the
        # latest driver version (per _driver_version_sort_key) that has one.
        if version is None:
            version = next(
                (
                    driver_version.default_version
                    for driver_version in sorted(
                        application.versions,
                        key=_driver_version_sort_key,
                        reverse=True,
                    )
                    if driver_version.default_version
                ),
                None,
            )
            if version is None:
                raise InvalidVersionError(
                    f"No version specified and no default version found for driver {driver_name}"
                )

        # Get the application driver version: the pin when given, otherwise
        # the latest driver version whose specifier matches the version.
        application_driver_version = (
            pinned_driver_version
            if pinned_driver_version is not None
            else _resolve_latest_matching_version(
                application_driver=application, app_version=version
            )
        )

        if application_driver_version is None:
            raise InvalidVersionError(
                f"Version {version} is not supported by the application driver "
                f"{driver_name} (supported: {_supported_ranges(application)})"
            )

        # A new deployment has no stored values: each block of the config is an addition.
        _validate_config_write(
            deployment_config,
            stored_config=None,
            driver_name=driver_name,
            driver_version=application_driver_version,
            application_version=version,
            config_is_captured=config_is_captured,
        )

        # Get the environment
        environment = await uow.environments.get(environment_id)
        if environment is None:
            raise EnvironmentNotFoundError(
                f"Environment {environment_id} could not be found"
            )

        # Resolve deployment name. Uniqueness scope is per-environment
        # and ignores tombstoned deployments (so operators can reuse
        # the name of a previously-deleted deployment in the same env).
        resolved_name: str
        if deployment_name and deployment_name.strip():
            try:
                resolved_name = validate_deployment_name(deployment_name)
            except ValueError as e:
                raise DeploymentNameValidationError(str(e)) from e

            existing = await uow.deployments.get_by_name(resolved_name, environment_id)
            if existing is not None:
                raise DeploymentNameConflictError(
                    f"A deployment named '{resolved_name}' already exists "
                    "in this environment"
                )
        else:
            # Auto-generate name from driver name. Tombstoned names are
            # excluded from the prefix search so the auto-generator can
            # reclaim the lowest free suffix.
            existing_names = await uow.deployments.find_names_with_prefix(
                driver_name, environment_id
            )
            resolved_name = generate_deployment_name(driver_name, existing_names)

        # A term may name the new deployment itself (FR-007). Bound before the
        # ingress controller is dispatched, so a refused term starts nothing.
        new_id = deployment_id or uuid4()
        upcoming = {**(upcoming_deployments or {}), new_id: resolved_name}
        deployment_config = await bind_deployment_references(
            uow,
            environment_id,
            deployment_config,
            path_prefix="deployment.config",
            upcoming_deployments=upcoming,
        )
        component_configs = await _bind_component_configs(
            uow,
            environment_id,
            application_driver_version.component_configs,
            upcoming,
        )
        _validate_resource_limits(
            deployment_config,
            environment_config=environment.config,
            deployment_config=deployment_config,
            component_configs=component_configs,
            config_is_captured=config_is_captured,
        )

        # Ensure dedicated ingress controller is deployed if configured (FR-009).
        # The internal ingress deployment is system-managed; we attribute it to
        # the user who triggered the first deploy in the environment so the FK
        # to ``user`` is satisfied and the audit trail still resolves.
        await _ensure_ingress_controller(
            environment_id=environment_id,
            uow=uow,
            created_by_user_id=created_by_user_id,
        )

        # Validate and resolve parameter values against driver definitions
        definitions = parse_parameter_definitions(application_driver_version.parameters)
        resolved_parameters = validate_parameter_values(
            definitions=definitions,
            values=deployment_parameters,
        )

        # Create the deployment
        deployment = Deployment.create(
            application_version=version,
            application_driver_version_id=application_driver_version.id,
            environment_id=environment_id,
            created_by_user_id=created_by_user_id,
            config=deployment_config,
            parameters=resolved_parameters,
            name=resolved_name,
            id=new_id,
        )

        if skip_initial_reconcile:
            # A counterpart is not "pending deployment" — it is waiting on its
            # cross-target restore, and the existing restoring-deployment
            # guards keep ordinary mutations off it until then (research D8).
            deployment.set_status(DeploymentState.RESTORING)

        for component in application_driver_version.component_configs:
            deployment.add_component(
                component=Component.create(
                    name=component.name,
                    config=component_configs[component.name],
                    enabled=True,
                ),
            )

        # Save deployment early so deployed-service FK constraint is satisfied
        await uow.deployments.save(deployment=deployment)

        # Create deployed service records if driver declares services.
        # Must happen before context generation so the context query
        # finds this deployment's own services (has_own_services).
        service_definitions = parse_service_definitions(
            application_driver_version.services
        )
        if service_definitions:
            await create_services_for_deployment(
                deployment_id=deployment.id,
                environment_id=environment_id,
                service_definitions=service_definitions,
                uow=uow,
                service_name_overrides=service_name_overrides,
            )

        current_instance = deployment.active_instance
        # Generate the instance from the deployment
        instance = await generate_instance_from_deployment(
            deployment=deployment,
            uow=uow,
            release_reference=release_reference,
            upcoming_deployments=upcoming,
        )
        # Set the new instance as the active one
        deployment.set_active_instance(instance=instance)

        if skip_initial_reconcile:
            # No apply_state: the deployment row, its services and its active
            # instance are persisted, but nothing is reconciled into the
            # cluster. The caller (the clone flow) drives convergence through
            # the cross-target restore instead.
            await uow.deployments.save(deployment=deployment)
            await uow.commit()
            logger.info(
                "deploy_application_reconcile_skipped deployment_id={} "
                "environment_id={} instance_id={}",
                deployment.id,
                environment_id,
                instance.id,
            )
            return deployment.id

        # Save again to persist active_application_instance_id
        await uow.deployments.save(deployment=deployment)

        # Get the task from the reconciliation workflow
        task = await apply_state(
            deployment=deployment,
            current_instance=current_instance,
            uow=uow,
            task_type=TaskType.CREATE_INSTANCE,
        )

        await uow.tasks.save(task=task)

        await uow.commit()

        result = await uow.tasks.find(id=task.id)
        assert result is not None, "Task not found"
        return result


_DELETE_ALLOWED_STATES = {
    DeploymentState.PENDING,
    DeploymentState.DEPLOYING,
    DeploymentState.RUNNING,
    DeploymentState.FAILED,
}


async def delete_deployment(
    deployment_id: UUID,
    uow: UnitOfWork,
) -> Task:
    """Request deletion of a deployment.

    Patches ``spec.deletionRequested = true`` on the cluster-side
    StyrminDeployment CRD and creates a born-complete ``DELETE_DEPLOYMENT``
    task with a succeeded "Request the deletion" step and a pending teardown
    step. The operator drives teardown asynchronously; callers observe
    ``Deployment.status`` transition through ``DELETING`` to ``DELETED`` via
    the existing reconciliation status reporter.

    Idempotent: a second call while the deployment is already ``DELETING``
    returns the most recent existing ``DELETE_DEPLOYMENT`` task without
    re-issuing the patch. A call against a deployment in ``DELETED`` raises
    ``DeploymentNotFoundError`` (intentional conflation with unknown id).

    When the CR does not exist, for example because the create failed before
    it wrote the CR, the operator has nothing to tear down: the deployment
    goes to ``DELETING`` at once, and the status reporter's ``Deleted`` report
    for a ``DELETING`` deployment without a CR tombstones it. A namespace that
    the create wrote before it failed stays in the cluster. For a ``RUNNING``
    deployment, a missing CR means that something other than Styrmin deleted
    it; the deletion goes on and logs a warning. While a change is still
    applied (``PENDING`` or ``DEPLOYING``), its flow can still write the CR,
    so the deletion is refused.

    Raises:
        DeploymentNotFoundError: id is unknown OR the deployment is already
            tombstoned (status DELETED / deleted_at set).
        DeploymentRestoringError: the deployment is currently restoring;
            deletion is refused for data-integrity reasons.
        DeploymentRolloutInProgressError: the CR does not exist and the
            deployment is ``PENDING`` or ``DEPLOYING``.
    """
    async with uow:
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None or deployment.deleted_at is not None:
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )

        if deployment.status == DeploymentState.DELETED:
            # Defence in depth: deleted_at IS NULL was the primary guard
            # above; this branch covers the (impossible-but-cheap) case
            # where status is DELETED with deleted_at unset.
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )

        if deployment.status == DeploymentState.RESTORING:
            raise DeploymentRestoringError()

        if deployment.status == DeploymentState.DELETING:
            # Idempotent: return the most recent existing DELETE_DEPLOYMENT
            # task without issuing a new patch. find_by_deployment is
            # ordered newest-first (see repository/tasks.py).
            existing_tasks = await uow.tasks.find_by_deployment(deployment_id)
            for prior in existing_tasks:
                if prior.type == TaskType.DELETE_DEPLOYMENT:
                    return prior
            # Fall through if no prior task exists (e.g. legacy migrated row).

        if deployment.status not in _DELETE_ALLOWED_STATES and (
            deployment.status != DeploymentState.DELETING
        ):
            # This should not happen given the enum is closed, but keep an
            # explicit guard so future state additions surface a clear error.
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} cannot be deleted from "
                f"state {deployment.status.value}"
            )

        requested_at = datetime.now(UTC)
        try:
            await _patch_deletion_requested(deployment_id)
        except CustomResourceNotFound as exc:
            # The flow of a change that is still applied can write the
            # StyrminDeployment after this request.
            if deployment.status in _ROLLOUT_STATES:
                raise DeploymentRolloutInProgressError(
                    deployment_id=deployment_id,
                    deployment_name=deployment.name,
                    status=deployment.status.value,
                ) from exc
            # The operator has nothing to tear down, for example after a create
            # that failed before it wrote the StyrminDeployment. A namespace
            # that the create wrote before it failed stays in the cluster
            # (spec 029 follow-ups.md). The status reporter reports a DELETING
            # deployment without a StyrminDeployment as Deleted, which
            # tombstones it and ends the teardown step.
            if deployment.status == DeploymentState.FAILED:
                logger.info(
                    "deployment_delete_without_styrmin_deployment deployment_id={} "
                    "status={}: no StyrminDeployment to patch, marking it deleting",
                    deployment_id,
                    deployment.status.value,
                )
            else:
                # A running deployment has a StyrminDeployment unless something
                # other than Styrmin deleted it; its resources may remain.
                logger.warning(
                    "deployment_delete_without_styrmin_deployment deployment_id={} "
                    "status={}: the StyrminDeployment of a deployment that is not "
                    "failed is missing, so the operator removes nothing; marking it "
                    "deleting. Remove what remains in its namespace by hand.",
                    deployment_id,
                    deployment.status.value,
                )
            deployment.set_status(DeploymentState.DELETING)
            await uow.deployments.save(deployment)
        patched_at = datetime.now(UTC)

        # Create a born-complete DELETE_DEPLOYMENT task. The mutation acks
        # immediately; the status reporter's reports move its teardown step
        # (see services/deployment_status.py).
        task = _born_complete_delete_task(deployment_id)
        await uow.tasks.save(task=task)
        await _record_delete_steps(task, requested_at, patched_at, uow)
        await uow.commit()

        result = await uow.tasks.find(id=task.id)
        assert result is not None, "Task not found"
        return result


async def _record_delete_steps(
    task: Task, requested_at: datetime, patched_at: datetime, uow: UnitOfWork
) -> None:
    """Record the CR patch as done; the operator's teardown waits for its first report.

    The request interrupts the open operator-phase steps of the deployment's older tasks.
    """
    parent = StepParent.of_task(task.id)
    request = await open_step(parent, *steps.DELETE_REQUEST, requested_at, uow=uow)
    await succeed_step(request, patched_at, uow=uow)
    await supersede_operator_steps(task.id, patched_at, uow=uow)
    await add_pending_steps(parent, [steps.OPERATOR_TEARDOWN], patched_at, uow=uow)


async def request_cluster_teardown(deployment_id: UUID) -> bool:
    """Ask the operator to tear a deployment's cluster resources down.

    Flips ``spec.deletionRequested`` on the ``StyrminDeployment`` CR — the same
    single signal :func:`delete_deployment` uses. The operator's
    ``deletionRequested`` handler removes the Services, the HelmRelease (so Flux
    uninstalls the chart), the NetworkPolicies and Secrets, and finally the
    namespace itself.

    Unlike :func:`delete_deployment` this writes nothing to the database and
    enforces no state guard, because its caller —
    :func:`~styrmin_backend.services.environments.delete_environment` — removes
    the deployment *rows* wholesale and must work from any state, including the
    ``RESTORING`` counterparts of an in-flight clone (spec SC-005: discarding a
    clone is always allowed).

    Best-effort by design: a deployment whose CR was never created (a clone
    counterpart that never reconciled) or that is already torn down has nothing
    to patch, and an unreachable cluster must not strand the database rows that
    keep the environment undeletable.

    Returns:
        ``True`` when the CR was patched, ``False`` when it could not be.
    """
    try:
        await _patch_deletion_requested(deployment_id)
    except Exception as exc:
        logger.warning(
            "deployment_teardown_request_failed deployment_id={} error={}",
            deployment_id,
            exc,
        )
        return False
    return True


_ROLLOUT_STATES = (DeploymentState.PENDING, DeploymentState.DEPLOYING)
# A FAILED rollout leaves the previous release, and a restore the backed-up one, which can still use the controller.
_REMOVAL_BLOCKING_STATES = (
    *_ROLLOUT_STATES,
    DeploymentState.FAILED,
    DeploymentState.RESTORING,
)


def rendered_dedicated_ingress(
    deployment: Deployment,
) -> DedicatedIngressConfig | None:
    """The ``dedicated_ingress`` value the deployment's active instance was rendered with."""
    active = deployment.active_instance
    if active is None:
        return None
    return active.context.instance.config.dedicated_ingress


async def _applications_moved_off_controller(
    environment_id: UUID, applications: list[Deployment], uow: UnitOfWork
) -> bool:
    """Return True when no application uses or waits for the environment's controller (research D5)."""
    if any(
        application.status in _REMOVAL_BLOCKING_STATES for application in applications
    ):
        return False
    if any(
        rendered_dedicated_ingress(application) is not None
        for application in applications
    ):
        return False
    return await _resolve_dedicated_ingress(environment_id, uow) is None


async def tear_down_unused_ingress_controller(
    environment_id: UUID,
    uow: UnitOfWork,
) -> int:
    """Request deletion of the environment's internal ingress controller once
    no application depends on it.

    That is the case when no user-facing deployment is left (#252), or when
    the environment no longer takes a dedicated ingress, every application's
    active instance was rendered without one, no application is rolling out,
    FAILED or RESTORING, and the controller is not rolling out (021 research
    D5). The status reporter runs the check again when an application reaches
    RUNNING, FAILED or DELETED, and when the controller reaches FAILED.

    Runs inside the caller's unit of work and does not commit. The row goes to
    ``DELETING`` at once so new deployments stop reusing it; the status
    reporter tombstones it like any other deployment (ADR-008).

    Returns:
        The number of controllers whose deletion was requested.
    """
    if await uow.deployments.find_internal_by_environment(environment_id) is None:
        return 0
    deployments = await uow.deployments.find_all_by_environment(environment_id)
    controllers = [
        deployment
        for deployment in deployments
        if deployment.internal and deployment.status != DeploymentState.DELETING
    ]
    applications = [deployment for deployment in deployments if not deployment.internal]
    if not controllers:
        return 0
    if applications:
        if not await _applications_moved_off_controller(
            environment_id, applications, uow
        ):
            return 0
        controllers = [
            ingress for ingress in controllers if ingress.status not in _ROLLOUT_STATES
        ]

    removed = 0
    for ingress in controllers:
        requested_at = datetime.now(UTC)
        try:
            await _patch_deletion_requested(ingress.id)
        except CustomResourceNotFound:
            # Nothing on the cluster: the reporter's synthetic Deleted report
            # tombstones the DELETING row.
            pass
        except Exception as exc:
            logger.warning(
                "ingress_controller_teardown_request_failed environment_id={} "
                "deployment_id={} error={}",
                environment_id,
                ingress.id,
                exc,
            )
            continue

        logger.info(
            "Requested deletion of internal ingress controller deployment={} "
            "for environment={}: no application uses it",
            ingress.id,
            environment_id,
        )
        ingress.set_status(DeploymentState.DELETING)
        await uow.deployments.save(ingress)
        task = _born_complete_delete_task(ingress.id)
        await uow.tasks.save(task=task)
        await _record_delete_steps(task, requested_at, datetime.now(UTC), uow)
        removed += 1
    return removed


async def _patch_deletion_requested(deployment_id: UUID) -> None:
    """Set ``spec.deletionRequested`` on the deployment's ``StyrminDeployment`` CR.

    The CR name and namespace both follow the ``styrmin-{deployment_id}``
    convention (CR name == namespace for platform-managed deployments).
    """
    crd_name = get_kubernetes_reference(deployment_id)
    await patch_custom_resource(
        plural=CRD_PLURAL,
        reference=crd_name,
        group=CRD_GROUP,
        version=CRD_VERSION,
        namespace=crd_name,
        patch=[{"op": "add", "path": "/spec/deletionRequested", "value": True}],
    )


def _born_complete_delete_task(deployment_id: UUID) -> Task:
    return Task(
        id=uuid4(),
        type=TaskType.DELETE_DEPLOYMENT,
        deployment_id=deployment_id,
        status=TaskStatus.SUCCESS,
        prefect_flow_run_id=None,
    )
