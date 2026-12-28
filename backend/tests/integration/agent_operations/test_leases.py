"""Lease rules of the agent API (FR-008, FR-017, FR-018), on SQLite and PostgreSQL.

Every call that names an operation is refused unless the agent executes that
attempt of it, credentials included. A step lands on the operation's own parent.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.integration.steps.conftest import Parents

from styrmin_backend.db.models import (
    ApplicationDriverVersion,
    ApplicationInstance,
    BackupStorageLocation,
    InstanceStatus,
)
from styrmin_backend.db.models import Deployment as DeploymentModel
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
)
from styrmin_backend.domain.models import (
    StepEvent,
    StepKind,
    StepParent,
    Task,
    TaskType,
)
from styrmin_backend.services.agent_operations import leases
from styrmin_backend.services.agent_operations.credentials import (
    get_operation_credentials,
)
from styrmin_backend.services.agent_operations.inputs import build_operation_input
from styrmin_backend.services.agent_operations.leases import (
    AgentStepRecord,
)
from styrmin_backend.services.exceptions import (
    AgentCredentialsUnavailableError,
    AgentLeaseInvalidError,
    DeploymentScopeViolationError,
)
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from styrmin_backend.orchestration.tasks import tasks
from tests.helpers.orchestration import (
    AGENT,
    ClaimedOperation,
    agent_claims,
    lose_agent,
    start_operation,
)


async def _claimed(
    uow: SqlModelUnitOfWork,
    parents: Parents,
    kind: AgentOperationKind = AgentOperationKind.UPDATE_INSTANCE,
    arguments: dict[str, Any] | None = None,
    parent: StepParent | None = None,
) -> ClaimedOperation:
    """Start one operation and give it to the agent. No other operation waits."""
    operation_id = await start_operation(
        uow,
        kind,
        arguments or {"instance_id": str(parents.instance_id)},
        deployment_id=parents.deployment_id,
        parent=parent or StepParent.of_task(parents.task.id),
    )
    claimed = await agent_claims()
    assert claimed is not None and claimed.id == operation_id
    return claimed


async def _stored_inputs(operation: ClaimedOperation) -> dict[str, Any]:
    return (await tasks.get_run(str(operation.id))).inputs["arguments"]


# ---------------------------------------------------------------------------
# Every lease-scoped call is refused without a valid lease (FR-018)
# ---------------------------------------------------------------------------

LeaseCall = Callable[[SqlModelUnitOfWork, UUID, int], Awaitable[Any]]

LEASE_SCOPED_CALLS: dict[str, LeaseCall] = {
    "step": lambda uow, operation_id, attempt: leases.record_step(
        operation_id,
        attempt,
        AgentStepRecord(
            key="hook", event=StepEvent.STARTED, name="Hook", kind=StepKind.HOOK
        ),
        uow,
    ),
    "input": lambda uow, operation_id, attempt: build_operation_input(
        operation_id, attempt, uow
    ),
    "credentials": lambda uow, operation_id, attempt: get_operation_credentials(
        operation_id, attempt, uow
    ),
}


@pytest.mark.parametrize("call", sorted(LEASE_SCOPED_CALLS))
@pytest.mark.parametrize(
    "state",
    ["expired", "another_attempt", "completed", "not_started", "cancelled", "unknown"],
)
async def test_a_call_is_refused_unless_the_agent_executes_the_attempt(
    uow: SqlModelUnitOfWork, parents: Parents, call: str, state: str
) -> None:
    arguments = {
        "backup_id": str(parents.backup_id),
        "velero_backup_name": "backup-1",
        "velero_namespace": "velero",
    }
    parent = StepParent.of_backup(parents.backup_id)
    if state in ("not_started", "cancelled"):
        operation_id = await start_operation(
            uow,
            AgentOperationKind.VELERO_BACKUP,
            arguments,
            deployment_id=parents.deployment_id,
            parent=parent,
        )
        attempt = 1
        if state == "cancelled":
            await tasks.cancel(str(operation_id))
    else:
        operation = await _claimed(
            uow, parents, AgentOperationKind.VELERO_BACKUP, arguments, parent
        )
        operation_id, attempt = operation.id, operation.attempt
        if state == "expired":
            await lose_agent(uow, operation_id)
        elif state == "another_attempt":
            attempt += 1
        elif state == "completed":
            await operation.complete()
        else:
            operation_id = uuid4()

    with pytest.raises(AgentLeaseInvalidError):
        await LEASE_SCOPED_CALLS[call](uow, operation_id, attempt)

    async with uow:
        assert (
            await uow.steps.find_by_key(StepParent.of_backup(parents.backup_id), "hook")
            is None
        )


async def test_an_operation_that_the_agent_started_is_refused(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    """Its arguments come from the agent, so they could name any storage location."""
    operation = await _claimed(uow, parents)
    child = await tasks._engine.start_child(
        AGENT,
        str(operation.id),
        operation.attempt,
        key="stolen",
        task_name=AgentOperationKind.SYNC_BSL.value,
        inputs={
            "parent": None,
            "arguments": {
                "action": "update_credentials",
                "bsl_id": str(uuid4()),
                "namespace": "styrmin",
            },
        },
    )
    claimed = await agent_claims()
    assert claimed is not None and str(claimed.id) == child.id

    with pytest.raises(AgentLeaseInvalidError):
        await get_operation_credentials(claimed.id, claimed.attempt, uow)


# ---------------------------------------------------------------------------
# The step parent comes from the operation
# ---------------------------------------------------------------------------


async def test_a_step_lands_on_the_operations_own_parent(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)

    await leases.record_step(
        operation.id,
        operation.attempt,
        AgentStepRecord(
            key="upgrade-pre-hook",
            event=StepEvent.STARTED,
            name="Pre-upgrade hook",
            kind=StepKind.HOOK,
        ),
        uow,
    )
    await leases.record_step(
        operation.id,
        operation.attempt,
        AgentStepRecord(
            key="upgrade-pre-hook",
            event=StepEvent.FAILED,
            error="token=s3cr3t refused",
        ),
        uow,
    )

    step = await uow.steps.find_by_key(
        StepParent.of_task(parents.task.id), "upgrade-pre-hook"
    )
    assert step is not None
    assert step.task_id == parents.task.id
    assert step.errors and all("s3cr3t" not in error.message for error in step.errors)
    other = await uow.steps.find_by_key(
        StepParent.of_task(parents.other_task.id), "upgrade-pre-hook"
    )
    assert other is None


def test_a_step_record_names_no_parent() -> None:
    fields = set(AgentStepRecord.__dataclass_fields__)
    assert not fields & {"task_id", "backup_id", "restore_id", "step_id"}


# ---------------------------------------------------------------------------
# An operation stays inside the operation's deployment (FR-008)
# ---------------------------------------------------------------------------


async def _other_deployment_task(uow: SqlModelUnitOfWork, parents: Parents) -> Task:
    """A task of a second deployment, with a step."""
    source = await uow.session.get(DeploymentModel, parents.deployment_id)
    assert source is not None
    other = DeploymentModel(
        name="other-deployment",
        application_version=source.application_version,
        status=source.status,
        application_driver_version_id=source.application_driver_version_id,
        environment_id=source.environment_id,
        created_by_user_id=source.created_by_user_id,
    )
    uow.session.add(other)
    await uow.session.flush()
    task = Task.create(type=TaskType.UPDATE_INSTANCE, deployment_id=other.id)
    await uow.tasks.save(task)
    await uow.session.flush()
    return task


# ---------------------------------------------------------------------------
# Input and credentials
# ---------------------------------------------------------------------------


async def test_input_returns_the_instance_context_without_storing_it(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    instance = await uow.session.get(ApplicationInstance, parents.instance_id)
    assert instance is not None
    instance.context = {"app": {"name": "seed"}}
    await uow.session.flush()
    operation = await _claimed(uow, parents)

    built = await build_operation_input(operation.id, operation.attempt, uow)

    assert built.instance == {"app": {"name": "seed"}}
    assert await _stored_inputs(operation) == {"instance_id": str(parents.instance_id)}


async def test_input_of_an_upgrade_carries_both_instances_and_the_target_actions(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    """An upgrade runs the hooks of the driver version it upgrades *to*.

    ``contracts/operation-kinds.md`` (``upgrade_instance``): the input carries
    both instances and the *target* driver version's ``actions_source``. The
    previous instance is bound to another driver version with other actions,
    so a mix-up between the two (issue #375) shows here.
    """
    previous = await uow.session.get(ApplicationInstance, parents.instance_id)
    assert previous is not None
    previous.context = {"which": "previous"}
    previous_driver_version = await uow.session.get(
        ApplicationDriverVersion, previous.application_driver_version_id
    )
    assert previous_driver_version is not None
    previous_driver_version.actions_source = "def pre(ctx):\n    return 'v1'\n"
    target_driver_version = ApplicationDriverVersion(
        application_driver_id=previous_driver_version.application_driver_id,
        version="2.0.0",
        application_supported_versions="*",
        source_repository=previous_driver_version.source_repository,
        helm_chart_id=previous_driver_version.helm_chart_id,
        actions_source="def pre(ctx):\n    return 'v2'\n",
    )
    uow.session.add(target_driver_version)
    await uow.session.flush()
    target = ApplicationInstance(
        name="steps-target",
        application_version="2.0.0",
        status=InstanceStatus.PENDING,
        deployment_id=parents.deployment_id,
        application_driver_version_id=target_driver_version.id,
        sequence=2,
        context={"which": "target"},
    )
    uow.session.add(target)
    await uow.session.flush()
    operation = await _claimed(
        uow,
        parents,
        AgentOperationKind.UPGRADE_INSTANCE,
        {
            "instance_id": str(target.id),
            "previous_instance_id": str(previous.id),
            "target_version": "2.0.0",
            "prehook": {"action_name": "upgrade", "function": "pre"},
        },
    )

    built = await build_operation_input(operation.id, operation.attempt, uow)

    assert built.instance == {"which": "target"}
    assert built.previous_instance == {"which": "previous"}
    assert built.actions_source == "def pre(ctx):\n    return 'v2'\n"


async def test_input_refuses_an_instance_of_another_deployment(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    foreign_task = await _other_deployment_task(uow, parents)
    instance = await uow.session.get(ApplicationInstance, parents.instance_id)
    assert instance is not None
    foreign = ApplicationInstance(
        name="foreign-instance",
        application_version="1.0.0",
        status=InstanceStatus.RUNNING,
        deployment_id=foreign_task.deployment_id,
        application_driver_version_id=instance.application_driver_version_id,
        sequence=1,
        context={"secret": "other deployment"},
    )
    uow.session.add(foreign)
    await uow.session.flush()
    operation = await _claimed(
        uow,
        parents,
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(foreign.id)},
    )

    with pytest.raises(DeploymentScopeViolationError):
        await build_operation_input(operation.id, operation.attempt, uow)


async def test_input_of_a_velero_backup_is_the_backup_body(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(
        uow,
        parents,
        AgentOperationKind.VELERO_BACKUP,
        {
            "backup_id": str(parents.backup_id),
            "velero_backup_name": "backup-1",
            "velero_namespace": "styrmin",
        },
        StepParent.of_backup(parents.backup_id),
    )

    built = await build_operation_input(operation.id, operation.attempt, uow)

    body = built.velero_body
    assert body is not None
    assert body["kind"] == "Backup"
    assert body["metadata"]["name"] == "backup-1"
    assert body["spec"]["includedNamespaces"] == [f"styrmin-{parents.deployment_id}"]
    # The agent finds the Backup by this label when it resumes (ADR-073).
    assert body["metadata"]["labels"]["styrmin.io/backup-id"] == str(parents.backup_id)


async def test_input_of_an_in_place_velero_restore_is_the_restore_body(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    namespace = f"styrmin-{parents.deployment_id}"
    async with uow:
        restore = await uow.restores.get(parents.restore_id)
        assert restore is not None
        restore.target_namespace = namespace
        uow.session.add(restore)
        await uow.commit()
    operation = await _claimed(
        uow,
        parents,
        AgentOperationKind.VELERO_RESTORE,
        {
            "restore_id": str(parents.restore_id),
            "velero_restore_name": "restore-1",
            "velero_namespace": "styrmin",
            "target_namespace": namespace,
        },
        StepParent.of_restore(parents.restore_id),
    )

    built = await build_operation_input(operation.id, operation.attempt, uow)

    body = built.velero_body
    assert body is not None
    assert body["kind"] == "Restore"
    assert body["metadata"]["name"] == "restore-1"
    assert body["spec"]["backupName"] == f"styrmin-{parents.backup_id}"
    assert "namespaceMapping" not in body["spec"]
    # The agent finds the Restore by this label when it resumes (ADR-073).
    assert body["metadata"]["labels"]["styrmin.io/restore-id"] == str(
        parents.restore_id
    )
    assert built.counterpart_crd_body is None


async def test_credentials_of_a_sync_bsl_operation_are_the_keys_of_the_location(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    location = BackupStorageLocation(
        name="location",
        endpoint="https://s3.example.com",
        bucket="bucket",
        region="eu-west-1",
        access_key_id="test-id",
        secret_access_key="test-key",
    )
    uow.session.add(location)
    await uow.session.flush()
    operation = await _claimed(
        uow,
        parents,
        AgentOperationKind.SYNC_BSL,
        {
            "action": "update_credentials",
            "bsl_id": str(location.id),
            "namespace": "styrmin",
        },
    )

    credentials = await get_operation_credentials(operation.id, operation.attempt, uow)

    assert credentials.access_key_id == "test-id"
    assert credentials.secret_access_key == "test-key"
    assert "test-key" not in repr(credentials)
    assert "test-key" not in str(await _stored_inputs(operation))


async def test_credentials_of_a_run_job_operation_are_its_environment(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    env = [{"name": "API_KEY", "value": "test-value"}]
    await uow.job_environments.save(parents.task.id, env)
    operation = await _claimed(
        uow,
        parents,
        AgentOperationKind.RUN_JOB_COMMAND,
        {
            "task_id": str(parents.task.id),
            "namespace": "ns",
            "image": "busybox",
            "commands": ["true"],
            "env_names": ["API_KEY"],
        },
    )

    credentials = await get_operation_credentials(operation.id, operation.attempt, uow)

    assert credentials.env == env
    assert "test-value" not in str(await _stored_inputs(operation))


@pytest.mark.parametrize(
    "kind, arguments",
    [
        (AgentOperationKind.UPDATE_INSTANCE, None),
        (
            AgentOperationKind.SYNC_BSL,
            {"action": "delete", "bsl_id": str(uuid4()), "namespace": "styrmin"},
        ),
    ],
)
async def test_credentials_are_refused_for_other_kinds(
    uow: SqlModelUnitOfWork,
    parents: Parents,
    kind: AgentOperationKind,
    arguments: dict[str, Any] | None,
) -> None:
    operation = await _claimed(uow, parents, kind, arguments)

    with pytest.raises(AgentCredentialsUnavailableError):
        await get_operation_credentials(operation.id, operation.attempt, uow)
