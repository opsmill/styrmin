"""Propagation of the agent API (specs/035-stafett-orchestration, contracts/agent-api.md).

Each field is driven over HTTP with the ``styrmin-agent`` token and the
protocol header, and its effect is read back from the database (constitution
§V). ``tests/integration/agent_operations/test_leases.py`` has the other cases
in which a request is refused.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from styrmin_backend.orchestration.tasks import tasks
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.helpers.orchestration import ClaimedOperation, agent_claims, start_operation

from styrmin_backend.db.models import (
    StepKind,
    StepStatus,
    TaskType,
)
from styrmin_backend.db.models import (
    Step as StepRow,
)
from styrmin_backend.db.models import (
    Task as TaskRow,
)
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import StepParent

from ._queries import load_query
from .conftest import gql
from .seeds import (
    global_context_dict,
    seed_application_instance,
    seed_backup_storage_location,
    seed_deployment,
    seed_task,
)

pytestmark = pytest.mark.asyncio


async def _operation(
    session: AsyncSession,
    kind: AgentOperationKind,
    arguments: dict[str, Any],
    *,
    deployment_id: UUID,
    task_id: UUID,
) -> ClaimedOperation:
    """An operation of ``task_id`` that the agent executes."""
    operation_id = await start_operation(
        SqlModelUnitOfWork(session),
        kind,
        arguments,
        deployment_id=deployment_id,
        parent=StepParent.of_task(task_id),
    )
    claimed = await agent_claims()
    assert claimed is not None and claimed.id == operation_id
    return claimed


async def _claimed_update(
    session: AsyncSession,
) -> tuple[Any, TaskRow, ClaimedOperation]:
    deployment = await seed_deployment(session)
    instance = await seed_application_instance(session, deployment=deployment)
    instance.context = global_context_dict(deployment_id=deployment.id)
    session.add(instance)
    await session.commit()
    task = await seed_task(
        session, deployment=deployment, task_type=TaskType.UPDATE_INSTANCE
    )
    operation = await _operation(
        session,
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(instance.id)},
        deployment_id=deployment.id,
        task_id=task.id,
    )
    return instance, task, operation


def _ids(operation: ClaimedOperation) -> dict[str, Any]:
    return {"operationId": str(operation.id), "attempt": operation.attempt}


@pytest.mark.parametrize(
    "operation_name", ["agent_operation_input", "agent_operation_credentials"]
)
async def test_a_request_about_a_completed_operation_is_refused(
    client: AsyncClient,
    session: AsyncSession,
    agent_headers: dict[str, str],
    operation_name: str,
) -> None:
    _instance, _task, operation = await _claimed_update(session)
    await operation.complete()

    response = await client.post(
        "/graphql",
        json={"query": load_query(operation_name), "variables": _ids(operation)},
        headers=agent_headers,
    )

    errors = response.json()["errors"]
    assert errors[0]["extensions"]["code"] == "AGENT_LEASE_INVALID"


async def test_step_is_recorded_on_the_operations_task(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    _instance, task, operation = await _claimed_update(session)

    data = await gql(
        client,
        "record_agent_operation_step",
        {
            "input": {
                **_ids(operation),
                "key": "styrmin-deployment-write",
                "event": "STARTED",
                "name": "Write the StyrminDeployment",
                "kind": "RESOURCE_WRITE",
            }
        },
        headers=agent_headers,
    )

    task_id = task.id
    session.expire_all()
    (step,) = (
        await session.exec(select(StepRow).where(StepRow.task_id == task_id))
    ).all()
    assert data["recordAgentOperationStep"] == str(step.id)
    assert step.key == "styrmin-deployment-write"
    assert step.kind == StepKind.RESOURCE_WRITE
    assert step.status == StepStatus.RUNNING


# ---------------------------------------------------------------------------
# agentOperationInput, agentOperationCredentials, agentDeployments
# ---------------------------------------------------------------------------


async def test_input_returns_the_stored_instance_context(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    instance, _task, operation = await _claimed_update(session)

    data = await gql(
        client, "agent_operation_input", _ids(operation), headers=agent_headers
    )

    built = data["agentOperationInput"]
    assert built["instance"] == instance.context
    assert built["instanceSequence"] == instance.sequence
    assert built["previousInstance"] is None
    assert built["veleroBody"] is None
    run = await tasks.get_run(str(operation.id))
    assert run.inputs["arguments"] == {"instance_id": str(instance.id)}


async def test_credentials_of_a_sync_bsl_operation_are_the_keys_of_the_location(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    deployment = await seed_deployment(session)
    task = await seed_task(session, deployment=deployment)
    location = await seed_backup_storage_location(session)
    operation = await _operation(
        session,
        AgentOperationKind.SYNC_BSL,
        {
            "action": "update_credentials",
            "bsl_id": str(location.id),
            "namespace": "styrmin",
        },
        deployment_id=deployment.id,
        task_id=task.id,
    )

    data = await gql(
        client, "agent_operation_credentials", _ids(operation), headers=agent_headers
    )

    assert data["agentOperationCredentials"] == {
        "accessKeyId": location.access_key_id,
        "secretAccessKey": location.secret_access_key,
        "env": None,
    }
    run = await tasks.get_run(str(operation.id))
    assert location.secret_access_key not in str(run.inputs)


async def test_agent_deployments_lists_live_deployments(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    from datetime import UTC, datetime

    live = await seed_deployment(session)
    internal = await seed_deployment(session, internal=True)
    instance = await seed_application_instance(session, deployment=internal)
    internal.active_application_instance_id = instance.id
    deleted = await seed_deployment(session)
    deleted.deleted_at = datetime.now(UTC)
    session.add_all([internal, deleted])
    await session.commit()

    data = await gql(client, "agent_deployments", headers=agent_headers)

    targets = {target["id"]: target for target in data["agentDeployments"]}
    assert set(targets) == {str(live.id), str(internal.id)}
    assert targets[str(live.id)] == {
        "id": str(live.id),
        "status": "pending",
        "activeInstanceId": None,
    }
    assert targets[str(internal.id)]["activeInstanceId"] == str(instance.id)


# ---------------------------------------------------------------------------
# Only the agent calls these fields
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "operation, variables",
    [
        ("agent_deployments", {}),
        ("agent_operation_credentials", {"operationId": str(uuid4()), "attempt": 1}),
    ],
)
async def test_an_admin_cannot_call_the_agent_api(
    client: AsyncClient, operation: str, variables: dict[str, Any]
) -> None:
    response = await client.post(
        "/graphql", json={"query": load_query(operation), "variables": variables}
    )

    errors = response.json()["errors"]
    assert errors[0]["extensions"]["code"] == "FORBIDDEN"
