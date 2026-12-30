from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

import strawberry
from loguru import logger

from styrmin_backend.api.definitions.application_driver.model import (
    ApplicationDriverVersion,
)
from styrmin_backend.api.definitions.deployment_status.model import (
    DeploymentStatusType,
)
from styrmin_backend.api.definitions.pod_status.model import (
    PodStatus as PodStatusType,
)
from styrmin_backend.api.definitions.service.model import (
    DeployedService as DeployedServiceType,
)
from styrmin_backend.api.definitions.user.model import User as UserType
from styrmin_backend.api.resolvers import resolve_related
from styrmin_backend.api.scalars import JSON
from styrmin_backend.context.fqdn import (
    compute_external_url,
    compute_primary_fqdn,
    compute_service_address,
    service_gets_ingress,
)
from styrmin_backend.context.models.config import (
    ComponentConfigBlock,
    DeploymentConfig,
    EnvironmentConfig,
    ResolvedConfig,
    ResourceSpec,
    parse_service_overrides,
)
from styrmin_backend.domain.models import Component as ComponentEntity
from styrmin_backend.domain.models import (
    Deployment as DeploymentEntity,
)
from styrmin_backend.domain.models import (
    Instance as ApplicationInstanceEntity,
)
from styrmin_backend.services.component_container.overrides import override_applies
from styrmin_backend.services.exceptions import (
    ApplicationDriverVersionNotFoundError,
    EnvironmentNotFoundError,
)

if TYPE_CHECKING:
    from styrmin_backend.api.definitions.environment.model import Environment


@strawberry.type
class Component:
    id: UUID
    name: str
    enabled: bool
    container: str | None = strawberry.field(
        default=None,
        description=(
            "The component container declared by the deployment's pinned driver "
            "version, or null when it declares none. See `ComponentConfig.container`."
        ),
    )

    @classmethod
    def from_instance(cls, instance: ComponentEntity) -> Component:
        return cls(
            id=instance.id,
            name=instance.name,
            enabled=instance.enabled,
            # Rows copied before 017 have no ``container`` key.
            container=instance.config.get("container"),
        )


@strawberry.type(
    description=(
        "A single environment variable to inject into rendered containers.\n\n"
        "WARNING: This surface is for non-secret values only. The platform "
        "stores values in plaintext and exposes them through any query that "
        "selects them. Do not store credentials, API keys, or other secret "
        "material here — use the dedicated secret env var path (separate "
        "ticket) once available."
    )
)
class EnvVar:
    name: str = strawberry.field(
        description="POSIX-portable env var name, matching ^[A-Za-z_][A-Za-z0-9_]*$."
    )
    value: str = strawberry.field(
        description=(
            "The value to set. May be the empty string. NOT for secret "
            "material; see the EnvVar type description."
        )
    )


@strawberry.type(
    description=(
        "A bundle of environment variables targeting one component of a "
        "deployment. Applicable env vars are injected by a post-render patch "
        "into the component container the driver declares. ``isOrphaned`` "
        "flags blocks whose component the deployment's current driver no "
        "longer declares; ``isApplicable`` flags whether the env vars can "
        "reach any container. Non-applicable blocks remain visible in the "
        "API but are NOT injected into rendered pods."
    )
)
class ComponentEnvVars:
    component: str = strawberry.field(description="Name of the targeted component.")
    env_vars: list[EnvVar] = strawberry.field(
        description="The effective env vars set on this component (env+dep+component merged)."
    )
    is_orphaned: bool = strawberry.field(
        description=(
            "True when the deployment's current driver no longer declares "
            "this component (the upgrade renamed or removed it). Orphaned "
            "blocks are visible in the API but are NOT injected into "
            "rendered pods, so the user can audit and clean them up."
        )
    )
    is_applicable: bool = strawberry.field(
        description=(
            "False when these env vars cannot reach any container: the "
            "component is orphaned (`isOrphaned`) or the driver declares no "
            "component container for it. Stored values are kept but not "
            "injected."
        )
    )


@strawberry.type(
    description=(
        "The container ``command``/``args`` override targeting one component "
        "of a deployment. Applicable overrides are applied by a post-render "
        "patch to the component container the driver declares. "
        "``isOrphaned`` flags blocks whose component the deployment's current "
        "driver no longer declares; ``isApplicable`` flags whether the "
        "override can reach a container. Non-applicable blocks remain visible "
        "in the API but are NOT applied to rendered pods. "
        "``command``/``args`` are ``null`` when no override is set for that "
        "slot (the chart's own value applies)."
    )
)
class ComponentContainerOverrides:
    component: str = strawberry.field(description="Name of the targeted component.")
    command: list[str] | None = strawberry.field(
        description=(
            "Resolved entrypoint override for this component, or ``null`` "
            "when unset (the chart/image default applies)."
        )
    )
    args: list[str] | None = strawberry.field(
        description=(
            "Resolved args override for this component, or ``null`` when "
            "unset (the chart/image default applies)."
        )
    )
    is_orphaned: bool = strawberry.field(
        description=(
            "True when the deployment's current driver no longer declares "
            "this component (the upgrade renamed or removed it). Orphaned "
            "blocks are visible in the API but are NOT applied to rendered "
            "pods, so the operator can audit and clean them up."
        )
    )
    is_applicable: bool = strawberry.field(
        description=(
            "False when the override cannot reach a container: the component "
            "is orphaned (`isOrphaned`) or the driver declares no component "
            "container for it. The stored values are kept but not applied."
        )
    )


@strawberry.type(
    description=(
        "The image override for one component's component container. Orphaned "
        "or non-applicable overrides stay visible but are not rendered."
    )
)
class ComponentImageOverride:
    component: str = strawberry.field(description="Name of the targeted component.")
    reference: str = strawberry.field(
        description="The stored image reference, `{{ app.version }}` tokens included."
    )
    resolved_reference: str = strawberry.field(
        description=(
            "`reference` with every `{{ app.version }}` token replaced by the "
            "deployment's `applicationVersion`."
        )
    )
    is_orphaned: bool = strawberry.field(
        description=(
            "True when the deployment's current driver no longer declares this "
            "component (the upgrade renamed or removed it)."
        )
    )
    is_applicable: bool = strawberry.field(
        description=(
            "False when the override cannot reach a container: the component is "
            "orphaned (`isOrphaned`) or the driver declares no component container "
            "for it. The stored reference is kept but not rendered."
        )
    )


@strawberry.enum(
    name="ReplicaSource",
    description="Where a component's replica count comes from.",
)
class ReplicaSource(Enum):
    """GraphQL mirror of the service-layer ``ReplicaSource``, with the same values."""

    OVERRIDE = strawberry.enum_value(
        "override", description="The user's replica override on this deployment."
    )
    DRIVER_DEFAULT = strawberry.enum_value(
        "driver_default",
        description=(
            "components.<name>.replicas in the driver version, or 1 for a "
            "singleton component."
        ),
    )
    CHART = strawberry.enum_value(
        "chart",
        description=(
            "No replica patch: the chart's own count applies. Styrmin does not read it."
        ),
    )


@strawberry.type(
    description=(
        "The replica count of one component of a deployment and where it comes "
        "from. One row per component the bound driver version declares, plus one "
        "per orphaned replica override."
    )
)
class ComponentReplicas:
    component: str = strawberry.field(description="Name of the component.")
    count: int | None = strawberry.field(
        description=(
            "The count Styrmin applies while the component runs. Null when the "
            "source is CHART or the row is orphaned. A stopped component runs 0 "
            "pods whatever this is; see Deployment.components[].enabled."
        )
    )
    source: ReplicaSource = strawberry.field(description="Where `count` comes from.")
    override: int | None = strawberry.field(
        description=(
            "The stored replica override, applied or not. Null when none is stored."
        )
    )
    singleton: bool = strawberry.field(
        description="The bound driver version marks the component singleton: true."
    )
    is_orphaned: bool = strawberry.field(
        description="The bound driver version no longer declares the component."
    )
    is_applicable: bool = strawberry.field(
        description=(
            "False when a stored override is not applied: the component is "
            "orphaned, or the override is above 1 on a singleton component."
        )
    )


@strawberry.type(
    name="ResourceSpec",
    description="Pod-container resource ``requests`` or ``limits``.",
)
class ResourceSpecType:
    cpu: str | None
    memory: str | None
    ephemeral_storage: str | None
    extended: JSON

    @classmethod
    def from_spec(cls, spec: ResourceSpec | None) -> ResourceSpecType | None:
        """Return the values of ``spec``, or ``None`` when it sets no quantity."""
        if spec is None or not (
            spec.cpu or spec.memory or spec.ephemeral_storage or spec.extended
        ):
            return None
        return cls(
            cpu=spec.cpu,
            memory=spec.memory,
            ephemeral_storage=spec.ephemeral_storage,
            extended=spec.extended,
        )


@strawberry.type(
    name="ResourceRequirements",
    description="Container resource requirements (``requests`` and ``limits``).",
)
class ResourceRequirementsType:
    requests: ResourceSpecType | None
    limits: ResourceSpecType | None


@strawberry.type(
    description=(
        "The stored resource override of one component of a deployment. An "
        "override that is not applicable stays visible and changes no pod."
    )
)
class ComponentResources:
    component: str = strawberry.field(description="Name of the targeted component.")
    resources: ResourceRequirementsType = strawberry.field(
        description="The stored requests and limits."
    )
    is_orphaned: bool = strawberry.field(
        description="The driver version of the deployment does not declare this component."
    )
    is_applicable: bool = strawberry.field(
        description=(
            "False when the override changes no pod: orphaned, no component "
            "container, or resource injection off."
        )
    )


@strawberry.type(
    description=(
        "The stored ingress override of one service of a deployment, as set "
        "through `services` on the deployment config input."
    )
)
class ServiceIngressOverride:
    name: str = strawberry.field(description="The driver service name.")
    ingress_class: str | None = strawberry.field(
        description="Ingress class for this service only. Null when not overridden."
    )
    fqdn_suffix: str | None = strawberry.field(
        description="FQDN suffix for this service only. Null when not overridden."
    )
    tls: bool | None = strawberry.field(
        description="Whether TLS hosts are requested for this service. Null when not set."
    )


@strawberry.type
class ResolvedComponentScheduling:
    """Per-component effective scheduling configuration plus provenance.

    ``config`` is the fully merged :class:`SchedulingConfig` as a JSON dict
    (shape defined in
    ``specs/001-pod-scheduling-config/contracts/scheduling-config.schema.json``).
    ``provenance`` maps each effective field (dotted path) to the level
    that contributed its final value —
    ``"environment" | "deployment" | "component"``.
    """

    component_name: str
    config: JSON
    provenance: JSON


@strawberry.type
class ApplicationInstance:
    id: UUID
    name: str
    status: str
    application_version: str
    application_driver_version_id: UUID
    deployment_id: UUID

    instance: strawberry.Private[ApplicationInstanceEntity]

    @strawberry.field
    async def application_driver_version(
        self, info: strawberry.Info
    ) -> ApplicationDriverVersion:
        return await resolve_related(
            info,
            "application_driver_versions",
            self.application_driver_version_id,
            ApplicationDriverVersion,
            ApplicationDriverVersionNotFoundError,
        )

    @classmethod
    def from_instance(cls, instance: ApplicationInstanceEntity) -> ApplicationInstance:
        return cls(
            id=instance.id,
            name=instance.name,
            status=instance.status,
            application_version=instance.application_version,
            application_driver_version_id=instance.application_driver_version_id,
            deployment_id=instance.deployment_id,
            instance=instance,
        )


def _component_containers(deployment: DeploymentEntity) -> dict[str, str | None]:
    """Map each deployment component to its component container (``None`` if undeclared)."""
    return {c.name: c.config.get("container") for c in (deployment.components or [])}


@strawberry.type
class Deployment:
    id: UUID
    name: str
    status: str
    config: JSON
    parameters: JSON = strawberry.field(default_factory=dict)
    application_version: str
    application_driver_version_id: UUID
    environment_id: UUID
    internal: bool
    deleted_at: datetime | None = None
    created_by_user_id: strawberry.Private[UUID]

    instance: strawberry.Private[DeploymentEntity]

    @strawberry.field
    def application_instance(self) -> ApplicationInstance | None:
        if self.instance.active_instance:
            return ApplicationInstance.from_instance(self.instance.active_instance)
        return None

    @strawberry.field
    def components(self) -> list[Component]:
        return [
            Component.from_instance(component) for component in self.instance.components
        ]

    @strawberry.field
    async def environment(
        self, info: strawberry.Info
    ) -> Annotated[
        "Environment",
        strawberry.lazy("styrmin_backend.api.definitions.environment.model"),
    ]:
        from styrmin_backend.api.definitions.environment.model import Environment

        return await resolve_related(
            info,
            "environments",
            self.environment_id,
            Environment,
            EnvironmentNotFoundError,
        )

    @strawberry.field
    async def application_driver_version(
        self, info: strawberry.Info
    ) -> ApplicationDriverVersion:
        return await resolve_related(
            info,
            "application_driver_versions",
            self.application_driver_version_id,
            ApplicationDriverVersion,
            ApplicationDriverVersionNotFoundError,
        )

    @strawberry.field
    async def deployed_services(
        self, info: strawberry.Info
    ) -> list[DeployedServiceType]:
        uow = info.context["uow"]
        async with uow:
            services = await uow.deployed_services.get_by_deployment_id(self.id)

            # Resolve config hierarchy to get fqdn_suffix and external URL settings
            environment = await uow.environments.get(self.instance.environment_id)
            fqdn_suffix: str | None = None
            ingress_class: str | None = None
            external_url_scheme: str | None = None
            external_url_port: int | None = None
            environment_name: str = ""
            app_name: str = ""

            if environment is not None:
                cluster_config = (
                    environment.cluster.config if environment.cluster else {}
                )
                resolved = {
                    **(cluster_config or {}),
                    **(environment.config or {}),
                    **(self.instance.config or {}),
                }
                fqdn_suffix = resolved.get("fqdn_suffix")
                ingress_class = resolved.get("ingress_class")
                external_url_scheme = resolved.get("external_url_scheme")
                external_url_port = resolved.get("external_url_port")
                environment_name = environment.name

            driver_version = await uow.application_driver_versions.get(
                self.instance.application_driver_version_id
            )
            if driver_version is not None:
                app_name = driver_version.application_driver.name

            primary_fqdn = compute_primary_fqdn(app_name, str(self.id), fqdn_suffix)
            primary_url = compute_external_url(
                primary_fqdn, external_url_scheme, external_url_port
            )

            # The address function reads only the resolved class and suffix.
            resolved_config = ResolvedConfig(
                ingress_class=ingress_class,
                fqdn_suffix=fqdn_suffix,
            )
            stored_overrides = parse_service_overrides(self.instance.config)

            results: list[DeployedServiceType] = []
            for s in services:
                # An override applies only to a service whose Ingress Styrmin builds
                # (the rule that the context and the Ingress builder use).
                is_external = s.scope == "external"
                override = (
                    stored_overrides.get(s.driver_service_name)
                    if service_gets_ingress(s.scope, s.kind)
                    else None
                )
                address = compute_service_address(
                    resolved_config,
                    override,
                    service_host=s.resolved_name,
                    environment_name=environment_name,
                    app_name=app_name,
                    deployment_id=self.id,
                )
                human_readable_fqdn = address.human_readable_fqdn
                results.append(
                    DeployedServiceType.from_instance(
                        s,
                        primary_fqdn=primary_fqdn,
                        human_readable_fqdn=human_readable_fqdn,
                        primary_url=primary_url,
                        human_readable_url=compute_external_url(
                            human_readable_fqdn,
                            external_url_scheme,
                            external_url_port,
                        ),
                        ingress_class=address.ingress_class if is_external else None,
                        ingress_class_overridden=(
                            override is not None and override.ingress_class is not None
                        ),
                        fqdn_suffix_overridden=(
                            override is not None and override.fqdn_suffix is not None
                        ),
                    )
                )
            return results

    @strawberry.field
    async def pod_statuses(self, info: strawberry.Info) -> list[PodStatusType]:
        """Latest pod status snapshots for this deployment."""
        from styrmin_backend.services.pod_status import get_pod_statuses

        uow = info.context["uow"]
        statuses = await get_pod_statuses(uow=uow, deployment_id=self.id)
        return [PodStatusType.from_instance(s) for s in statuses]

    @strawberry.field
    async def resolved_scheduling(
        self, info: strawberry.Info
    ) -> list[ResolvedComponentScheduling]:
        """Return the effective :class:`SchedulingConfig` per component plus
        per-field provenance (US5). Drivers that want to read the merged
        values in their Jinja templates use ``context.components[*].scheduling``;
        this GraphQL field surfaces the same data read-only to the API.

        Validation / resolution errors are propagated as typed service
        exceptions (``InvalidSchedulingConfigError``,
        ``UnknownComponentInConfigError``,
        ``UnresolvableAffinityReferenceError``) with a ``path`` identifying
        the offending config scope so the API error extension can surface
        actionable diagnostics. A missing deployment (race with deletion)
        is logged and returns an empty list.
        """
        from styrmin_backend.services.context import (
            _extract_scheduling,
            component_resource_override,
            resolve_component_scheduling,
        )

        uow = info.context["uow"]
        async with uow:
            deployment = await uow.deployments.find(self.id)
            if deployment is None:
                logger.warning(
                    "resolved_scheduling: deployment {} not found (likely "
                    "deleted between parent query and sub-field resolution)",
                    self.id,
                )
                return []
            environment = await uow.environments.get(deployment.environment_id)
            env_config = environment.config if environment is not None else None
            dep_config = deployment.config
            components = deployment.components or []

        env_scheduling = _extract_scheduling(
            env_config, path="environment.config.scheduling"
        )
        dep_scheduling = _extract_scheduling(
            dep_config, path="deployment.config.scheduling"
        )
        dep_cfg = DeploymentConfig.model_validate(dep_config) if dep_config else None
        blocks = (dep_cfg.components if dep_cfg else None) or {}
        results: list[ResolvedComponentScheduling] = []
        for component in components:
            comp_scheduling = _extract_scheduling(
                component.config,
                path=f"component[{component.name}].config.scheduling",
            )
            resolved, provenance, _ = await resolve_component_scheduling(
                uow,
                deployment.environment_id,
                env=env_scheduling,
                dep=dep_scheduling,
                comp=comp_scheduling,
                component_name=component.name,
                resource_override=component_resource_override(
                    blocks, component.name, component.config.get("container")
                ),
            )
            results.append(
                ResolvedComponentScheduling(
                    component_name=component.name,
                    config=resolved.model_dump(exclude_none=True, mode="json"),
                    provenance=dict(provenance),
                )
            )
        return results

    @strawberry.field(
        description=(
            "Effective deployment-level env vars (after merging environment "
            "& deployment scopes, but BEFORE component-level overrides). "
            "Empty when none are set."
        )
    )
    async def env_vars(self, info: strawberry.Info) -> list[EnvVar]:
        """Resolve the effective deployment-level env vars.

        Mirrors the merge done by the resolver: environment-scope values are
        layered first, deployment-scope values overwrite per-key (FR-002
        deepest-wins). For US1 environment-scope env vars are not yet
        wired through write-side validation but the read-side merge
        already honours them so US2 only adds the write path.
        """
        from styrmin_backend.services.env_vars.resolver import EnvVarsResolver

        uow = info.context["uow"]
        async with uow:
            deployment = await uow.deployments.find(self.id)
            if deployment is None:
                logger.warning(
                    "env_vars: deployment {} not found (likely deleted "
                    "between parent query and sub-field resolution)",
                    self.id,
                )
                return []
            environment = await uow.environments.get(deployment.environment_id)
            env_config_raw = environment.config if environment is not None else None
            dep_config_raw = deployment.config

        env_cfg = (
            EnvironmentConfig.model_validate(env_config_raw) if env_config_raw else None
        )
        dep_cfg = (
            DeploymentConfig.model_validate(dep_config_raw) if dep_config_raw else None
        )

        resolved = EnvVarsResolver.resolve_for_deployment(
            environment=env_cfg,
            deployment=dep_cfg,
            component_env_vars=None,
        )
        return [
            EnvVar(name=k, value=v) for k, v in resolved.deployment_effective.items()
        ]

    @strawberry.field(
        description=(
            "Per-component effective env vars, including orphaned blocks "
            "(``isOrphaned=true``). Component-level entries override "
            "deployment- and environment-level entries on a per-key basis "
            "(FR-002 deepest-wins). Non-applicable blocks "
            "(``isApplicable=false``: component renamed or removed by a driver "
            "upgrade, or no component container declared) are visible here "
            "but skipped by the post-render injector so no env entries reach "
            "rendered pods."
        )
    )
    async def component_env_vars(self, info: strawberry.Info) -> list[ComponentEnvVars]:
        """Resolve effective env vars per declared component.

        Pulls per-component blocks from
        ``DeploymentConfig.components[<name>].env_vars`` and merges them with
        the environment + deployment scopes via :class:`EnvVarsResolver`.
        Components without an explicit block still appear in the result with
        the deployment-level merged dict (the merge falls through to the
        ``deployment`` layer). Live components for which the merged dict is
        empty are omitted to keep the surface tidy. Orphaned blocks
        (US5 / FR-029..FR-033) are always surfaced regardless of dict size —
        their whole purpose is user visibility after a driver upgrade.
        ``isApplicable`` reads the component container from the deployment's
        components, which mirror its pinned driver version.
        """
        from styrmin_backend.services.env_vars.resolver import EnvVarsResolver

        uow = info.context["uow"]
        async with uow:
            deployment = await uow.deployments.find(self.id)
            if deployment is None:
                logger.warning(
                    "component_env_vars: deployment {} not found (likely "
                    "deleted between parent query and sub-field resolution)",
                    self.id,
                )
                return []
            environment = await uow.environments.get(deployment.environment_id)
            env_config_raw = environment.config if environment is not None else None
            dep_config_raw = deployment.config
            containers = _component_containers(deployment)
            driver_components = list(containers)

        env_cfg = (
            EnvironmentConfig.model_validate(env_config_raw) if env_config_raw else None
        )
        dep_cfg = (
            DeploymentConfig.model_validate(dep_config_raw) if dep_config_raw else None
        )

        component_env_vars: dict[str, dict[str, str] | None] = {}
        if dep_cfg is not None:
            for name, block in (dep_cfg.components or {}).items():
                component_env_vars[name] = block.env_vars

        resolved = EnvVarsResolver.resolve_for_deployment(
            environment=env_cfg,
            deployment=dep_cfg,
            component_env_vars=component_env_vars,
            driver_components=driver_components,
        )

        results: list[ComponentEnvVars] = []
        for entry in resolved.components:
            # Live entries with an empty merged dict are dropped so the
            # surface stays tidy (a component declared by the driver but
            # carrying no env vars at any layer adds no signal). Orphans are
            # always surfaced — their visibility is the whole point of US5.
            if not entry.resolved.is_orphaned and not entry.resolved.config:
                continue
            results.append(
                ComponentEnvVars(
                    component=entry.component_name,
                    env_vars=[
                        EnvVar(name=k, value=v)
                        for k, v in entry.resolved.config.items()
                    ],
                    is_orphaned=entry.resolved.is_orphaned,
                    is_applicable=override_applies(
                        containers.get(entry.component_name),
                        entry.resolved.is_orphaned,
                    ),
                )
            )
        return results

    @strawberry.field(
        description=(
            "Per-component container ``command``/``args`` overrides, including "
            "orphaned blocks (``isOrphaned=true``). Component-scope only — "
            "there is NO environment/deployment layering. Live components with "
            "neither slot set are omitted to keep the surface tidy. "
            "Non-applicable blocks (``isApplicable=false``: component renamed "
            "or removed by a driver upgrade, or no component container "
            "declared) are visible here but skipped by the post-render patch "
            "so no value reaches a rendered pod. Cleared slots are returned as "
            "``null``."
        )
    )
    async def component_container_overrides(
        self, info: strawberry.Info
    ) -> list[ComponentContainerOverrides]:
        """Resolve container overrides per declared component.

        Pulls per-component blocks from ``DeploymentConfig.components[<name>]``
        and runs :class:`ContainerOverridesResolver` (direct per-component
        lookup, no merge). Orphaned blocks are always surfaced regardless of
        whether they carry both slots — their purpose is operator visibility
        after a driver upgrade. ``isApplicable`` reads the component container
        from the deployment's components, which mirror its pinned driver version.
        """
        from styrmin_backend.services.container_overrides.resolver import (
            ContainerOverridesResolver,
        )

        uow = info.context["uow"]
        async with uow:
            deployment = await uow.deployments.find(self.id)
            if deployment is None:
                logger.warning(
                    "component_container_overrides: deployment {} not found "
                    "(likely deleted between parent query and sub-field "
                    "resolution)",
                    self.id,
                )
                return []
            dep_config_raw = deployment.config
            containers = _component_containers(deployment)
            driver_components = list(containers)

        dep_cfg = (
            DeploymentConfig.model_validate(dep_config_raw) if dep_config_raw else None
        )

        component_blocks: dict[str, ComponentConfigBlock | None] = {}
        if dep_cfg is not None:
            component_blocks = dict(dep_cfg.components or {})

        entries = ContainerOverridesResolver.resolve_for_deployment(
            component_overrides=component_blocks,
            driver_components=driver_components,
        )

        results: list[ComponentContainerOverrides] = []
        for entry in entries:
            # Live entries with neither slot set carry no override signal —
            # drop them to keep the surface tidy. Orphans are always surfaced.
            if (
                not entry.resolved.is_orphaned
                and entry.resolved.command is None
                and entry.resolved.args is None
            ):
                continue
            results.append(
                ComponentContainerOverrides(
                    component=entry.component_name,
                    command=entry.resolved.command,
                    args=entry.resolved.args,
                    is_orphaned=entry.resolved.is_orphaned,
                    is_applicable=override_applies(
                        containers.get(entry.component_name),
                        entry.resolved.is_orphaned,
                    ),
                )
            )
        return results

    @strawberry.field(
        description=(
            "Per-component image overrides: live components by name, then orphaned "
            "blocks (``isOrphaned=true``) by name. Components without an override "
            "are omitted."
        )
    )
    async def component_image_overrides(
        self, info: strawberry.Info
    ) -> list[ComponentImageOverride]:
        from styrmin_backend.services.image_overrides.reference import (
            substitute_app_version,
        )
        from styrmin_backend.services.image_overrides.resolver import (
            ImageOverridesResolver,
        )

        uow = info.context["uow"]
        async with uow:
            deployment = await uow.deployments.find(self.id)
            if deployment is None:
                logger.warning(
                    "component_image_overrides: deployment {} not found (likely "
                    "deleted between parent query and sub-field resolution)",
                    self.id,
                )
                return []
            dep_config_raw = deployment.config
            version = deployment.application_version
            containers = _component_containers(deployment)

        dep_cfg = (
            DeploymentConfig.model_validate(dep_config_raw) if dep_config_raw else None
        )
        entries = ImageOverridesResolver.resolve_for_deployment(
            component_overrides=dict(dep_cfg.components or {}) if dep_cfg else None,
            # The components relationship is unordered; sort for a stable result.
            driver_components=sorted(containers),
        )
        return [
            ComponentImageOverride(
                component=entry.component_name,
                reference=entry.resolved.reference,
                # Leave tokens visible rather than substituting an empty version.
                resolved_reference=(
                    substitute_app_version(entry.resolved.reference, version)
                    if version
                    else entry.resolved.reference
                ),
                is_orphaned=entry.resolved.is_orphaned,
                is_applicable=override_applies(
                    containers.get(entry.component_name), entry.resolved.is_orphaned
                ),
            )
            for entry in entries
        ]

    @strawberry.field(
        description=(
            "One row per component the bound driver version declares, plus one "
            "per orphaned replica override, sorted by component name."
        )
    )
    def component_replicas(self) -> list[ComponentReplicas]:
        from styrmin_backend.context.models.components import (
            driver_version_label,
            parse_stored_replica_declaration,
        )
        from styrmin_backend.services.replicas.resolver import resolve_replicas

        # The parent resolver loaded the deployment; the Component rows mirror the
        # bound driver version's declarations.
        dep_config_raw = self.instance.config
        declared = {c.name: c.config for c in self.instance.components or []}
        driver_version = driver_version_label(
            self.instance.application_driver_version_id
        )

        dep_cfg = (
            DeploymentConfig.model_validate(dep_config_raw) if dep_config_raw else None
        )
        overrides = {
            name: block.replicas
            for name, block in ((dep_cfg.components or {}) if dep_cfg else {}).items()
            if block.replicas is not None
        }

        rows: list[ComponentReplicas] = []
        for name in sorted(set(declared) | set(overrides)):
            override = overrides.get(name)
            if name not in declared:
                rows.append(
                    ComponentReplicas(
                        component=name,
                        count=None,
                        source=ReplicaSource.CHART,
                        override=override,
                        singleton=False,
                        is_orphaned=True,
                        is_applicable=False,
                    )
                )
                continue
            declaration = parse_stored_replica_declaration(
                declared[name], component=name, driver_version=driver_version
            )
            resolved = resolve_replicas(
                declared_replicas=declaration.replicas,
                singleton=declaration.singleton,
                override=override,
                is_orphaned=False,
            )
            rows.append(
                ComponentReplicas(
                    component=name,
                    count=resolved.count,
                    source=ReplicaSource(resolved.source.value),
                    override=override,
                    singleton=declaration.singleton,
                    is_orphaned=False,
                    is_applicable=override is None or resolved.override_applies,
                )
            )
        return rows

    @strawberry.field(
        description="One row for each stored resource override, sorted by component name."
    )
    def component_resources(self) -> list[ComponentResources]:
        from styrmin_backend.services.context import resource_injection_enabled

        # The parent resolver loaded the deployment; the Component rows mirror the
        # bound driver version's declarations.
        dep_config_raw = self.instance.config
        declared = {c.name: c.config for c in self.instance.components or []}
        dep_cfg = (
            DeploymentConfig.model_validate(dep_config_raw) if dep_config_raw else None
        )
        blocks = (dep_cfg.components if dep_cfg else None) or {}

        rows: list[ComponentResources] = []
        for name, block in sorted(blocks.items()):
            if block.resources is None:
                continue
            is_orphaned = name not in declared
            component_config = declared.get(name, {})
            is_applicable = override_applies(
                component_config.get("container"), is_orphaned
            ) and resource_injection_enabled(dep_config_raw, component_config, name)
            rows.append(
                ComponentResources(
                    component=name,
                    resources=ResourceRequirementsType(
                        requests=ResourceSpecType.from_spec(block.resources.requests),
                        limits=ResourceSpecType.from_spec(block.resources.limits),
                    ),
                    is_orphaned=is_orphaned,
                    is_applicable=is_applicable,
                )
            )
        return rows

    @strawberry.field(
        description=(
            "The stored ingress overrides of this deployment's services, sorted "
            "by service name. Empty when none is stored. Read `deployedServices` "
            "for the effective class and host of each service."
        )
    )
    def service_ingress_overrides(self) -> list[ServiceIngressOverride]:
        stored = parse_service_overrides(self.instance.config)
        return [
            ServiceIngressOverride(
                name=name,
                ingress_class=stored[name].ingress_class,
                fqdn_suffix=stored[name].fqdn_suffix,
                tls=stored[name].tls,
            )
            for name in sorted(stored)
        ]

    @strawberry.field
    async def crd_status(self, info: strawberry.Info) -> DeploymentStatusType | None:
        """Latest StyrminDeployment status snapshot for this deployment."""
        from styrmin_backend.services.deployment_status import (
            get_deployment_status,
        )

        uow = info.context["uow"]
        status = await get_deployment_status(deployment_id=self.id, uow=uow)
        if status is None:
            return None
        return DeploymentStatusType.from_instance(status)

    @strawberry.field
    async def created_by(self, info: strawberry.Info) -> UserType:
        """The user who created this deployment.

        The returned ``User`` type role-gates its admin-only fields per
        ADR-017: a non-admin caller selecting ``role`` / ``effectiveRole``
        / ``active`` / ``groups`` / ``createdOn`` / ``updatedOn`` receives
        a field-level ``FORBIDDEN`` error, while ``id`` / ``username`` /
        ``displayName`` always resolve.
        """
        from sqlalchemy.orm import selectinload
        from sqlmodel import select

        from styrmin_backend.db.models import User as UserDBModel

        uow = info.context["uow"]
        # Eager-load groups for ``effectiveRole`` so the User serialiser
        # does not trigger a lazy load on a closed async session.
        result = await uow.session.exec(
            select(UserDBModel)
            .where(UserDBModel.id == self.created_by_user_id)
            .options(selectinload(UserDBModel.groups))  # type: ignore[arg-type]
        )
        user = result.first()
        assert user is not None, (
            "Deployment.created_by_user_id is a non-null FK; the user row "
            "must exist for any deployment that resolves this field."
        )
        return UserType.from_instance(user)

    @strawberry.field(
        description=(
            "Username of the user who created this deployment, or ``null`` "
            "if the creator row has been removed (forward-compatible with "
            "``ondelete=SET NULL`` even though the FK is currently non-null). "
            "Unlike ``createdBy``, this field is NOT admin-gated — drivers "
            "and the UI can surface attribution without elevated access per "
            "FR-028."
        )
    )
    async def created_by_username(self, info: strawberry.Info) -> str | None:
        from sqlmodel import select

        from styrmin_backend.db.models import User as UserDBModel

        if self.created_by_user_id is None:
            return None
        uow = info.context["uow"]
        result = await uow.session.exec(
            select(UserDBModel.username).where(
                UserDBModel.id == self.created_by_user_id
            )
        )
        username = result.first()
        return username if username is not None else None

    @classmethod
    def from_instance(cls, instance: DeploymentEntity) -> Deployment:
        return cls(
            id=instance.id,
            name=instance.name,
            status=instance.status,
            config=instance.config or {},
            parameters=instance.parameters,
            application_version=instance.application_version,
            application_driver_version_id=instance.application_driver_version_id,
            environment_id=instance.environment_id,
            internal=instance.internal,
            deleted_at=instance.deleted_at,
            created_by_user_id=instance.created_by_user_id,
            instance=instance,
        )
