"""Propagation of the agent API (specs/agent-without-prefect, contracts/agent-api.graphql).

Each field is driven over HTTP with the ``styrmin-agent`` token and the
protocol header, and its effect is read back from the database (constitution
§V). The concurrent claim with ``SKIP LOCKED`` needs PostgreSQL; it is covered
at the service level in
``tests/unit/services/agent_operations/test_leases.py``. Here two claims in a
row never return the same operation.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import AgentOperation, Component
from styrmin_backend.db.models import AgentOperationStatus as StatusModel
from styrmin_backend.db.models import (
    Step as StepRow,
    StepKind,
    StepStatus,
    Task as TaskRow,
    TaskStatus,
    TaskType,
)
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import StepParent
from styrmin_backend.repository.agent_operation import SQLModelAgentOperationRepository
from styrmin_backend.workflows.bsl_credentials import BslCredentials

from ._queries import load_query
from .conftest import gql
from .seeds import (
    global_context_dict,
    seed_application_instance,
    seed_deployment,
    seed_task,
)

pytestmark = pytest.mark.asyncio

_CREDENTIALS = "styrmin_backend.services.agent_operations.credentials"


async def _operation(
    session: AsyncSession,
    kind: AgentOperationKind,
    arguments: dict[str, Any],
    *,
    deployment_id: UUID,
    task_id: UUID,
    counts_toward_capacity: bool = True,
) -> UUID:
    operation = await SQLModelAgentOperationRepository(session).create(
        kind=kind,
        arguments=arguments,
        deployment_id=deployment_id,
        parent=StepParent.of_task(task_id),
        counts_toward_capacity=counts_toward_capacity,
    )
    await session.commit()
    return operation.id


async def _stored(session: AsyncSession, operation_id: UUID) -> AgentOperation:
    stored = await SQLModelAgentOperationRepository(session).get(operation_id)
    assert stored is not None
    return stored


async def _claim(
    client: AsyncClient, headers: dict[str, str], capacity: int = 1
) -> list[dict[str, Any]]:
    data = await gql(
        client,
        "claim_agent_operations",
        {"input": {"topLevelCapacity": capacity, "holder": "agent-0"}},
        headers=headers,
    )
    return data["claimAgentOperations"]


async def _seed_update(
    session: AsyncSession,
) -> tuple[Any, Any, TaskRow, UUID]:
    deployment = await seed_deployment(session)
    instance = await seed_application_instance(session, deployment=deployment)
    instance.context = global_context_dict(deployment_id=deployment.id)
    session.add(instance)
    await session.commit()
    task = await seed_task(
        session, deployment=deployment, task_type=TaskType.UPDATE_INSTANCE
    )
    operation_id = await _operation(
        session,
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(instance.id)},
        deployment_id=deployment.id,
        task_id=task.id,
    )
    return deployment, instance, task, operation_id


async def _claimed_update(
    client: AsyncClient, session: AsyncSession, headers: dict[str, str]
) -> tuple[Any, Any, TaskRow, dict[str, Any]]:
    deployment, instance, task, operation_id = await _seed_update(session)
    (lease,) = await _claim(client, headers)
    assert lease["operationId"] == str(operation_id)
    return deployment, instance, task, lease


def _ids(lease: dict[str, Any]) -> dict[str, str]:
    return {"operationId": lease["operationId"], "leaseId": lease["leaseId"]}


# ---------------------------------------------------------------------------
# claimAgentOperations, renewAgentOperationLease
# ---------------------------------------------------------------------------


async def test_claim_moves_the_operation_to_running_under_a_lease(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    deployment, instance, _task, operation_id = await _seed_update(session)

    (lease,) = await _claim(client, agent_headers)

    assert lease["kind"] == "UPDATE_INSTANCE"
    assert lease["deploymentId"] == str(deployment.id)
    assert lease["arguments"] == {"instance_id": str(instance.id)}
    assert lease["attempt"] == 1
    assert lease["checkpoint"] is None
    assert lease["countsTowardCapacity"] is True
    stored = await _stored(session, operation_id)
    assert stored.status == StatusModel.RUNNING
    assert str(stored.lease_id) == lease["leaseId"]
    assert stored.lease_holder == "agent-0"
    assert stored.claimed_at is not None


async def test_two_claims_never_return_the_same_operation(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    first_operation = (await _seed_update(session))[3]
    second_operation = (await _seed_update(session))[3]

    first = await _claim(client, agent_headers)
    second = await _claim(client, agent_headers)
    third = await _claim(client, agent_headers)

    claimed = [lease["operationId"] for lease in first + second]
    assert sorted(claimed) == sorted([str(first_operation), str(second_operation)])
    assert third == []


async def test_claim_returns_child_operations_without_capacity(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    deployment, instance, task, top_level = await _seed_update(session)
    child = await _operation(
        session,
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(instance.id)},
        deployment_id=deployment.id,
        task_id=task.id,
        counts_toward_capacity=False,
    )

    leases = await _claim(client, agent_headers, capacity=0)

    assert [lease["operationId"] for lease in leases] == [str(child)]
    assert leases[0]["countsTowardCapacity"] is False
    assert (await _stored(session, top_level)).status == StatusModel.PENDING


async def test_renew_extends_the_stored_lease(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    _deployment, _instance, _task, lease = await _claimed_update(
        client, session, agent_headers
    )

    data = await gql(
        client, "renew_agent_operation_lease", _ids(lease), headers=agent_headers
    )

    stored = await _stored(session, UUID(lease["operationId"]))
    assert stored.lease_expires_at is not None
    renewed = data["renewAgentOperationLease"]
    assert renewed.startswith(stored.lease_expires_at.isoformat()[:19])


# ---------------------------------------------------------------------------
# completeAgentOperation, recordAgentOperationCheckpoint, observeAgentOperation
# ---------------------------------------------------------------------------


async def test_complete_stores_the_redacted_outcome(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    _deployment, _instance, _task, lease = await _claimed_update(
        client, session, agent_headers
    )

    data = await gql(
        client,
        "complete_agent_operation",
        {
            "input": {
                **_ids(lease),
                "succeeded": False,
                "error": "hook failed: password=hunter2",
                "errorCode": "ACTION_REFUSED",
            }
        },
        headers=agent_headers,
    )

    assert data["completeAgentOperation"] == "FAILED"
    stored = await _stored(session, UUID(lease["operationId"]))
    assert stored.status == StatusModel.FAILED
    assert stored.error_code == "ACTION_REFUSED"
    assert stored.error is not None and "hunter2" not in stored.error
    assert stored.lease_id is None and stored.finished_at is not None


async def test_a_late_request_under_a_completed_lease_is_refused(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    _deployment, _instance, _task, lease = await _claimed_update(
        client, session, agent_headers
    )
    await gql(
        client,
        "complete_agent_operation",
        {"input": {**_ids(lease), "succeeded": True, "result": {}}},
        headers=agent_headers,
    )

    response = await client.post(
        "/graphql",
        json={
            "query": load_query("renew_agent_operation_lease"),
            "variables": _ids(lease),
        },
        headers=agent_headers,
    )

    errors = response.json()["errors"]
    assert errors[0]["extensions"]["code"] == "AGENT_LEASE_INVALID"
    stored = await _stored(session, UUID(lease["operationId"]))
    assert stored.status == StatusModel.SUCCEEDED


async def _claimed_backup(
    client: AsyncClient, session: AsyncSession, headers: dict[str, str]
) -> dict[str, Any]:
    from styrmin_backend.db.models import Backup, BackupStatus

    deployment = await seed_deployment(session)
    instance = await seed_application_instance(session, deployment=deployment)
    backup = Backup(
        name=f"backup-{uuid4().hex[:8]}",
        status=BackupStatus.IN_PROGRESS,
        instance_id=instance.id,
    )
    session.add(backup)
    await session.commit()
    operation = await SQLModelAgentOperationRepository(session).create(
        kind=AgentOperationKind.VELERO_BACKUP,
        arguments={
            "backup_id": str(backup.id),
            "velero_backup_name": backup.name,
            "velero_namespace": "styrmin",
        },
        deployment_id=deployment.id,
        parent=StepParent.of_backup(backup.id),
    )
    await session.commit()
    (lease,) = await _claim(client, headers)
    assert lease["operationId"] == str(operation.id)
    return lease


async def test_checkpoint_is_stored(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    lease = await _claimed_backup(client, session, agent_headers)

    data = await gql(
        client,
        "record_agent_operation_checkpoint",
        {"input": {**_ids(lease), "checkpoint": "backup_create_requested"}},
        headers=agent_headers,
    )

    assert data["recordAgentOperationCheckpoint"] is True
    stored = await _stored(session, UUID(lease["operationId"]))
    assert stored.checkpoint == "backup_create_requested"


async def test_observe_stores_the_servers_decision(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    lease = await _claimed_backup(client, session, agent_headers)

    data = await gql(
        client,
        "observe_agent_operation",
        {"input": {**_ids(lease), "facts": {"backup_present": True}}},
        headers=agent_headers,
    )

    decision = data["observeAgentOperation"]
    assert decision["continueFrom"] is None and decision["failReason"]
    stored = await _stored(session, UUID(lease["operationId"]))
    assert stored.status == StatusModel.FAILED
    assert stored.error_code == "RECOVERY_AMBIGUOUS"
    assert stored.error == decision["failReason"]


# ---------------------------------------------------------------------------
# recordAgentOperationStep, agentTask, startAgentChildTask
# ---------------------------------------------------------------------------


async def test_step_is_recorded_on_the_operations_task(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    _deployment, _instance, task, lease = await _claimed_update(
        client, session, agent_headers
    )

    data = await gql(
        client,
        "record_agent_operation_step",
        {
            "input": {
                **_ids(lease),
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


async def test_agent_task_reads_a_task_of_the_operations_deployment(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    deployment, _instance, _task, lease = await _claimed_update(
        client, session, agent_headers
    )
    child = await seed_task(
        session,
        deployment=deployment,
        task_type=TaskType.STOP_COMPONENTS,
        status=TaskStatus.FAILED,
        message="component stop failed",
    )

    data = await gql(
        client,
        "agent_task",
        {**_ids(lease), "taskId": str(child.id)},
        headers=agent_headers,
    )

    assert data["agentTask"] == {
        "id": str(child.id),
        "status": "failed",
        "error": "component stop failed",
    }


async def test_agent_task_refuses_a_task_of_another_deployment(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    _deployment, _instance, _task, lease = await _claimed_update(
        client, session, agent_headers
    )
    foreign = await seed_task(session)

    response = await client.post(
        "/graphql",
        json={
            "query": load_query("agent_task"),
            "variables": {**_ids(lease), "taskId": str(foreign.id)},
        },
        headers=agent_headers,
    )

    errors = response.json()["errors"]
    assert errors[0]["extensions"]["code"] == "DEPLOYMENT_SCOPE_VIOLATION"


async def test_child_task_is_started_on_the_operations_deployment(
    client: AsyncClient,
    session: AsyncSession,
    agent_headers: dict[str, str],
    prefect_manager_mock,
) -> None:
    async def _run(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(id=uuid4())

    prefect_manager_mock.run_action = AsyncMock(side_effect=_run)
    deployment, _instance, task, lease = await _claimed_update(
        client, session, agent_headers
    )
    session.add(
        Component(
            name="app",
            enabled=False,
            config={"identifier": {"label": {"app.kubernetes.io/name": "app"}}},
            deployment_id=deployment.id,
        )
    )
    hook = StepRow(
        task_id=task.id,
        key="hook:upgrade:core",
        name="Run the upgrade hook",
        kind=StepKind.HOOK,
        status=StepStatus.RUNNING,
    )
    session.add(hook)
    await session.commit()
    deployment_id, hook_id = deployment.id, hook.id

    data = await gql(
        client,
        "start_agent_child_task",
        {
            "input": {
                **_ids(lease),
                "stepId": str(hook_id),
                "kind": "START_COMPONENTS",
                "components": ["app"],
            }
        },
        headers=agent_headers,
    )

    started = data["startAgentChildTask"]
    assert started["started"] is True
    session.expire_all()
    child = await session.get(TaskRow, UUID(started["taskId"]))
    assert child is not None
    assert child.deployment_id == deployment_id
    assert child.started_by_step_id == hook_id
    assert child.type == TaskType.START_COMPONENTS


# ---------------------------------------------------------------------------
# agentOperationInput, agentOperationCredentials, agentDeployments
# ---------------------------------------------------------------------------


async def test_input_returns_the_stored_instance_context(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    _deployment, instance, _task, lease = await _claimed_update(
        client, session, agent_headers
    )

    data = await gql(
        client, "agent_operation_input", _ids(lease), headers=agent_headers
    )

    built = data["agentOperationInput"]
    assert built["instance"] == instance.context
    assert built["instanceSequence"] == instance.sequence
    assert built["previousInstance"] is None
    assert built["veleroBody"] is None
    stored = await _stored(session, UUID(lease["operationId"]))
    assert stored.arguments == {"instance_id": str(instance.id)}


async def test_credentials_of_a_sync_bsl_operation_come_from_the_block(
    client: AsyncClient, session: AsyncSession, agent_headers: dict[str, str]
) -> None:
    deployment = await seed_deployment(session)
    task = await seed_task(session, deployment=deployment)
    bsl_id = uuid4()
    await _operation(
        session,
        AgentOperationKind.SYNC_BSL,
        {
            "action": "create",
            "bsl_id": str(bsl_id),
            "namespace": "styrmin",
            "bucket": "b",
            "region": "r",
            "endpoint": "https://s3.example.com",
        },
        deployment_id=deployment.id,
        task_id=task.id,
    )
    (lease,) = await _claim(client, agent_headers)
    keys = BslCredentials(access_key_id="test-id", secret_access_key="test-key")

    with patch(
        f"{_CREDENTIALS}.load_bsl_credentials", AsyncMock(return_value=keys)
    ) as load:
        data = await gql(
            client, "agent_operation_credentials", _ids(lease), headers=agent_headers
        )

    load.assert_awaited_once_with(str(bsl_id))
    assert data["agentOperationCredentials"] == {
        "accessKeyId": "test-id",
        "secretAccessKey": "test-key",
        "env": None,
    }
    stored = await _stored(session, UUID(lease["operationId"]))
    assert "test-key" not in str(stored.arguments)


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
        (
            "claim_agent_operations",
            {"input": {"topLevelCapacity": 1, "holder": "admin"}},
        ),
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
