"""A stored resource override through version changes and resource injection (035, FR-008).

A driver version that removes the component or its component container keeps the override: the
override is reported as orphaned or not applicable, changes no pod, can be removed and makes no
other change be refused. A version that brings the component back applies it again, and that
version change is checked, as is the write that turns resource injection on again.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
import yaml
from httpx import AsyncClient
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.agent.service.kubernetes.resources.builders.application import (
    ApplicationHelmReleaseBuilder,
)
from styrmin_backend.services.context import generate_context_from_deployment_id
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork

from .test_replica_overrides_propagation import (
    _arm_prefect,
    _assert_error,
    _post,
    _post_update,
    _post_update_version,
    _row_snapshot,
    _seed_deployment,
    _seed_target_driver_version,
    _stored_components,
    _stored_row,
    _task_count,
)
from .test_resource_overrides_propagation import (
    CPU_LIMIT,
    DECLARATIONS,
    ENVIRONMENT_CPU_REQUEST,
    _read_resources,
    _resource_row,
)

# Version 1.0.0 of the driver also declares ``legacy``, with a component container.
LEGACY_DECLARATIONS: dict[str, dict[str, Any]] = {**DECLARATIONS, "legacy": {}}
# A CPU limit below the request of ``ENVIRONMENT_CPU_REQUEST``, so a write that compared it
# with that request would be refused.
LEGACY_CONFIG: dict[str, Any] = {"components": {"legacy": {"resources": CPU_LIMIT}}}
LEGACY_INPUT: dict[str, Any] = {"name": "legacy", "resources": CPU_LIMIT}
# Another change of the same deployment, on a component that the version change keeps.
SERVER_INPUT: dict[str, Any] = {
    "name": "server",
    "envVars": [{"name": "LOG_LEVEL", "value": "debug"}],
}
READ_CPU_LIMIT: dict[str, Any] = {
    "requests": None,
    "limits": {"cpu": "1", "memory": None, "ephemeralStorage": None, "extended": {}},
}
LOWER_ENVIRONMENT_CPU_REQUEST: dict[str, Any] = {
    "scheduling": {"resources": {"requests": {"cpu": "500m"}}}
}
# What the component container gets when the override applies next to the lower request.
APPLIED_RESOURCES: list[dict[str, Any]] = [
    {"requests": {"cpu": "500m"}, "limits": {"cpu": "1"}}
]

# Version 2.0.0 of the driver, and whether it makes the override of ``legacy`` orphaned.
VERSIONS_WITHOUT_A_TARGET: dict[str, tuple[dict[str, dict[str, Any]], bool]] = {
    "component-removed": (DECLARATIONS, True),
    "component-container-removed": (
        {**DECLARATIONS, "legacy": {"container": None}},
        False,
    ),
}


async def _update_environment(
    client: AsyncClient,
    session: AsyncSession,
    deployment_id: UUID,
    config: dict[str, Any],
) -> dict[str, Any]:
    environment_id = (await _stored_row(session, deployment_id)).environment_id
    return await _post(
        client,
        "update_environment",
        {"environmentId": str(environment_id), "input": config},
    )


async def _patches(session: AsyncSession, deployment_id: UUID) -> list[dict[str, Any]]:
    """The post-render patches that set resources and component container settings."""
    session.expire_all()
    context = await generate_context_from_deployment_id(
        deployment_id, SqlModelUnitOfWork(session=session)
    )
    builder = ApplicationHelmReleaseBuilder(context)
    return [
        patch.render_value()
        for patch in (
            *builder.build_scheduling_post_rendering_patches(),
            *builder.build_component_container_post_rendering_patches(),
        )
    ]


def _component_container_resources(
    patches: list[dict[str, Any]], component: str
) -> list[dict[str, Any]]:
    """The resources that the patches set on the component container of a ``Deployment``."""
    selector = f"app.kubernetes.io/name={component}-app"
    resources: list[dict[str, Any]] = []
    for patch in patches:
        target = patch["target"]
        if target["kind"] != "Deployment" or target.get("labelSelector") != selector:
            continue
        document = yaml.safe_load(patch["patch"])
        if not isinstance(document, dict):
            continue
        resources.extend(
            container["resources"]
            for container in document["spec"]["template"]["spec"]["containers"]
            if container["name"] == component and "resources" in container
        )
    return resources


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "components",
    [None, [LEGACY_INPUT]],
    ids=["without-input", "with-the-override-again"],
)
@pytest.mark.parametrize(
    ("declarations", "is_orphaned"),
    VERSIONS_WITHOUT_A_TARGET.values(),
    ids=VERSIONS_WITHOUT_A_TARGET.keys(),
)
async def test_version_change_keeps_the_override_that_reaches_no_pod(
    client: AsyncClient,
    session: AsyncSession,
    prefect_manager_mock,
    declarations: dict[str, dict[str, Any]],
    is_orphaned: bool,
    components: list[dict[str, Any]] | None,
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(
        session, LEGACY_DECLARATIONS, config=LEGACY_CONFIG
    )
    target_id = await _seed_target_driver_version(session, deployment_id, declarations)

    payload = await _post_update_version(client, deployment_id, target_id, components)

    assert "errors" not in payload, payload
    assert (
        await _stored_components(session, deployment_id) == LEGACY_CONFIG["components"]
    )
    assert await _read_resources(client, deployment_id) == [
        _resource_row(
            "legacy",
            READ_CPU_LIMIT,
            is_orphaned=is_orphaned,
            is_applicable=False,
        )
    ]

    # No other change is refused, among them the ones that send the override again.
    for change in (
        await _update_environment(
            client, session, deployment_id, ENVIRONMENT_CPU_REQUEST
        ),
        await _post(
            client,
            "update_deployment_config",
            {"deploymentId": str(deployment_id), "input": {"name": "renamed"}},
        ),
        await _post_update(client, deployment_id, [LEGACY_INPUT, SERVER_INPUT]),
    ):
        assert "errors" not in change, change

    # The pods are the same with the override and once it is removed.
    patches = await _patches(session, deployment_id)
    assert patches
    removed = await _post_update(client, deployment_id, [SERVER_INPUT])
    assert "errors" not in removed, removed
    assert await _read_resources(client, deployment_id) == []
    assert await _patches(session, deployment_id) == patches


@pytest.mark.asyncio
async def test_version_change_that_brings_the_component_back_applies_the_override(
    client: AsyncClient, session: AsyncSession, prefect_manager_mock
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(
        session, LEGACY_DECLARATIONS, config=LEGACY_CONFIG
    )
    original_id = (
        await _stored_row(session, deployment_id)
    ).application_driver_version_id
    target_id = await _seed_target_driver_version(session, deployment_id, DECLARATIONS)
    payload = await _post_update_version(client, deployment_id, target_id, None)
    assert "errors" not in payload, payload
    payload = await _update_environment(
        client, session, deployment_id, ENVIRONMENT_CPU_REQUEST
    )
    assert "errors" not in payload, payload
    snapshot = await _row_snapshot(session, deployment_id)
    tasks = await _task_count(session, deployment_id)

    refused = await _post_update_version(client, deployment_id, original_id, None)

    _assert_error(
        refused,
        "RESOURCE_REQUEST_EXCEEDS_LIMIT",
        request_source="environment",
        limit_source="component",
        component_name="legacy",
    )
    assert await _row_snapshot(session, deployment_id) == snapshot
    assert await _task_count(session, deployment_id) == tasks

    payload = await _update_environment(
        client, session, deployment_id, LOWER_ENVIRONMENT_CPU_REQUEST
    )
    assert "errors" not in payload, payload
    payload = await _post_update_version(client, deployment_id, original_id, None)
    assert "errors" not in payload, payload
    assert await _read_resources(client, deployment_id) == [
        _resource_row("legacy", READ_CPU_LIMIT)
    ]
    patches = await _patches(session, deployment_id)
    assert _component_container_resources(patches, "legacy") == APPLIED_RESOURCES


@pytest.mark.asyncio
async def test_override_applies_again_only_when_injection_on_passes_the_checks(
    client: AsyncClient, session: AsyncSession, prefect_manager_mock
) -> None:
    _arm_prefect(prefect_manager_mock)
    deployment_id, _ = await _seed_deployment(
        session,
        DECLARATIONS,
        config={"components": {"server": {"resources": CPU_LIMIT}}},
    )

    def inject(resources: bool) -> dict[str, Any]:
        return {
            "deploymentId": str(deployment_id),
            "input": {
                "scheduling": {"inject": {"resources": resources}},
                "components": [{"name": "server", "resources": CPU_LIMIT}],
            },
        }

    payload = await _post(client, "update_deployment_config", inject(False))
    assert "errors" not in payload, payload
    payload = await _update_environment(
        client, session, deployment_id, ENVIRONMENT_CPU_REQUEST
    )
    assert "errors" not in payload, payload
    assert await _read_resources(client, deployment_id) == [
        _resource_row("server", READ_CPU_LIMIT, is_applicable=False)
    ]
    assert (
        _component_container_resources(await _patches(session, deployment_id), "server")
        == []
    )

    refused = await _post(client, "update_deployment_config", inject(True))

    _assert_error(
        refused,
        "RESOURCE_REQUEST_EXCEEDS_LIMIT",
        request_source="environment",
        limit_source="component",
        component_name="server",
    )

    payload = await _update_environment(
        client, session, deployment_id, LOWER_ENVIRONMENT_CPU_REQUEST
    )
    assert "errors" not in payload, payload
    payload = await _post(client, "update_deployment_config", inject(True))
    assert "errors" not in payload, payload
    patches = await _patches(session, deployment_id)
    assert _component_container_resources(patches, "server") == APPLIED_RESOURCES
