"""Lease rules of the agent API (FR-008, FR-017, FR-018), on SQLite and PostgreSQL.

Every lease-scoped call is refused under an expired, a wrong or a completed
lease, credentials included. A step lands on the operation's own parent, and a
child task acts on the operation's own deployment.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import AgentOperation
from styrmin_backend.db.models import AgentOperationStatus as StatusModel
from styrmin_backend.db.models import ApplicationDriverVersion, ApplicationInstance
from styrmin_backend.db.models import Deployment as DeploymentModel
from styrmin_backend.db.models import InstanceStatus
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    AgentOperationStatus,
)
from styrmin_backend.domain.models import (
    StepEvent,
    StepKind,
    StepParent,
    Task,
    TaskType,
)
from styrmin_backend.repository.db_clock import db_now_plus
from styrmin_backend.services.agent_operations import leases
from styrmin_backend.services.agent_operations.credentials import (
    get_operation_credentials,
)
from styrmin_backend.services.agent_operations.inputs import build_operation_input
from styrmin_backend.services.agent_operations.leases import (
    AgentChildRequestKind,
    AgentStepRecord,
)
from styrmin_backend.services.exceptions import (
    AgentCredentialsUnavailableError,
    AgentLeaseInvalidError,
    DeploymentScopeViolationError,
    ValidationError,
)
from styrmin_backend.services.steps.exceptions import InvalidStartingStepError
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from styrmin_backend.workflows.bsl_credentials import BslCredentials
from tests.unit.steps.conftest import Parents

_CREDENTIALS = "styrmin_backend.services.agent_operations.credentials"


async def _create(
    uow: SqlModelUnitOfWork,
    kind: AgentOperationKind,
    arguments: dict[str, Any],
    parents: Parents,
    parent: StepParent | None = None,
    deployment_id: UUID | None = None,
) -> AgentOperation:
    return await uow.agent_operations.create(
        kind=kind,
        arguments=arguments,
        deployment_id=deployment_id or parents.deployment_id,
        parent=parent or StepParent.of_task(parents.task.id),
    )


async def _claimed(
    uow: SqlModelUnitOfWork,
    parents: Parents,
    kind: AgentOperationKind = AgentOperationKind.UPDATE_INSTANCE,
    arguments: dict[str, Any] | None = None,
    parent: StepParent | None = None,
) -> AgentOperation:
    """Create one operation and claim it. No other operation is pending."""
    operation = await _create(
        uow,
        kind,
        arguments or {"instance_id": str(parents.instance_id)},
        parents,
        parent,
    )
    claimed = await leases.claim(1, "agent-0", uow)
    assert [claimed_operation.id for claimed_operation in claimed] == [operation.id]
    return claimed[0]


def _lease(operation: AgentOperation) -> UUID:
    assert operation.lease_id is not None
    return operation.lease_id


# ---------------------------------------------------------------------------
# Every lease-scoped call is refused without a valid lease (FR-018)
# ---------------------------------------------------------------------------

LeaseCall = Callable[[SqlModelUnitOfWork, Parents, UUID, UUID], Awaitable[Any]]

LEASE_SCOPED_CALLS: dict[str, LeaseCall] = {
    "renew": lambda uow, _p, op, lease: leases.renew(op, lease, uow),
    "complete": lambda uow, _p, op, lease: leases.complete(
        op, lease, succeeded=False, uow=uow, error="late"
    ),
    "checkpoint": lambda uow, _p, op, lease: leases.record_checkpoint(
        op, lease, "backup_created", uow
    ),
    "observe": lambda uow, _p, op, lease: leases.observe(
        op, lease, {"backup_present": False}, uow
    ),
    "step": lambda uow, _p, op, lease: leases.record_step(
        op,
        lease,
        AgentStepRecord(
            key="hook", event=StepEvent.STARTED, name="Hook", kind=StepKind.HOOK
        ),
        uow,
    ),
    "task": lambda uow, p, op, lease: leases.get_task(op, lease, p.task.id, uow),
    "child_task": lambda uow, _p, op, lease: leases.start_child_task(
        op,
        lease,
        step_id=uuid4(),
        kind=AgentChildRequestKind.STOP_COMPONENTS,
        components=["app"],
        uow=uow,
    ),
    "input": lambda uow, _p, op, lease: build_operation_input(op, lease, uow),
    "credentials": lambda uow, _p, op, lease: get_operation_credentials(op, lease, uow),
}


async def _expire(uow: SqlModelUnitOfWork, operation_id: UUID) -> None:
    await uow.session.exec(
        update(AgentOperation)
        .where(AgentOperation.id == operation_id)  # type: ignore[arg-type]
        .values(lease_expires_at=db_now_plus(-1))
    )
    await uow.commit()


@pytest.mark.parametrize("call", sorted(LEASE_SCOPED_CALLS))
@pytest.mark.parametrize("lease_state", ["expired", "wrong", "completed"])
async def test_a_lease_scoped_call_is_refused_without_a_valid_lease(
    uow: SqlModelUnitOfWork, parents: Parents, call: str, lease_state: str
) -> None:
    operation = await _claimed(
        uow,
        parents,
        AgentOperationKind.VELERO_BACKUP,
        {
            "backup_id": str(parents.backup_id),
            "velero_backup_name": "backup-1",
            "velero_namespace": "velero",
        },
        StepParent.of_backup(parents.backup_id),
    )
    operation_id, lease_id = operation.id, _lease(operation)
    if lease_state == "expired":
        await _expire(uow, operation_id)
    elif lease_state == "wrong":
        lease_id = uuid4()
    else:
        await leases.complete(
            operation_id, lease_id, succeeded=False, uow=uow, error="done"
        )

    with (
        patch(f"{_CREDENTIALS}.load_bsl_credentials", AsyncMock()) as load_keys,
        patch(f"{_CREDENTIALS}.load_job_env", AsyncMock()) as load_env,
        pytest.raises(AgentLeaseInvalidError),
    ):
        await LEASE_SCOPED_CALLS[call](uow, parents, operation_id, lease_id)
    load_keys.assert_not_called()
    load_env.assert_not_called()

    stored = await uow.agent_operations.get(operation_id)
    assert stored is not None
    if lease_state == "completed":
        assert stored.error == "done"
    else:
        assert stored.status == StatusModel.RUNNING
        assert stored.checkpoint is None


# ---------------------------------------------------------------------------
# Claim, renew, complete, checkpoint, observe
# ---------------------------------------------------------------------------


async def test_claim_returns_children_whatever_the_capacity(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    top_level = await _create(
        uow,
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(parents.instance_id)},
        parents,
    )
    child = await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments={"instance_id": str(parents.instance_id)},
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.other_task.id),
        counts_toward_capacity=False,
    )

    claimed = await leases.claim(0, "agent-0", uow)

    assert [operation.id for operation in claimed] == [child.id]
    stored = await uow.agent_operations.get(top_level.id)
    assert stored is not None and stored.status == StatusModel.PENDING


@pytest.mark.parametrize("capacity, holder", [(-1, "agent-0"), (1, ""), (1, "x" * 254)])
async def test_claim_refuses_a_bad_request(
    uow: SqlModelUnitOfWork, capacity: int, holder: str
) -> None:
    with pytest.raises(ValidationError):
        await leases.claim(capacity, holder, uow)


async def test_renew_extends_a_valid_lease(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)
    before = operation.lease_expires_at
    assert before is not None
    await asyncio.sleep(1.1)

    expires_at = await leases.renew(operation.id, _lease(operation), uow)

    assert expires_at.tzinfo is not None
    assert expires_at.replace(tzinfo=None) > before.replace(tzinfo=None)


async def test_complete_redacts_the_error_and_clears_the_lease(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)

    status = await leases.complete(
        operation.id,
        _lease(operation),
        succeeded=False,
        uow=uow,
        error="hook failed: password=hunter2",
        error_code="ACTION_REFUSED",
    )

    assert status is AgentOperationStatus.FAILED
    stored = await uow.agent_operations.get(operation.id)
    assert stored is not None
    assert stored.error_code == "ACTION_REFUSED"
    assert stored.error is not None and "hunter2" not in stored.error
    assert stored.lease_id is None


async def test_a_result_of_the_wrong_shape_fails_the_operation_with_invalid_result(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    """Review fix (silent H4): it used to raise, so the agent retried and the
    operation ended as a misleading ``AGENT_LOST``."""
    operation = await _claimed(uow, parents)

    status = await leases.complete(
        operation.id,
        _lease(operation),
        succeeded=True,
        uow=uow,
        result={"context": {}},
    )

    assert status is AgentOperationStatus.FAILED
    stored = await uow.agent_operations.get(operation.id)
    assert stored is not None
    assert stored.error_code == "INVALID_RESULT"
    assert stored.error is not None
    assert "does not match the operation's result model" in stored.error
    assert stored.result is None
    assert stored.lease_id is None


async def test_complete_refuses_an_error_code_that_is_not_a_code(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)

    with pytest.raises(ValidationError):
        await leases.complete(
            operation.id,
            _lease(operation),
            succeeded=False,
            uow=uow,
            error_code="not a code",
        )


async def _claimed_backup(uow: SqlModelUnitOfWork, parents: Parents) -> AgentOperation:
    return await _claimed(
        uow,
        parents,
        AgentOperationKind.VELERO_BACKUP,
        {
            "backup_id": str(parents.backup_id),
            "velero_backup_name": "backup-1",
            "velero_namespace": "velero",
        },
        StepParent.of_backup(parents.backup_id),
    )


async def test_observe_fails_an_ambiguous_operation_with_manual_recovery(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    """No checkpoint, yet a Backup exists: the server fails the operation (T082)."""
    operation = await _claimed_backup(uow, parents)

    decision = await leases.observe(
        operation.id, _lease(operation), {"backup_present": True}, uow
    )

    assert decision.fail is not None and decision.continue_from is None
    assert "Manual recovery is required" in decision.fail
    stored = await uow.agent_operations.get(operation.id)
    assert stored is not None
    assert stored.status == StatusModel.FAILED
    assert stored.error_code == "RECOVERY_AMBIGUOUS"
    assert stored.error is not None
    assert "Manual recovery is required" in stored.error
    assert stored.lease_id is None


async def test_observe_lets_an_unambiguous_operation_continue(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    """No checkpoint and no Backup: the operation continues from ``create`` (T082)."""
    operation = await _claimed_backup(uow, parents)

    decision = await leases.observe(
        operation.id, _lease(operation), {"backup_present": False}, uow
    )

    assert decision.continue_from == "create" and decision.fail is None
    stored = await uow.agent_operations.get(operation.id)
    assert stored is not None
    assert stored.status == StatusModel.RUNNING
    assert stored.lease_id is not None


async def test_observe_refuses_a_kind_that_is_not_resumed(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)

    with pytest.raises(ValidationError):
        await leases.observe(operation.id, _lease(operation), {}, uow)


# ---------------------------------------------------------------------------
# The step parent comes from the operation
# ---------------------------------------------------------------------------


async def test_a_step_lands_on_the_operations_own_parent(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)

    await leases.record_step(
        operation.id,
        _lease(operation),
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
        _lease(operation),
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
# Child tasks and task reads stay inside the operation's deployment (FR-008)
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


async def _open_hook_step(
    uow: SqlModelUnitOfWork, task_id: UUID, key: str = "hook"
) -> UUID:
    from datetime import UTC, datetime

    from styrmin_backend.services.steps.recorder import open_step

    step = await open_step(
        StepParent.of_task(task_id),
        key,
        "Hook",
        StepKind.HOOK,
        datetime.now(UTC),
        uow=uow,
    )
    await uow.commit()
    return step.id


async def test_a_child_task_acts_on_the_operations_deployment(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)
    step_id = await _open_hook_step(uow, parents.task.id)
    child = Task.create(type=TaskType.STOP_COMPONENTS, deployment_id=uuid4())

    with patch(
        "styrmin_backend.services.primitives.stop_components",
        AsyncMock(return_value=child),
    ) as stop:
        started = await leases.start_child_task(
            operation.id,
            _lease(operation),
            step_id=step_id,
            kind=AgentChildRequestKind.STOP_COMPONENTS,
            components=["app"],
            uow=uow,
        )

    assert started.started is True and started.task_id == child.id
    assert stop.await_args is not None
    assert stop.await_args.kwargs["deployment_id"] == parents.deployment_id
    assert stop.await_args.kwargs["started_by_step_id"] == step_id


async def test_a_child_task_cannot_start_from_a_step_of_another_deployment(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)
    foreign_task = await _other_deployment_task(uow, parents)
    foreign_step = await _open_hook_step(uow, foreign_task.id)

    with (
        patch(
            "styrmin_backend.services.primitives.stop_components", AsyncMock()
        ) as stop,
        pytest.raises(InvalidStartingStepError),
    ):
        await leases.start_child_task(
            operation.id,
            _lease(operation),
            step_id=foreign_step,
            kind=AgentChildRequestKind.STOP_COMPONENTS,
            components=["app"],
            uow=uow,
        )
    stop.assert_not_called()


async def _upgrade_operation(
    uow: SqlModelUnitOfWork, parents: Parents, target_version: str
) -> AgentOperation:
    return await _claimed(
        uow,
        parents,
        AgentOperationKind.UPGRADE_INSTANCE,
        {
            "instance_id": str(parents.instance_id),
            "previous_instance_id": str(uuid4()),
            "target_version": target_version,
            "corehook": {"action_name": "upgrade", "function": "upgrade"},
        },
    )


async def test_apply_target_version_starts_nothing_when_already_applied(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    """T059: in an upgrade the deployment already holds the target version."""
    deployment = await uow.session.get(DeploymentModel, parents.deployment_id)
    assert deployment is not None
    operation = await _upgrade_operation(uow, parents, deployment.application_version)
    step_id = await _open_hook_step(uow, parents.task.id)

    with patch(
        "styrmin_backend.services.deployment.update_deployment_version", AsyncMock()
    ) as apply_version:
        started = await leases.start_child_task(
            operation.id,
            _lease(operation),
            step_id=step_id,
            kind=AgentChildRequestKind.APPLY_TARGET_VERSION,
            target_version=deployment.application_version,
            uow=uow,
        )

    assert started == leases.ChildTaskStarted(task_id=None, started=False)
    apply_version.assert_not_called()


async def test_apply_target_version_refuses_another_version_than_the_upgrades(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _upgrade_operation(uow, parents, "2.0.0")
    step_id = await _open_hook_step(uow, parents.task.id)

    with (
        patch(
            "styrmin_backend.services.deployment.update_deployment_version",
            AsyncMock(),
        ) as apply_version,
        pytest.raises(ValidationError, match="3.0.0"),
    ):
        await leases.start_child_task(
            operation.id,
            _lease(operation),
            step_id=step_id,
            kind=AgentChildRequestKind.APPLY_TARGET_VERSION,
            target_version="3.0.0",
            uow=uow,
        )
    apply_version.assert_not_called()


async def test_a_hook_reads_only_tasks_of_its_deployment(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)
    foreign_task = await _other_deployment_task(uow, parents)

    own = await leases.get_task(operation.id, _lease(operation), parents.task.id, uow)
    assert own.id == parents.task.id
    with pytest.raises(DeploymentScopeViolationError):
        await leases.get_task(operation.id, _lease(operation), foreign_task.id, uow)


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

    built = await build_operation_input(operation.id, _lease(operation), uow)

    assert built.instance == {"app": {"name": "seed"}}
    stored = await uow.agent_operations.get(operation.id)
    assert stored is not None
    assert stored.arguments == {"instance_id": str(parents.instance_id)}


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

    built = await build_operation_input(operation.id, _lease(operation), uow)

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
        await build_operation_input(operation.id, _lease(operation), uow)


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

    built = await build_operation_input(operation.id, _lease(operation), uow)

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

    built = await build_operation_input(operation.id, _lease(operation), uow)

    body = built.velero_body
    assert body is not None
    assert body["kind"] == "Restore"
    assert body["metadata"]["name"] == "restore-1"
    assert body["spec"]["backupName"] == "steps-backup"
    assert "namespaceMapping" not in body["spec"]
    # The agent finds the Restore by this label when it resumes (ADR-073).
    assert body["metadata"]["labels"]["styrmin.io/restore-id"] == str(
        parents.restore_id
    )
    assert built.counterpart_crd_body is None


async def test_credentials_of_a_sync_bsl_operation_come_from_the_block(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    bsl_id = uuid4()
    operation = await _claimed(
        uow,
        parents,
        AgentOperationKind.SYNC_BSL,
        {
            "action": "update_credentials",
            "bsl_id": str(bsl_id),
            "namespace": "styrmin",
        },
    )
    keys = BslCredentials(access_key_id="test-id", secret_access_key="test-key")

    with patch(
        f"{_CREDENTIALS}.load_bsl_credentials", AsyncMock(return_value=keys)
    ) as load:
        credentials = await get_operation_credentials(
            operation.id, _lease(operation), uow
        )

    load.assert_awaited_once_with(str(bsl_id))
    assert credentials.access_key_id == "test-id"
    assert credentials.secret_access_key == "test-key"
    assert "test-key" not in repr(credentials)
    stored = await uow.agent_operations.get(operation.id)
    assert stored is not None and "test-key" not in str(stored.arguments)


async def test_credentials_of_a_run_job_operation_are_its_environment(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    env = [{"name": "API_KEY", "value": "test-value"}]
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

    with patch(f"{_CREDENTIALS}.load_job_env", AsyncMock(return_value=env)) as load:
        credentials = await get_operation_credentials(
            operation.id, _lease(operation), uow
        )

    load.assert_awaited_once_with(parents.task.id)
    assert credentials.env == env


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

    with (
        patch(f"{_CREDENTIALS}.load_bsl_credentials", AsyncMock()) as load,
        pytest.raises(AgentCredentialsUnavailableError),
    ):
        await get_operation_credentials(operation.id, _lease(operation), uow)
    load.assert_not_called()


# ---------------------------------------------------------------------------
# Two agents never claim the same operation (SKIP LOCKED)
# ---------------------------------------------------------------------------


async def test_two_concurrent_claims_never_return_the_same_operation(
    database_url: str, uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    if not database_url.startswith("postgresql"):
        pytest.skip("SKIP LOCKED needs PostgreSQL")
    created = {
        (
            await _create(
                uow,
                AgentOperationKind.UPDATE_INSTANCE,
                {"instance_id": str(parents.instance_id)},
                parents,
            )
        ).id
        for _ in range(2)
    }
    await uow.commit()

    engine = create_async_engine(database_url)
    try:
        async with (
            AsyncSession(engine, expire_on_commit=False) as first,
            AsyncSession(engine, expire_on_commit=False) as second,
        ):
            first_claim, second_claim = await asyncio.gather(
                leases.claim(1, "agent-a", SqlModelUnitOfWork(first)),
                leases.claim(1, "agent-b", SqlModelUnitOfWork(second)),
            )
    finally:
        await engine.dispose()

    claimed = [operation.id for operation in first_claim + second_claim]
    assert len(claimed) == 2
    assert set(claimed) == created
