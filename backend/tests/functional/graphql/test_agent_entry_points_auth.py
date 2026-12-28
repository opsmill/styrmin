"""The agent entry points require a service account (issue #396, FR-005, FR-006, SC-005).

``reportPodStatuses`` and ``reportDeploymentStatuses`` accept only
``styrmin-agent``; ``callback`` accepts only ``styrmin-actions``;
``environments`` requires a signed-in user; the REST context route accepts
``styrmin-agent`` or a READ_WRITE user. The agent token is refused on every
field that changes deployments or users, and an agent request without the
protocol header gets HTTP 426 (research R11, R12).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.api.auth.agent_protocol import AGENT_PROTOCOL_HEADER
from styrmin_backend.db.models import PodStatus, Role, User
from styrmin_backend.services.auth.session import create_session
from tests.functional.test_context_rest import make_global_context

from ._queries import load_query
from .conftest import gql
from .seeds import seed_deployment, seed_user

_CONTEXT_GENERATOR = (
    "styrmin_backend.api.rest.deployments.generate_context_from_deployment_id"
)


#: Builds the operation name and variables of one request.
RequestBuilder = Callable[[Any], tuple[str, dict[str, Any]]]


def _report_pod_statuses(deployment_id: Any) -> tuple[str, dict[str, Any]]:
    return "report_pod_statuses", {
        "reports": [
            {
                "deploymentId": str(deployment_id),
                "pods": [
                    {
                        "podName": "app-0",
                        "namespace": "ns",
                        "phase": "RUNNING",
                        "ready": True,
                        "restartCount": 0,
                    }
                ],
            }
        ]
    }


def _report_deployment_statuses(deployment_id: Any) -> tuple[str, dict[str, Any]]:
    return "report_deployment_statuses", {
        "reports": [
            {
                "deploymentId": str(deployment_id),
                "phase": "Ready",
                "displayState": "Running",
            }
        ]
    }


def _callback(task_id: Any) -> tuple[str, dict[str, Any]]:
    return "callback", {
        "taskId": str(task_id),
        "stateName": "RUNNING",
        "stateMessage": None,
        "stateType": "RUNNING",
    }


def _list_environments(_: Any) -> tuple[str, dict[str, Any]]:
    return "list_environments", {}


async def _post(
    client: AsyncClient,
    operation: str,
    variables: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = await client.post(
        "/graphql",
        json={"query": load_query(operation), "variables": variables},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _error_code(payload: dict[str, Any]) -> str:
    assert not any((payload.get("data") or {}).values()), payload
    (error,) = payload["errors"]
    return error["extensions"]["code"]


async def _bearer(session: AsyncSession, role: Role) -> dict[str, str]:
    user = await seed_user(session, role=role)
    _row, token = await create_session(session, user.id)
    return {"Authorization": f"Bearer {token}"}


# Anonymous callers (FR-005, SC-005)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_builder",
    [
        _report_pod_statuses,
        _report_deployment_statuses,
        _callback,
        _list_environments,
    ],
)
async def test_anonymous_agent_entry_point_is_rejected(
    unauth_client: AsyncClient, request_builder: RequestBuilder
) -> None:
    operation, variables = request_builder(uuid4())

    payload = await _post(unauth_client, operation, variables)

    assert _error_code(payload) == "UNAUTHENTICATED"


@pytest.mark.asyncio
async def test_anonymous_report_writes_nothing(
    unauth_client: AsyncClient, session: AsyncSession
) -> None:
    deployment = await seed_deployment(session)

    await _post(unauth_client, *_report_pod_statuses(deployment.id))

    assert (await session.exec(select(PodStatus))).all() == []


@pytest.mark.asyncio
async def test_anonymous_context_request_is_rejected(
    unauth_client: AsyncClient,
) -> None:
    with patch(_CONTEXT_GENERATOR, new_callable=AsyncMock) as generate:
        response = await unauth_client.get(f"/deployments/{uuid4()}/context")

    assert response.status_code == 401
    generate.assert_not_awaited()


# Users who are not the service account


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [Role.READ_WRITE, Role.ADMIN])
@pytest.mark.parametrize(
    "request_builder", [_report_pod_statuses, _report_deployment_statuses]
)
async def test_a_person_cannot_send_status_reports(
    unauth_client: AsyncClient,
    session: AsyncSession,
    role: Role,
    request_builder: RequestBuilder,
) -> None:
    deployment = await seed_deployment(session)
    headers = await _bearer(session, role)

    payload = await _post(unauth_client, *request_builder(deployment.id), headers)

    assert _error_code(payload) == "FORBIDDEN"


@pytest.mark.asyncio
async def test_a_person_cannot_call_callback(
    client: AsyncClient, agent_client: AsyncClient
) -> None:
    """An admin and the agent are both refused: only ``styrmin-actions`` may call it."""
    for caller in (client, agent_client):
        payload = await _post(caller, *_callback(uuid4()))
        assert _error_code(payload) == "FORBIDDEN"


@pytest.mark.asyncio
async def test_a_read_only_user_lists_environments(
    unauth_client: AsyncClient, session: AsyncSession
) -> None:
    headers = await _bearer(session, Role.READ_ONLY)

    payload = await _post(unauth_client, *_list_environments(None), headers)

    assert payload == {"data": {"environments": []}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "status"), [(Role.READ_ONLY, 403), (Role.READ_WRITE, 200)]
)
async def test_context_route_requires_read_write(
    unauth_client: AsyncClient, session: AsyncSession, role: Role, status: int
) -> None:
    headers = await _bearer(session, role)

    with patch(_CONTEXT_GENERATOR, new_callable=AsyncMock) as generate:
        generate.return_value = make_global_context()
        response = await unauth_client.get(
            f"/deployments/{uuid4()}/context", headers=headers
        )

    assert response.status_code == status, response.text


# The agent token (FR-006)


@pytest.mark.asyncio
async def test_agent_sends_status_reports(
    agent_client: AsyncClient, session: AsyncSession
) -> None:
    deployment = await seed_deployment(session)

    pods = await gql(agent_client, *_report_pod_statuses(deployment.id))
    statuses = await gql(agent_client, *_report_deployment_statuses(deployment.id))

    assert pods["reportPodStatuses"]["podsUpdated"] == 1
    assert statuses["reportDeploymentStatuses"]["success"] is True


@pytest.mark.asyncio
async def test_agent_fetches_the_context(agent_client: AsyncClient) -> None:
    with patch(_CONTEXT_GENERATOR, new_callable=AsyncMock) as generate:
        generate.return_value = make_global_context()
        response = await agent_client.get(f"/deployments/{uuid4()}/context")

    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_agent_cannot_create_a_user(
    agent_client: AsyncClient, session: AsyncSession
) -> None:
    payload = await _post(
        agent_client,
        "create_user",
        {
            "input": {
                "username": "created-by-agent",
                "password": "a-long-enough-password",
                "displayName": "Created by agent",
                "role": "ADMIN",
            }
        },
    )

    assert _error_code(payload) == "FORBIDDEN"
    created = await session.exec(
        select(User).where(User.username == "created-by-agent")
    )
    assert created.first() is None


@pytest.mark.asyncio
async def test_agent_cannot_change_a_deployment(
    agent_client: AsyncClient, session: AsyncSession
) -> None:
    deployment = await seed_deployment(session)

    for operation, variables in (
        (
            "update_deployment_version",
            {"deploymentId": str(deployment.id), "version": "9.9.9"},
        ),
        (
            "stop_components",
            {"deploymentId": str(deployment.id), "components": ["app"]},
        ),
    ):
        payload = await _post(agent_client, operation, variables)
        assert _error_code(payload) == "FORBIDDEN", operation


# The protocol header (research R12)


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", [None, "0", "2"])
async def test_agent_request_with_another_protocol_gets_426(
    unauth_client: AsyncClient,
    session: AsyncSession,
    agent_headers: dict[str, str],
    protocol: str | None,
) -> None:
    deployment_id = (await seed_deployment(session)).id
    headers = {"Authorization": agent_headers["Authorization"]}
    if protocol is not None:
        headers[AGENT_PROTOCOL_HEADER] = protocol
    operation, variables = _report_pod_statuses(deployment_id)

    graphql = await unauth_client.post(
        "/graphql",
        json={"query": load_query(operation), "variables": variables},
        headers=headers,
    )
    with patch(_CONTEXT_GENERATOR, new_callable=AsyncMock) as generate:
        rest = await unauth_client.get(
            f"/deployments/{deployment_id}/context", headers=headers
        )

    for response in (graphql, rest):
        assert response.status_code == 426, response.text
        (error,) = response.json()["errors"]
        assert error["extensions"] == {
            "code": "AGENT_PROTOCOL_MISMATCH",
            "expected": "1",
            "received": protocol,
        }
    generate.assert_not_awaited()
    assert (await session.exec(select(PodStatus))).all() == []
