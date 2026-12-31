"""Write-time checks of resource quantities and of per-component resource overrides (035).

A write is checked in the order of the error codes:

1. :func:`validate_submitted_resources`, on the raw config and before Pydantic validation, so that a
   malformed quantity returns ``INVALID_RESOURCE_QUANTITY`` and not ``INVALID_CONTEXT``. It checks
   the component of each override, then the quantities.
2. :func:`validate_level_resource_limits` and :func:`validate_effective_resource_limits`, on
   configs that Pydantic validation accepted. They refuse a request above its limit.

A clone copies the configurations of its source. It leaves out the first check for them, and passes
``skip_unreadable`` to the two others, so that only a request above its limit refuses the clone.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from functools import partial
from typing import Any, Literal
from uuid import UUID

from styrmin_sdk.driver_format.context.validation.resources.limits import (
    ResourceLevel,
    check_requests_within_limits,
)
from styrmin_sdk.driver_format.context.validation.resources.quantity import (
    check_quantities,
    iter_quantities,
)

from styrmin_backend.context.models.components import ProvenanceLevel
from styrmin_backend.context.models.config import ResourceRequirements
from styrmin_backend.services.context import resource_injection_enabled
from styrmin_backend.services.env_vars.exceptions import (
    ComponentContainerNotDeclaredError,
)
from styrmin_backend.services.resources.exceptions import (
    UnknownComponentResourceOverrideError,
)

ConfigLevel = Literal["environment", "deployment"]


def _overrides(config: dict[str, Any] | None) -> Iterator[tuple[str, Any]]:
    """Yield ``(component, resources)`` for each component block whose override holds a quantity."""
    components = (config or {}).get("components")
    if not isinstance(components, dict):
        return
    for name, block in components.items():
        if isinstance(block, dict) and any(iter_quantities(block.get("resources"))):
            yield name, block["resources"]


def _scheduling_resources(config: dict[str, Any] | None) -> object:
    scheduling = (config or {}).get("scheduling")
    return scheduling.get("resources") if isinstance(scheduling, dict) else None


def _resource_level(
    source: ProvenanceLevel,
    path: str,
    resources: object,
) -> ResourceLevel:
    parsed = (
        None if resources is None else ResourceRequirements.model_validate(resources)
    )
    return ResourceLevel(source, path, parsed)


def _validate_override_targets(
    config: dict[str, Any] | None,
    *,
    containers_by_component: Mapping[str, str | None],
    stored_config: dict[str, Any] | None,
    checked_against: str,
) -> None:
    stored = dict(_overrides(stored_config))
    for name, resources in _overrides(config):
        # The stored override sent again, field by field: ``1`` and ``1000m`` differ.
        if dict(iter_quantities(resources)) == dict(iter_quantities(stored.get(name))):
            continue
        if name not in containers_by_component:
            raise UnknownComponentResourceOverrideError(
                component_name=name,
                known_components=list(containers_by_component),
                checked_against=checked_against,
            )
        if not containers_by_component[name]:
            raise ComponentContainerNotDeclaredError(
                component_name=name,
                components_with_container=[
                    component
                    for component, container in containers_by_component.items()
                    if container
                ],
                override="resources",
                checked_against=checked_against,
            )


def validate_submitted_resources(
    config: dict[str, Any] | None,
    *,
    level: ConfigLevel,
    containers_by_component: Mapping[str, str | None] | None = None,
    stored_config: dict[str, Any] | None = None,
    checked_against: str = "",
) -> None:
    """Check the component of each override, then each quantity, that a write submits.

    Args:
        config: The submitted configuration.
        level: Which configuration it is. The path of a refused quantity starts with it.
        containers_by_component: Each component that the driver version declares after the write,
            with its component container. ``None`` for an environment, which holds no override.
        stored_config: The configuration before the write. Its overrides may be sent again, and
            an override may be removed.
        checked_against: The driver version, named by the errors.

    Raises:
        UnknownComponentResourceOverrideError: An added or changed override is on an undeclared
            component.
        ComponentContainerNotDeclaredError: An added or changed override is on a component without
            a component container.
        InvalidResourceQuantityError: A quantity breaks a write rule.
    """
    if containers_by_component is not None:
        _validate_override_targets(
            config,
            containers_by_component=containers_by_component,
            stored_config=stored_config,
            checked_against=checked_against,
        )
    check_quantities(
        _scheduling_resources(config), path=f"{level}.config.scheduling.resources"
    )
    for name, resources in _overrides(config):
        check_quantities(resources, path=f"{level}.config.components.{name}.resources")


def validate_level_resource_limits(
    config: dict[str, Any] | None,
    *,
    level: ConfigLevel,
    deployment_id: UUID | None = None,
    deployment_name: str | None = None,
    skip_unreadable: bool = False,
) -> None:
    """Refuse a request above its limit in ``scheduling.resources`` or in one override of a config.

    Raises:
        ResourceRequestExceedsLimitError: A request is above its limit.
        InvalidResourceQuantityError: A value to compare cannot be read.
    """
    check = partial(
        check_requests_within_limits,
        deployment_id=deployment_id,
        deployment_name=deployment_name,
        skip_unreadable=skip_unreadable,
    )
    check(
        [
            _resource_level(
                level,
                f"{level}.config.scheduling.resources",
                _scheduling_resources(config),
            )
        ]
    )
    for name, resources in _overrides(config):
        path = f"{level}.config.components.{name}.resources"
        check([_resource_level("component", path, resources)], component_name=name)


def validate_effective_resource_limits(
    *,
    environment_config: dict[str, Any] | None,
    deployment_config: dict[str, Any] | None,
    component_configs: Mapping[str, dict[str, Any]],
    deployment_id: UUID | None = None,
    deployment_name: str | None = None,
    skip_unreadable: bool = False,
) -> None:
    """Refuse a request above its limit in the values that the pods of a deployment get.

    A component with an applied override is compared twice: with the override, and without it, as
    its ``Job``, ``CronJob``, ``DaemonSet`` and ``ReplicaSet`` workloads get the values. Values
    that reach no pod are left out: resource injection is off, or the override is on a component
    without a component container or on an undeclared one.

    Args:
        environment_config: The configuration of the environment of the deployment.
        deployment_config: The configuration of the deployment that will be in effect.
        component_configs: Each component of the deployment, with the config that its driver
            version gives it. Empty for a driver without components.
        deployment_id: The deployment, named by the error.
        deployment_name: The name of the deployment, named by the error.
        skip_unreadable: Leave out a value that cannot be read, instead of refusing it.

    Raises:
        ResourceRequestExceedsLimitError: A request is above its limit.
        InvalidResourceQuantityError: A value to compare cannot be read.
    """
    check = partial(
        check_requests_within_limits,
        deployment_id=deployment_id,
        deployment_name=deployment_name,
        skip_unreadable=skip_unreadable,
    )
    shared = [
        _resource_level(
            "environment",
            "environment.config.scheduling.resources",
            _scheduling_resources(environment_config),
        ),
        _resource_level(
            "deployment",
            "deployment.config.scheduling.resources",
            _scheduling_resources(deployment_config),
        ),
    ]
    if not component_configs:
        if resource_injection_enabled(deployment_config, {}, ""):
            check(shared)
        return
    overrides = dict(_overrides(deployment_config))
    for name, component_config in component_configs.items():
        if not resource_injection_enabled(deployment_config, component_config, name):
            continue
        driver_default = _resource_level(
            "component",
            f"component[{name}].config.scheduling.resources",
            _scheduling_resources(component_config),
        )
        applied = name in overrides and bool(component_config.get("container"))
        if applied:
            path = f"deployment.config.components.{name}.resources"
            override = _resource_level("component", path, overrides[name])
            check([*shared, driver_default, override], component_name=name)
        check([*shared, driver_default], component_name=name, without_override=applied)
