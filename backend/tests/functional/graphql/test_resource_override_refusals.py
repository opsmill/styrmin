"""Refused writes of resource values (035, FR-005 to FR-007 and FR-015).

Each write of a deployment or of an environment returns its error code and details, saves nothing
and starts no reconciliation. A refused clone creates no record and no backup.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import (
    Backup,
    Deployment,
    Environment,
    EnvironmentBackup,
    EnvironmentClone,
)

from .seeds import seed_application_driver_version, seed_cluster, seed_environment
from .test_environment_backup import seed_running_deployment
from .test_replica_overrides_propagation import (
    _add_component_configs,
    _arm_prefect,
    _assert_deploy_rejected_without_task,
    _assert_error,
    _assert_rejected_without_task,
    _post,
    _post_deploy,
    _post_update,
    _post_update_version,
    _row_snapshot,
    _seed_deploy_driver,
    _seed_deployment,
    _seed_target_driver_version,
)
from .test_resource_overrides_propagation import (
    CPU_LIMIT,
    DECLARATIONS,
    ENVIRONMENT_CPU_REQUEST,
)

# A component block that each deployment write refuses, with the code and details it returns.
REFUSED_BLOCKS: dict[str, tuple[dict[str, Any], str, dict[str, Any]]] = {
    "unknown-component": (
        {"name": "ghost", "resources": CPU_LIMIT},
        "UNKNOWN_COMPONENT_RESOURCE_OVERRIDE",
        {"component_name": "ghost", "known_components": ["cache", "server", "worker"]},
    ),
    "no-component-container": (
        {"name": "cache", "resources": CPU_LIMIT},
        "COMPONENT_CONTAINER_NOT_DECLARED",
        {
            "component_name": "cache",
            "components_with_container": ["server", "worker"],
            "override": "resources",
        },
    ),
    "quantity": (
        {"name": "server", "resources": {"limits": {"memory": "2Gib"}}},
        "INVALID_RESOURCE_QUANTITY",
        {
            "path": "deployment.config.components.server.resources.limits.memory",
            "value": "2Gib",
        },
    ),
    "request-above-limit": (
        {"name": "server", "resources": {"requests": {"cpu": "2"}, **CPU_LIMIT}},
        "RESOURCE_REQUEST_EXCEEDS_LIMIT",
        {
            "resource": "cpu",
            "request": "2",
            "limit": "1",
            "request_source": "component",
            "limit_source": "component",
            "component_name": "server",
        },
    ),
}


async def _set_environment_config(
    session: AsyncSession, environment_id: UUID, config: dict[str, Any]
) -> None:
    environment = await session.get(Environment, environment_id)
    assert environment is not None
    environment.config = config
    session.add(environment)
    await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("block", "code", "details"), REFUSED_BLOCKS.values(), ids=REFUSED_BLOCKS.keys()
)
async def test_deploy_refuses_the_override(
    client: AsyncClient,
    session: AsyncSession,
    prefect_manager_mock,
    block: dict[str, Any],
    code: str,
    details: dict[str, Any],
) -> None:
    _arm_prefect(prefect_manager_mock)
    driver_name, environment_id = await _seed_deploy_driver(session, DECLARATIONS)

    name, payload = await _post_deploy(client, driver_name, environment_id, [block])

    _assert_error(payload, code, **details)
    await _assert_deploy_rejected_without_task(session, prefect_manager_mock, name)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("block", "code", "details"), REFUSED_BLOCKS.values(), ids=REFUSED_BLOCKS.keys()
)
async def test_update_deployment_refuses_the_override(
    client: AsyncClient,
    session: AsyncSession,
    prefect_manager_mock,
    block: dict[str, Any],
    code: str,
    details: dict[str, Any],
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(session, DECLARATIONS)
    snapshot = await _row_snapshot(session, deployment_id)

    payload = await _post_update(client, deployment_id, [block])

    _assert_error(payload, code, **details)
    await _assert_rejected_without_task(
        session, prefect_manager_mock, deployment_id, snapshot
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("block", "code", "details"), REFUSED_BLOCKS.values(), ids=REFUSED_BLOCKS.keys()
)
async def test_update_deployment_version_refuses_the_override(
    client: AsyncClient,
    session: AsyncSession,
    prefect_manager_mock,
    block: dict[str, Any],
    code: str,
    details: dict[str, Any],
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(session, DECLARATIONS)
    target_id = await _seed_target_driver_version(session, deployment_id, DECLARATIONS)
    snapshot = await _row_snapshot(session, deployment_id)

    payload = await _post_update_version(client, deployment_id, target_id, [block])

    _assert_error(payload, code, **details)
    await _assert_rejected_without_task(
        session, prefect_manager_mock, deployment_id, snapshot
    )


@pytest.mark.asyncio
async def test_update_deployment_names_the_environment_request_above_the_limit(
    client: AsyncClient, session: AsyncSession, prefect_manager_mock
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(session, DECLARATIONS)
    deployment = await session.get(Deployment, deployment_id)
    assert deployment is not None
    name, environment_id = deployment.name, deployment.environment_id
    await _set_environment_config(session, environment_id, ENVIRONMENT_CPU_REQUEST)
    snapshot = await _row_snapshot(session, deployment_id)

    payload = await _post_update(
        client, deployment_id, [{"name": "server", "resources": CPU_LIMIT}]
    )

    _assert_error(
        payload,
        "RESOURCE_REQUEST_EXCEEDS_LIMIT",
        request_source="environment",
        limit_source="component",
        component_name="server",
        deployment_id=str(deployment_id),
        deployment_name=name,
    )
    await _assert_rejected_without_task(
        session, prefect_manager_mock, deployment_id, snapshot
    )


@pytest.mark.asyncio
async def test_update_deployment_without_a_config_checks_the_stored_values(
    client: AsyncClient, session: AsyncSession, prefect_manager_mock
) -> None:
    """A rename sends no configuration. The values in effect are still compared (FR-007)."""
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(
        session,
        DECLARATIONS,
        config={"components": {"server": {"resources": CPU_LIMIT}}},
    )
    deployment = await session.get(Deployment, deployment_id)
    assert deployment is not None
    name, environment_id = deployment.name, deployment.environment_id
    await _set_environment_config(session, environment_id, ENVIRONMENT_CPU_REQUEST)
    snapshot = await _row_snapshot(session, deployment_id)

    payload = await _post(
        client,
        "update_deployment_config",
        {"deploymentId": str(deployment_id), "input": {"name": "renamed"}},
    )

    _assert_error(payload, "RESOURCE_REQUEST_EXCEEDS_LIMIT", deployment_name=name)
    await _assert_rejected_without_task(
        session, prefect_manager_mock, deployment_id, snapshot
    )


@pytest.mark.asyncio
async def test_version_change_compares_the_components_of_the_target_version(
    client: AsyncClient, session: AsyncSession, prefect_manager_mock
) -> None:
    """The target version gives ``server`` a default CPU limit below the stored request."""
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(
        session,
        DECLARATIONS,
        config={"scheduling": {"resources": {"requests": {"cpu": "2"}}}},
    )
    target_id = await _seed_target_driver_version(
        session,
        deployment_id,
        {**DECLARATIONS, "server": {"scheduling": {"resources": CPU_LIMIT}}},
    )
    snapshot = await _row_snapshot(session, deployment_id)

    payload = await _post_update_version(client, deployment_id, target_id, None)

    _assert_error(
        payload,
        "RESOURCE_REQUEST_EXCEEDS_LIMIT",
        request_source="deployment",
        limit_source="component",
        component_name="server",
        deployment_id=str(deployment_id),
    )
    await _assert_rejected_without_task(
        session, prefect_manager_mock, deployment_id, snapshot
    )


REFUSED_ENVIRONMENT_VALUES: dict[str, tuple[dict[str, Any], str, dict[str, Any]]] = {
    "quantity": (
        {"requests": {"cpu": "0"}},
        "INVALID_RESOURCE_QUANTITY",
        {"path": "environment.config.scheduling.resources.requests.cpu", "value": "0"},
    ),
    "request-above-limit": (
        {"requests": {"cpu": "2"}, **CPU_LIMIT},
        "RESOURCE_REQUEST_EXCEEDS_LIMIT",
        {
            "resource": "cpu",
            "request_source": "environment",
            "limit_source": "environment",
        },
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resources", "code", "details"),
    REFUSED_ENVIRONMENT_VALUES.values(),
    ids=REFUSED_ENVIRONMENT_VALUES.keys(),
)
async def test_create_environment_refuses_the_values(
    client: AsyncClient,
    session: AsyncSession,
    resources: dict[str, Any],
    code: str,
    details: dict[str, Any],
) -> None:
    cluster = await seed_cluster(session)

    payload = await _post(
        client,
        "create_environment",
        {
            "name": "refused",
            "clusterId": str(cluster.id),
            "config": {"scheduling": {"resources": resources}},
        },
    )

    _assert_error(payload, code, **details)
    assert (await session.exec(select(Environment))).all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resources", "code", "details"),
    REFUSED_ENVIRONMENT_VALUES.values(),
    ids=REFUSED_ENVIRONMENT_VALUES.keys(),
)
async def test_update_environment_refuses_the_values(
    client: AsyncClient,
    session: AsyncSession,
    prefect_manager_mock,
    resources: dict[str, Any],
    code: str,
    details: dict[str, Any],
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(session, DECLARATIONS)
    deployment = await session.get(Deployment, deployment_id)
    assert deployment is not None
    environment_id = deployment.environment_id
    snapshot = await _row_snapshot(session, deployment_id)

    payload = await _post(
        client,
        "update_environment",
        {
            "environmentId": str(environment_id),
            "input": {"scheduling": {"resources": resources}},
        },
    )

    _assert_error(payload, code, **details)
    await _assert_rejected_without_task(
        session, prefect_manager_mock, deployment_id, snapshot
    )
    environment = await session.get(Environment, environment_id)
    assert environment is not None
    assert environment.config is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "code", "details"),
    [
        (CPU_LIMIT, "RESOURCE_REQUEST_EXCEEDS_LIMIT", {"component_name": "server"}),
        (
            {"limits": {"cpu": "1K"}},
            "INVALID_RESOURCE_QUANTITY",
            {
                "path": "deployment.config.components.server.resources.limits.cpu",
                "value": "1K",
            },
        ),
    ],
    ids=["request-above-limit", "stored-value-that-cannot-be-read"],
)
async def test_update_environment_names_the_deployment_in_conflict(
    client: AsyncClient,
    session: AsyncSession,
    prefect_manager_mock,
    stored: dict[str, Any],
    code: str,
    details: dict[str, Any],
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(
        session,
        DECLARATIONS,
        config={"components": {"server": {"resources": stored}}},
    )
    deployment = await session.get(Deployment, deployment_id)
    assert deployment is not None
    name, environment_id = deployment.name, deployment.environment_id
    snapshot = await _row_snapshot(session, deployment_id)

    payload = await _post(
        client,
        "update_environment",
        {"environmentId": str(environment_id), "input": ENVIRONMENT_CPU_REQUEST},
    )

    _assert_error(
        payload,
        code,
        deployment_id=str(deployment_id),
        deployment_name=name,
        **details,
    )
    await _assert_rejected_without_task(
        session, prefect_manager_mock, deployment_id, snapshot
    )
    environment = await session.get(Environment, environment_id)
    assert environment is not None
    assert environment.config is None


async def _seed_clone_source(session: AsyncSession) -> UUID:
    """An environment whose one deployment caps the CPU of ``server``; return its id."""
    environment = await seed_environment(session, name=f"source-{uuid4().hex[:8]}")
    environment_id = environment.id
    adv = await seed_application_driver_version(session)
    _add_component_configs(session, adv.id, DECLARATIONS)
    await session.commit()
    await session.refresh(adv, ["component_configs"])
    await seed_running_deployment(
        session,
        environment=environment,
        adv=adv,
        name="capped",
        config={"components": {"server": {"resources": CPU_LIMIT}}},
    )
    return environment_id


REFUSED_CLONE_OVERRIDES: dict[str, tuple[dict[str, Any], str, dict[str, Any]]] = {
    "quantity": (
        {"requests": {"cpu": "1K"}},
        "INVALID_RESOURCE_QUANTITY",
        {"path": "environment.config.scheduling.resources.requests.cpu", "value": "1K"},
    ),
    "environment-request-above-limit": (
        {"requests": {"memory": "2Gi"}, "limits": {"memory": "1Gi"}},
        "RESOURCE_REQUEST_EXCEEDS_LIMIT",
        {
            "resource": "memory",
            "request_source": "environment",
            "limit_source": "environment",
        },
    ),
    "above-the-limit-of-a-deployment": (
        {"requests": {"cpu": "2"}},
        "RESOURCE_REQUEST_EXCEEDS_LIMIT",
        {
            "request_source": "environment",
            "limit_source": "component",
            "component_name": "server",
            "deployment_name": "capped",
        },
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resources", "code", "details"),
    REFUSED_CLONE_OVERRIDES.values(),
    ids=REFUSED_CLONE_OVERRIDES.keys(),
)
async def test_clone_environment_refused_before_any_record_or_backup(
    client: AsyncClient,
    session: AsyncSession,
    prefect_manager_mock,
    resources: dict[str, Any],
    code: str,
    details: dict[str, Any],
) -> None:
    _arm_prefect(prefect_manager_mock)
    source_id = await _seed_clone_source(session)

    payload = await _post(
        client,
        "clone_environment",
        {
            "environmentId": str(source_id),
            "name": "copy",
            "configOverride": {"scheduling": {"resources": resources}},
        },
    )

    _assert_error(payload, code, **details)
    prefect_manager_mock.run_action.assert_not_awaited()
    session.expire_all()
    for model in (EnvironmentClone, EnvironmentBackup, Backup):
        assert (await session.exec(select(model))).all() == [], model.__name__
    assert [env.id for env in (await session.exec(select(Environment))).all()] == [
        source_id
    ]
