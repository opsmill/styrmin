"""Write checks of resource quantities and of resource overrides (035 T027, data-model.md).

The error codes come in this order: the component of an override, then the quantities, then a
request above its limit.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from styrmin_backend.services.env_vars.exceptions import (
    ComponentContainerNotDeclaredError,
)
from styrmin_backend.services.resources.exceptions import (
    InvalidResourceQuantityError,
    ResourceRequestExceedsLimitError,
    UnknownComponentResourceOverrideError,
)
from styrmin_backend.services.resources.validator import (
    validate_effective_resource_limits,
    validate_level_resource_limits,
    validate_submitted_resources,
)

CHECKED_AGAINST = "driver simple-app version 4 (application version 1.0.0)"
DEPLOYMENT_ID = UUID("2f6c3b9a-8d1e-4c57-9a44-5b0f7e2d1c38")
CONTAINERS = {"server": "server", "database": "database", "cache": None}
COMPONENTS: dict[str, dict[str, Any]] = {
    "server": {"container": "server"},
    "database": {
        "container": "database",
        "scheduling": {"resources": {"limits": {"memory": "1Gi"}}},
    },
    "cache": {},
}


def _config(
    scheduling: dict[str, Any] | None = None, **overrides: dict[str, Any] | None
) -> dict[str, Any]:
    """A config with ``scheduling.resources`` and the resource override of each named component."""
    config: dict[str, Any] = {}
    if scheduling is not None:
        config["scheduling"] = {"resources": scheduling}
    if overrides:
        config["components"] = {
            name: {"resources": resources} for name, resources in overrides.items()
        }
    return config


def _submit(
    config: dict[str, Any] | None, *, stored: dict[str, Any] | None = None
) -> None:
    validate_submitted_resources(
        config,
        level="deployment",
        containers_by_component=CONTAINERS,
        stored_config=stored,
        checked_against=CHECKED_AGAINST,
    )


def _effective(
    environment: dict[str, Any] | None = None,
    deployment: dict[str, Any] | None = None,
    components: dict[str, dict[str, Any]] = COMPONENTS,
    **kwargs: Any,
) -> None:
    validate_effective_resource_limits(
        environment_config=environment,
        deployment_config=deployment,
        component_configs=components,
        **kwargs,
    )


# ---------------------------------------------------------------- component


@pytest.mark.parametrize(
    "stored",
    [None, _config(ghost={"requests": {"cpu": "1"}})],
    ids=["added", "changed"],
)
def test_override_on_an_undeclared_component_is_refused(
    stored: dict[str, Any] | None,
) -> None:
    with pytest.raises(UnknownComponentResourceOverrideError) as excinfo:
        _submit(_config(ghost={"requests": {"cpu": "1000m"}}), stored=stored)

    assert excinfo.value.error_code == "UNKNOWN_COMPONENT_RESOURCE_OVERRIDE"
    assert excinfo.value.error_metadata == {
        "component_name": "ghost",
        "known_components": ["cache", "database", "server"],
        "checked_against": CHECKED_AGAINST,
    }
    assert "'ghost'" in str(excinfo.value)


@pytest.mark.parametrize(
    "stored",
    [None, _config(cache={"requests": {"cpu": "1"}})],
    ids=["added", "changed"],
)
def test_override_on_a_component_without_a_container_is_refused(
    stored: dict[str, Any] | None,
) -> None:
    with pytest.raises(ComponentContainerNotDeclaredError) as excinfo:
        _submit(_config(cache={"requests": {"cpu": "1000m"}}), stored=stored)

    assert excinfo.value.error_code == "COMPONENT_CONTAINER_NOT_DECLARED"
    assert excinfo.value.error_metadata == {
        "component_name": "cache",
        "components_with_container": ["database", "server"],
        "override": "resources",
    }
    assert str(excinfo.value).startswith("Resource override targets component 'cache'")


def test_the_stored_override_sent_again_is_accepted() -> None:
    stored = _config(
        ghost={"requests": {"cpu": "1"}},
        cache={"limits": {"memory": "1Gi", "extended": {}}},
    )

    _submit(
        _config(
            ghost={"requests": {"cpu": "1", "memory": None, "extended": None}},
            cache={"requests": None, "limits": {"memory": "1Gi"}},
        ),
        stored=stored,
    )


@pytest.mark.parametrize(
    "config",
    [
        None,
        {},
        {"components": {"ghost": {}}},
        _config(ghost=None, cache=None),
        _config(ghost={}, cache={"requests": {}, "limits": {"extended": {}}}),
    ],
    ids=["no-config", "empty-config", "block-without-key", "null", "no-quantity"],
)
def test_removed_override_is_accepted(config: dict[str, Any] | None) -> None:
    stored = _config(ghost={"requests": {"cpu": "1"}}, cache={"requests": {"cpu": "1"}})

    _submit(config, stored=stored)


# ---------------------------------------------------------------- quantities


@pytest.mark.parametrize("side", ["requests", "limits"])
@pytest.mark.parametrize(
    ("spec", "key", "value"),
    [
        ({"cpu": "0"}, "cpu", "0"),
        ({"cpu": "-1"}, "cpu", "-1"),
        ({"cpu": "1K"}, "cpu", "1K"),
        ({"memory": "2Gib"}, "memory", "2Gib"),
        ({"memory": "400m"}, "memory", "400m"),
        ({"memory": "1n"}, "memory", "1n"),
        ({"ephemeral_storage": "1u"}, "ephemeral_storage", "1u"),
        ({"extended": {"cpu": "1"}}, "extended.cpu", "1"),
        ({"extended": {"memory": "1Gi"}}, "extended.memory", "1Gi"),
        (
            {"extended": {"ephemeral-storage": "1Gi"}},
            "extended.ephemeral-storage",
            "1Gi",
        ),
        ({"extended": {"nvidia.com/gpu": "0"}}, "extended.nvidia.com/gpu", "0"),
        ({"extended": {"nvidia.com/gpu": 1}}, "extended.nvidia.com/gpu", 1),
        ({"extended": {"nvidia.com/gpu": "0.5"}}, "extended.nvidia.com/gpu", "0.5"),
        ({"extended": {"nvidia.com/gpu": "1500m"}}, "extended.nvidia.com/gpu", "1500m"),
    ],
)
def test_broken_quantity_rule_is_refused(
    side: str, spec: dict[str, Any], key: str, value: str | int
) -> None:
    with pytest.raises(InvalidResourceQuantityError) as excinfo:
        _submit(_config(server={side: spec}))

    assert excinfo.value.error_code == "INVALID_RESOURCE_QUANTITY"
    assert excinfo.value.error_metadata == {
        "path": f"deployment.config.components.server.resources.{side}.{key}",
        "value": value,
    }


@pytest.mark.parametrize("level", ["environment", "deployment"])
def test_quantity_of_scheduling_resources_is_refused(level: str) -> None:
    with pytest.raises(InvalidResourceQuantityError) as excinfo:
        validate_submitted_resources(_config({"limits": {"cpu": "0"}}), level=level)

    assert excinfo.value.error_metadata == {
        "path": f"{level}.config.scheduling.resources.limits.cpu",
        "value": "0",
    }


def test_well_formed_quantities_are_accepted() -> None:
    spec = {
        "cpu": "500m",
        "memory": "1e9",
        "ephemeral_storage": "10Gi",
        "extended": {"nvidia.com/gpu": "1", "example.com/dongle": "2k"},
    }

    _submit(
        _config(
            {"requests": {"cpu": "0.1", "memory": "1G"}},
            server={"requests": spec, "limits": spec},
        )
    )


@pytest.mark.parametrize("value", ["3000m", "3Ki", "1.0", "2.5Gi", "1e30"])
def test_extended_quantity_that_is_a_whole_number_is_accepted(value: str) -> None:
    _submit(_config(server={"limits": {"extended": {"nvidia.com/gpu": value}}}))


def test_component_is_checked_before_quantity() -> None:
    with pytest.raises(UnknownComponentResourceOverrideError):
        _submit(_config({"requests": {"cpu": "0"}}, ghost={"requests": {"cpu": "0"}}))


def test_quantity_is_refused_before_the_request_is_compared() -> None:
    with pytest.raises(InvalidResourceQuantityError):
        _submit(_config(server={"requests": {"cpu": "2"}, "limits": {"cpu": "0"}}))


# ---------------------------------------------------------------- one level


@pytest.mark.parametrize("level", ["environment", "deployment"])
@pytest.mark.parametrize(
    ("request_value", "limit_value"),
    [("2", "1"), ("1001m", "1"), ("1Gi", "1G"), ("2e0", "1900m")],
)
def test_request_above_the_limit_of_one_level_is_refused(
    level: str, request_value: str, limit_value: str
) -> None:
    scheduling = {
        "requests": {"cpu": request_value},
        "limits": {"cpu": limit_value},
    }

    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        validate_level_resource_limits(_config(scheduling), level=level)

    assert excinfo.value.error_code == "RESOURCE_REQUEST_EXCEEDS_LIMIT"
    assert excinfo.value.error_metadata == {
        "resource": "cpu",
        "request": request_value,
        "limit": limit_value,
        "request_source": level,
        "limit_source": level,
    }


@pytest.mark.parametrize(
    "scheduling",
    [
        {"requests": {"cpu": "1000m"}, "limits": {"cpu": "1"}},
        {"requests": {"memory": "1G"}, "limits": {"memory": "1Gi"}},
        {"requests": {"cpu": "2"}},
        {"limits": {"cpu": "1"}},
        {"requests": {"cpu": "2"}, "limits": {"memory": "1Gi"}},
    ],
    ids=["equal", "below", "request-only", "limit-only", "other-resource"],
)
def test_request_up_to_the_limit_is_accepted(scheduling: dict[str, Any]) -> None:
    validate_level_resource_limits(_config(scheduling), level="deployment")


def test_request_above_the_limit_inside_one_override_is_refused() -> None:
    config = _config(
        server={
            "requests": {"extended": {"nvidia.com/gpu": "2"}},
            "limits": {"extended": {"nvidia.com/gpu": "1"}},
        }
    )

    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        validate_level_resource_limits(
            config,
            level="deployment",
            deployment_id=DEPLOYMENT_ID,
            deployment_name="infrahub",
        )

    assert excinfo.value.error_metadata == {
        "resource": "nvidia.com/gpu",
        "request": "2",
        "limit": "1",
        "request_source": "component",
        "limit_source": "component",
        "component_name": "server",
        "deployment_id": str(DEPLOYMENT_ID),
        "deployment_name": "infrahub",
    }
    assert "component 'server' of deployment 'infrahub'" in str(excinfo.value)


def test_captured_value_that_cannot_be_read_is_left_out_of_one_level() -> None:
    config = _config(
        {
            "requests": {"cpu": "1K", "memory": "2Gi"},
            "limits": {"cpu": "1", "memory": "1Gi"},
        }
    )

    with pytest.raises(InvalidResourceQuantityError):
        validate_level_resource_limits(config, level="environment")
    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        validate_level_resource_limits(
            config, level="environment", skip_unreadable=True
        )

    assert excinfo.value.error_metadata["resource"] == "memory"


# ---------------------------------------------------------------- effective values


def test_override_above_the_environment_limit_is_refused() -> None:
    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        _effective(
            environment=_config({"limits": {"cpu": "1"}}),
            deployment=_config(server={"requests": {"cpu": "2"}}),
            deployment_id=DEPLOYMENT_ID,
            deployment_name="infrahub",
        )

    assert excinfo.value.error_metadata == {
        "resource": "cpu",
        "request": "2",
        "limit": "1",
        "request_source": "component",
        "limit_source": "environment",
        "component_name": "server",
        "deployment_id": str(DEPLOYMENT_ID),
        "deployment_name": "infrahub",
    }


def test_environment_request_above_the_limit_of_an_override_is_refused() -> None:
    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        _effective(
            environment=_config({"requests": {"cpu": "2"}}),
            deployment=_config(server={"limits": {"cpu": "500m"}}),
        )

    assert excinfo.value.error_metadata == {
        "resource": "cpu",
        "request": "2",
        "limit": "500m",
        "request_source": "environment",
        "limit_source": "component",
        "component_name": "server",
    }


def test_application_driver_default_takes_part_in_the_comparison() -> None:
    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        _effective(deployment=_config({"requests": {"memory": "2Gi"}}))

    assert excinfo.value.error_metadata == {
        "resource": "memory",
        "request": "2Gi",
        "limit": "1Gi",
        "request_source": "deployment",
        "limit_source": "component",
        "component_name": "database",
    }


def test_override_replaces_the_limit_of_the_other_levels() -> None:
    _effective(
        environment=_config({"limits": {"memory": "1Gi"}}),
        deployment=_config(
            server={"requests": {"memory": "2Gi"}, "limits": {"memory": "4Gi"}}
        ),
    )


def test_values_without_the_override_are_compared() -> None:
    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        _effective(
            environment=_config({"limits": {"memory": "2Gi"}}),
            deployment=_config(
                {"requests": {"memory": "3Gi"}},
                server={"limits": {"memory": "4Gi"}},
            ),
            components={"server": {"container": "server"}},
        )

    assert excinfo.value.error_metadata == {
        "resource": "memory",
        "request": "3Gi",
        "limit": "2Gi",
        "request_source": "deployment",
        "limit_source": "environment",
        "component_name": "server",
    }
    assert "Job, CronJob, DaemonSet and ReplicaSet" in str(excinfo.value)


@pytest.mark.parametrize(
    ("deployment", "components"),
    [
        (
            {
                "scheduling": {"inject": {"resources": False}},
                **_config(server={"requests": {"cpu": "2"}}),
            },
            {"server": {"container": "server"}},
        ),
        (
            _config(server={"requests": {"cpu": "2"}}),
            {
                "server": {
                    "container": "server",
                    "scheduling": {"inject": {"resources": False}},
                }
            },
        ),
        (_config(cache={"requests": {"cpu": "2"}}), {"cache": {}}),
        (
            _config(ghost={"requests": {"cpu": "2"}}),
            {"server": {"container": "server"}},
        ),
    ],
    ids=[
        "injection-off-on-deployment",
        "injection-off-on-driver-default",
        "no-component-container",
        "orphaned",
    ],
)
def test_override_that_reaches_no_pod_is_left_out(
    deployment: dict[str, Any], components: dict[str, dict[str, Any]]
) -> None:
    _effective(
        environment=_config({"limits": {"cpu": "1"}}),
        deployment=deployment,
        components=components,
    )


def test_component_without_a_container_is_compared_on_the_other_levels() -> None:
    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        _effective(
            environment=_config({"limits": {"cpu": "1"}}),
            deployment=_config({"requests": {"cpu": "2"}}),
            components={"cache": {}},
        )

    assert excinfo.value.error_metadata["component_name"] == "cache"


def test_application_driver_without_components_is_compared_without_a_name() -> None:
    with pytest.raises(ResourceRequestExceedsLimitError) as excinfo:
        _effective(
            environment=_config({"limits": {"cpu": "1"}}),
            deployment=_config({"requests": {"cpu": "2"}}),
            components={},
        )

    assert excinfo.value.error_metadata == {
        "resource": "cpu",
        "request": "2",
        "limit": "1",
        "request_source": "deployment",
        "limit_source": "environment",
    }


def test_application_driver_without_components_and_injection_off() -> None:
    deployment = {
        "scheduling": {
            "inject": {"resources": False},
            "resources": {"requests": {"cpu": "2"}},
        }
    }

    _effective(
        environment=_config({"limits": {"cpu": "1"}}),
        deployment=deployment,
        components={},
    )


def test_stored_zero_does_not_refuse_a_write() -> None:
    _effective(
        environment=_config({"requests": {"cpu": "0"}}),
        deployment=_config({"limits": {"cpu": "1"}}),
    )


@pytest.mark.parametrize(
    ("environment", "deployment", "components", "path"),
    [
        (
            _config({"limits": {"cpu": "1K"}}),
            _config({"requests": {"cpu": "1"}}),
            {"server": {}},
            "environment.config.scheduling.resources.limits.cpu",
        ),
        (
            None,
            _config(server={"requests": {"cpu": "1"}, "limits": {"cpu": "1K"}}),
            {"server": {"container": "server"}},
            "deployment.config.components.server.resources.limits.cpu",
        ),
        (
            None,
            _config({"requests": {"cpu": "1"}}),
            {"server": {"scheduling": {"resources": {"limits": {"cpu": "1K"}}}}},
            "component[server].config.scheduling.resources.limits.cpu",
        ),
    ],
    ids=["environment", "override", "driver-default"],
)
def test_stored_value_that_cannot_be_read_is_refused_and_named(
    environment: dict[str, Any] | None,
    deployment: dict[str, Any],
    components: dict[str, dict[str, Any]],
    path: str,
) -> None:
    with pytest.raises(InvalidResourceQuantityError) as excinfo:
        _effective(
            environment,
            deployment,
            components,
            deployment_id=DEPLOYMENT_ID,
            deployment_name="billing",
        )

    assert excinfo.value.error_metadata == {
        "path": path,
        "value": "1K",
        "deployment_id": str(DEPLOYMENT_ID),
        "deployment_name": "billing",
    }
    assert f"at {path} for deployment 'billing'" in str(excinfo.value)
    # A clone copies the values of its source, and does not refuse them.
    _effective(environment, deployment, components, skip_unreadable=True)


def test_value_that_a_later_level_replaces_is_not_read() -> None:
    _effective(
        environment=_config({"limits": {"cpu": "1K"}}),
        deployment=_config({"requests": {"cpu": "1"}, "limits": {"cpu": "2"}}),
        components={"server": {}},
    )
