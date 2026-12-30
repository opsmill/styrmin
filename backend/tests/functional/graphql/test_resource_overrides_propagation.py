"""GraphQL ↔ DB propagation tests for per-component resource overrides (035).

Constitution §V: ``ComponentConfigInput.resources`` written through ``deploy``,
``updateDeployment`` and ``updateDeploymentVersion(input:)`` reaches
``Deployment.config["components"][name]["resources"]`` through the real service and repository
layers, ``Deployment.componentResources`` projects the stored overrides, and
``Deployment.resolvedScheduling`` holds the effective values.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import Deployment, Environment

from .conftest import gql
from .test_replica_overrides_propagation import (
    _arm_prefect,
    _post_deploy,
    _post_update,
    _post_update_version,
    _seed_deploy_driver,
    _seed_deployment,
    _seed_target_driver_version,
    _stored_components,
    _stored_row,
    _task_count,
)

# ``server`` takes an override, ``cache`` declares no component container, and the driver
# default of ``worker`` turns resource injection off.
DECLARATIONS: dict[str, dict[str, Any]] = {
    "server": {},
    "cache": {"container": None},
    "worker": {"scheduling": {"inject": {"resources": False}}},
}

# One override as a client sends it, as the server stores it and as it reads it back.
OVERRIDE_INPUT: dict[str, Any] = {
    "requests": {"cpu": "2", "memory": "1Gi"},
    "limits": {"ephemeralStorage": "10Gi", "extended": {"nvidia.com/gpu": "1"}},
}
STORED_OVERRIDE: dict[str, Any] = {
    "requests": {"cpu": "2", "memory": "1Gi"},
    "limits": {"ephemeral_storage": "10Gi", "extended": {"nvidia.com/gpu": "1"}},
}
READ_OVERRIDE: dict[str, Any] = {
    "requests": {
        "cpu": "2",
        "memory": "1Gi",
        "ephemeralStorage": None,
        "extended": {},
    },
    "limits": {
        "cpu": None,
        "memory": None,
        "ephemeralStorage": "10Gi",
        "extended": {"nvidia.com/gpu": "1"},
    },
}
CPU_LIMIT: dict[str, Any] = {"limits": {"cpu": "1"}}
# A CPU request above ``CPU_LIMIT``.
ENVIRONMENT_CPU_REQUEST: dict[str, Any] = {
    "scheduling": {"resources": {"requests": {"cpu": "2"}}}
}


async def _read_resources(
    client: AsyncClient, deployment_id: UUID
) -> list[dict[str, Any]]:
    data = await gql(
        client,
        "get_deployment_component_resources",
        {"deploymentId": str(deployment_id)},
    )
    return data["deployment"]["componentResources"]


def _resource_row(
    component: str,
    resources: dict[str, Any],
    *,
    is_orphaned: bool = False,
    is_applicable: bool = True,
) -> dict[str, Any]:
    return {
        "component": component,
        "resources": resources,
        "isOrphaned": is_orphaned,
        "isApplicable": is_applicable,
    }


@pytest.mark.asyncio
async def test_update_deployment_stores_the_override(
    client: AsyncClient, session: AsyncSession, prefect_manager_mock
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(session, DECLARATIONS)

    payload = await _post_update(
        client, deployment_id, [{"name": "server", "resources": OVERRIDE_INPUT}]
    )

    assert "errors" not in payload, payload
    assert await _stored_components(session, deployment_id) == {
        "server": {"resources": STORED_OVERRIDE}
    }
    assert await _task_count(session, deployment_id) == 1
    assert await _read_resources(client, deployment_id) == [
        _resource_row("server", READ_OVERRIDE)
    ]


@pytest.mark.asyncio
async def test_deploy_stores_the_override(
    client: AsyncClient, session: AsyncSession, prefect_manager_mock
) -> None:
    _arm_prefect(prefect_manager_mock)
    driver_name, environment_id = await _seed_deploy_driver(session, DECLARATIONS)

    name, payload = await _post_deploy(
        client,
        driver_name,
        environment_id,
        [{"name": "server", "resources": OVERRIDE_INPUT}],
    )

    assert "errors" not in payload, payload
    session.expire_all()
    created = (
        await session.exec(select(Deployment).where(Deployment.name == name))
    ).one()
    assert created.config["components"] == {"server": {"resources": STORED_OVERRIDE}}
    assert await _read_resources(client, created.id) == [
        _resource_row("server", READ_OVERRIDE)
    ]


@pytest.mark.asyncio
async def test_update_deployment_version_stores_the_override(
    client: AsyncClient, session: AsyncSession, prefect_manager_mock
) -> None:
    """The override targets ``api``, which only the target driver version declares."""
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(session, DECLARATIONS)
    target_id = await _seed_target_driver_version(
        session, deployment_id, {**DECLARATIONS, "api": {}}
    )

    payload = await _post_update_version(
        client,
        deployment_id,
        target_id,
        [{"name": "api", "resources": OVERRIDE_INPUT}],
    )

    assert "errors" not in payload, payload
    stored = await _stored_row(session, deployment_id)
    assert stored.application_driver_version_id == target_id
    assert stored.config == {"components": {"api": {"resources": STORED_OVERRIDE}}}
    assert await _read_resources(client, deployment_id) == [
        _resource_row("api", READ_OVERRIDE)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cleared_block",
    [
        {"name": "server"},
        {"name": "server", "resources": None},
        {"name": "server", "resources": {}},
        {"name": "server", "resources": {"requests": {}, "limits": {}}},
    ],
    ids=["omitted", "null", "empty", "empty-requests-and-limits"],
)
async def test_update_deployment_without_a_quantity_stores_nothing(
    client: AsyncClient,
    session: AsyncSession,
    prefect_manager_mock,
    cleared_block: dict[str, Any],
) -> None:
    """A component block without a quantity replaces the stored override with nothing."""
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(
        session,
        DECLARATIONS,
        config={"components": {"server": {"resources": STORED_OVERRIDE}}},
    )

    payload = await _post_update(client, deployment_id, [cleared_block])

    assert "errors" not in payload, payload
    assert await _stored_components(session, deployment_id) == {"server": {}}
    assert await _read_resources(client, deployment_id) == []


@pytest.mark.asyncio
async def test_component_resources_lists_each_stored_override(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Rows are sorted by component. ``legacy`` is orphaned, ``cache`` declares no component
    container and ``worker`` has resource injection off. A block without ``resources`` has no
    row."""
    deployment_id, _ = await _seed_deployment(
        session,
        DECLARATIONS,
        config={
            "components": {
                "worker": {"resources": CPU_LIMIT},
                "server": {"resources": CPU_LIMIT},
                "legacy": {"resources": CPU_LIMIT},
                "cache": {"resources": CPU_LIMIT},
                "database": {"env_vars": {"A": "1"}},
            }
        },
    )
    read = {
        "requests": None,
        "limits": {
            "cpu": "1",
            "memory": None,
            "ephemeralStorage": None,
            "extended": {},
        },
    }

    assert await _read_resources(client, deployment_id) == [
        _resource_row("cache", read, is_applicable=False),
        _resource_row("legacy", read, is_orphaned=True, is_applicable=False),
        _resource_row("server", read),
        _resource_row("worker", read, is_applicable=False),
    ]


@pytest.mark.asyncio
async def test_component_resources_is_not_applicable_with_injection_off_on_the_deployment(
    client: AsyncClient, session: AsyncSession
) -> None:
    deployment_id, _ = await _seed_deployment(
        session,
        DECLARATIONS,
        config={
            "scheduling": {"inject": {"resources": False}},
            "components": {"server": {"resources": CPU_LIMIT}},
        },
    )

    [row] = await _read_resources(client, deployment_id)

    assert (row["component"], row["isApplicable"]) == ("server", False)


@pytest.mark.asyncio
async def test_resolved_scheduling_holds_the_override(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The override wins over the environment and the driver default, with the source
    ``component``. ``cache`` has no component container, so its override is not merged.
    ``worker`` has resource injection off, so its values are listed but reach no pod."""
    override = {"requests": {"cpu": "16"}, "limits": {"memory": "32Gi"}}
    deployment_id, _ = await _seed_deployment(
        session,
        {
            **DECLARATIONS,
            "server": {"scheduling": {"resources": {"limits": {"cpu": "4"}}}},
        },
        config={
            "components": {
                name: {"resources": override} for name in ("server", "cache", "worker")
            }
        },
    )
    deployment = await _stored_row(session, deployment_id)
    environment = await session.get(Environment, deployment.environment_id)
    assert environment is not None
    environment.config = {
        "scheduling": {"resources": {"requests": {"cpu": "100m", "memory": "256Mi"}}}
    }
    session.add(environment)
    await session.commit()

    data = await gql(
        client,
        "get_deployment_resolved_scheduling",
        {"deploymentId": str(deployment_id)},
    )
    resolved = {
        row["componentName"]: row for row in data["deployment"]["resolvedScheduling"]
    }

    assert resolved["server"]["config"]["resources"] == {
        "requests": {"cpu": "16", "memory": "256Mi", "extended": {}},
        "limits": {"cpu": "4", "memory": "32Gi", "extended": {}},
    }
    assert resolved["server"]["provenance"] == {
        "resources.requests.cpu": "component",
        "resources.requests.memory": "environment",
        "resources.limits.cpu": "component",
        "resources.limits.memory": "component",
    }
    assert resolved["cache"]["config"]["resources"] == {
        "requests": {"cpu": "100m", "memory": "256Mi", "extended": {}}
    }
    assert resolved["worker"]["config"]["resources"] == {
        "requests": {"cpu": "16", "memory": "256Mi", "extended": {}},
        "limits": {"memory": "32Gi", "extended": {}},
    }
