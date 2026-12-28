"""The lease sweeper (research R3, R5; critique E1, E4, E11), on SQLite and PostgreSQL.

- An expired lease is reflected in the operation status by the next pass, so
  within ``LEASE_SECONDS + SWEEP_INTERVAL_SECONDS`` (40 s) of the last renewal
  (SC-007).
- A resumable operation goes back to ``pending`` until its third attempt, then
  fails with ``AGENT_LOST``.
- A pending operation past its claim deadline fails with ``AGENT_UNAVAILABLE``.
- A reservation whose holder ended is released, unless an operation on the
  deployment still runs.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update
from sqlmodel import col

from styrmin_backend.db.models import (
    AgentOperation,
    BackupStatus,
    DeploymentReservation,
    DeploymentReservationHolderKind,
    DeploymentState,
    RestoreStatus,
)
from styrmin_backend.db.models import Backup as BackupModel
from styrmin_backend.db.models import Deployment as DeploymentModel
from styrmin_backend.db.models import Restore as RestoreModel
from styrmin_backend.db.models import AgentOperationStatus as StatusModel
from styrmin_backend.db.models import Task as TaskModel
from styrmin_backend.db.models import TaskStatus
from styrmin_backend.domain.agent_operations import MAX_ATTEMPTS, AgentOperationKind
from styrmin_backend.domain.models import StepKind, StepParent, StepStatus
from styrmin_backend.repository.agent_operation import LEASE_SECONDS
from styrmin_backend.repository.db_clock import db_now_plus
from styrmin_backend.services.agent_operations import sweeper
from styrmin_backend.services.agent_operations.sweeper import (
    NO_CLAIM_WARNING_SECONDS,
    RESERVATION_REPAIR_MIN_AGE_SECONDS,
    SWEEP_INTERVAL_SECONDS,
    sweep_once,
)
from styrmin_backend.services.agent_operations.stale_holders import (
    BACKUP_FLOW_RUN_ENDED_MESSAGE,
    FLOW_RUN_SETTLE_SECONDS,
    RESTORE_FLOW_RUN_ENDED_MESSAGE,
    STALE_HOLDER_MIN_AGE_SECONDS,
    TASK_FLOW_RUN_MISSING_MESSAGE,
    FlowRunState,
    task_callback_lost_message,
)
from styrmin_backend.services.steps.recorder import open_step
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from styrmin_backend.workflows.models import PrefectAction
from tests.unit.steps.conftest import Parents

HolderKind = DeploymentReservationHolderKind


def _update_instance_arguments(parents: Parents) -> dict[str, Any]:
    return {"instance_id": str(parents.instance_id)}


def _velero_backup_arguments(parents: Parents) -> dict[str, Any]:
    return {
        "backup_id": str(parents.backup_id),
        "velero_backup_name": "styrmin-backup",
        "velero_namespace": "velero",
    }


async def _claimed(
    uow: SqlModelUnitOfWork,
    parents: Parents,
    kind: AgentOperationKind = AgentOperationKind.UPDATE_INSTANCE,
) -> AgentOperation:
    if kind is AgentOperationKind.VELERO_BACKUP:
        arguments = _velero_backup_arguments(parents)
        parent = StepParent.of_backup(parents.backup_id)
    else:
        arguments = _update_instance_arguments(parents)
        parent = StepParent.of_task(parents.task.id)
    operation = await uow.agent_operations.create(
        kind=kind,
        arguments=arguments,
        deployment_id=parents.deployment_id,
        parent=parent,
    )
    [claimed] = await uow.agent_operations.claim(1, "agent-0")
    assert claimed.id == operation.id
    return claimed


async def _shift(uow: SqlModelUnitOfWork, operation_id: UUID, **seconds: int) -> None:
    """Move the operation's lease expiry or claim deadline by whole seconds from now."""
    values = {column: db_now_plus(offset) for column, offset in seconds.items()}
    await uow.session.exec(
        update(AgentOperation)
        .where(col(AgentOperation.id) == operation_id)
        .values(**values)
    )


async def _age_reservation(uow: SqlModelUnitOfWork, deployment_id: UUID) -> None:
    await uow.session.exec(
        update(DeploymentReservation)
        .where(col(DeploymentReservation.deployment_id) == deployment_id)
        .values(created_at=db_now_plus(-RESERVATION_REPAIR_MIN_AGE_SECONDS - 5))
    )


async def _set_task_status(
    uow: SqlModelUnitOfWork, task_id: UUID, status: TaskStatus
) -> None:
    task = await uow.session.get(TaskModel, task_id)
    assert task is not None
    task.status = status
    await uow.session.flush()


# ---------------------------------------------------------------------------
# Expired leases (SC-007, research R5)
# ---------------------------------------------------------------------------


def test_a_lost_agent_is_detected_within_40_seconds_of_its_last_renewal() -> None:
    # The lease expires LEASE_SECONDS after the last renewal; the next pass
    # starts at most SWEEP_INTERVAL_SECONDS later and reflects it (tests below).
    assert LEASE_SECONDS + SWEEP_INTERVAL_SECONDS <= 40


async def test_an_expired_lease_fails_the_operation_with_agent_lost(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)
    # The agent stopped just after a renewal; the lease has now expired.
    await _shift(uow, operation.id, lease_expires_at=-1)

    report = await sweep_once(uow)

    assert report.lost == [operation.id]
    failed = await uow.agent_operations.get(operation.id)
    assert failed is not None
    assert failed.status == StatusModel.FAILED
    assert failed.error_code == "AGENT_LOST"
    assert failed.error == sweeper.AGENT_LOST_MESSAGE
    assert failed.lease_id is None
    assert failed.finished_at is not None


async def test_a_lease_that_has_not_expired_is_left_alone(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents)
    await _shift(uow, operation.id, lease_expires_at=5)

    report = await sweep_once(uow)

    assert report.lost == [] and report.resumed == []
    running = await uow.agent_operations.get(operation.id)
    assert running is not None and running.status == StatusModel.RUNNING


async def test_a_resumable_operation_is_resumed_until_its_third_attempt(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _claimed(uow, parents, AgentOperationKind.VELERO_BACKUP)

    for attempt in range(2, MAX_ATTEMPTS + 1):
        await _shift(uow, operation.id, lease_expires_at=-1, claim_deadline=-1)
        report = await sweep_once(uow)

        assert report.resumed == [operation.id]
        resumed = await uow.agent_operations.get(operation.id)
        assert resumed is not None
        assert resumed.status == StatusModel.PENDING
        assert resumed.attempt == attempt
        assert resumed.lease_id is None
        # The claim deadline restarts (it was in the past), so the resumed
        # operation is not failed as unclaimed in the same pass.
        assert report.unavailable == []
        [claimed] = await uow.agent_operations.claim(1, "agent-1")
        assert claimed.id == operation.id

    await _shift(uow, operation.id, lease_expires_at=-1)
    report = await sweep_once(uow)

    assert report.resumed == []
    assert report.lost == [operation.id]
    lost = await uow.agent_operations.get(operation.id)
    assert lost is not None
    assert lost.status == StatusModel.FAILED
    assert lost.error_code == "AGENT_LOST"
    assert lost.attempt == MAX_ATTEMPTS
    assert lost.error == sweeper.AGENT_LOST_AFTER_ATTEMPTS_MESSAGE


# ---------------------------------------------------------------------------
# Unclaimed operations (critique E4)
# ---------------------------------------------------------------------------


async def test_a_pending_operation_past_its_claim_deadline_fails_with_agent_unavailable(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    late = await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments=_update_instance_arguments(parents),
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
    )
    on_time = await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments=_update_instance_arguments(parents),
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
    )
    await _shift(uow, late.id, claim_deadline=-1)

    report = await sweep_once(uow)

    assert report.unavailable == [late.id]
    failed = await uow.agent_operations.get(late.id)
    assert failed is not None
    assert failed.status == StatusModel.FAILED
    assert failed.error_code == "AGENT_UNAVAILABLE"
    assert failed.error == sweeper.AGENT_UNAVAILABLE_MESSAGE
    waiting = await uow.agent_operations.get(on_time.id)
    assert waiting is not None and waiting.status == StatusModel.PENDING


async def test_operations_waiting_five_minutes_without_a_claim_are_reported(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    waiting = await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments=_update_instance_arguments(parents),
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
    )
    report = await sweep_once(uow)
    assert report.pending_without_claim == 0

    # The deadline is 10 minutes after creation: 4 minutes left means 6 waited.
    await _shift(uow, waiting.id, claim_deadline=4 * 60)
    assert NO_CLAIM_WARNING_SECONDS == 5 * 60
    report = await sweep_once(uow)

    assert report.pending_without_claim == 1
    assert report.unavailable == []


# ---------------------------------------------------------------------------
# Reservation repair (critique E1)
# ---------------------------------------------------------------------------


async def test_the_reservation_of_an_ended_holder_is_released(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    await uow.deployment_reservations.acquire(
        parents.deployment_id, HolderKind.TASK, parents.task.id
    )
    await _age_reservation(uow, parents.deployment_id)
    report = await sweep_once(uow)
    assert report.released == []

    # The task ended, but the transaction that ended it did not release.
    await _set_task_status(uow, parents.task.id, TaskStatus.FAILED)
    report = await sweep_once(uow)

    assert report.released == [parents.deployment_id]
    assert await uow.deployment_reservations.get(parents.deployment_id) is None


async def test_a_young_reservation_without_its_holder_is_kept(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    # A request reserved the deployment and creates its task in the next
    # transaction (updateDeployment): the sweeper must not release it yet.
    await uow.deployment_reservations.acquire(
        parents.deployment_id, HolderKind.TASK, parents.other_task.id
    )
    await _set_task_status(uow, parents.other_task.id, TaskStatus.SUCCESS)

    report = await sweep_once(uow)

    assert report.released == []
    assert await uow.deployment_reservations.get(parents.deployment_id) is not None


async def test_the_reservation_is_kept_until_the_last_running_operation_is_lost(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    await uow.deployment_reservations.acquire(
        parents.deployment_id, HolderKind.TASK, parents.task.id
    )
    await _age_reservation(uow, parents.deployment_id)
    # An operation of another task of the deployment still runs.
    operation = await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments=_update_instance_arguments(parents),
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.other_task.id),
    )
    [running] = await uow.agent_operations.claim(1, "agent-0")
    assert running.id == operation.id
    await _set_task_status(uow, parents.task.id, TaskStatus.FAILED)

    report = await sweep_once(uow)
    assert report.released == []

    # The agent is lost: one pass fails the operation and releases the reservation.
    await _shift(uow, operation.id, lease_expires_at=-1)
    report = await sweep_once(uow)

    assert report.lost == [operation.id]
    assert report.released == [parents.deployment_id]


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------


async def test_the_loop_keeps_running_after_a_failed_pass() -> None:
    passes = 0

    @asynccontextmanager
    async def failing_unit_of_work():
        nonlocal passes
        passes += 1
        raise RuntimeError("database down")
        yield  # pragma: no cover

    task = asyncio.create_task(
        sweeper.run_sweeper(failing_unit_of_work, interval=0.01)  # type: ignore[arg-type]
    )
    while passes < 3:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert passes >= 3


# ---------------------------------------------------------------------------
# Holders whose flow run stopped without ending them (review fix, silent H6)
# ---------------------------------------------------------------------------


class _FakeFlowRuns:
    """Answers the sweeper's Prefect questions from fixed data."""

    def __init__(
        self,
        states: dict[UUID, FlowRunState] | None = None,
        unfinished: dict[str, set[str] | None] | None = None,
    ) -> None:
        self._states = states or {}
        self._unfinished = unfinished or {}
        self.asked: list[str] = []

    async def states(self, flow_run_ids: list[UUID]) -> dict[UUID, FlowRunState]:
        self.asked.append("states")
        return {i: self._states[i] for i in flow_run_ids if i in self._states}

    async def unfinished_parameter_values(
        self, action_tag: str, parameter: str
    ) -> set[str] | None:
        self.asked.append(action_tag)
        return self._unfinished.get(action_tag, set())


_LONG_AGO = datetime.now(UTC) - timedelta(seconds=FLOW_RUN_SETTLE_SECONDS + 60)


async def _age_stale(uow: SqlModelUnitOfWork, deployment_id: UUID) -> None:
    await uow.session.exec(
        update(DeploymentReservation)
        .where(col(DeploymentReservation.deployment_id) == deployment_id)
        .values(created_at=db_now_plus(-STALE_HOLDER_MIN_AGE_SECONDS - 5))
    )


async def _running_task_holder(uow: SqlModelUnitOfWork, parents: Parents) -> UUID:
    """The task holds the deployment, runs with a flow run id, and has an open step."""
    flow_run_id = uuid4()
    task = await uow.session.get(TaskModel, parents.task.id)
    assert task is not None
    task.status = TaskStatus.RUNNING
    task.prefect_flow_run_id = flow_run_id
    await uow.session.flush()
    await uow.deployment_reservations.acquire(
        parents.deployment_id, HolderKind.TASK, parents.task.id
    )
    await open_step(
        StepParent.of_task(parents.task.id),
        "hook:upgrade:core",
        "Run the upgrade hook",
        StepKind.HOOK,
        datetime.now(UTC),
        uow=uow,
    )
    await _age_stale(uow, parents.deployment_id)
    await uow.commit()
    return flow_run_id


async def _task_and_step(
    uow: SqlModelUnitOfWork, parents: Parents
) -> tuple[TaskModel, StepStatus]:
    await uow.rollback()
    task = await uow.session.get(TaskModel, parents.task.id, populate_existing=True)
    assert task is not None
    [step] = await uow.steps.list_by_task_ids([parents.task.id])
    return task, step.status


async def test_a_task_whose_flow_run_crashed_fails_and_releases_its_reservation(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    flow_run_id = await _running_task_holder(uow, parents)
    crashed = FlowRunState("CRASHED", "Crashed", "process exited", _LONG_AGO)

    report = await sweep_once(uow, _FakeFlowRuns({flow_run_id: crashed}))

    assert report.stale_holders.tasks == [parents.task.id]
    task, step_status = await _task_and_step(uow, parents)
    assert task.status == TaskStatus.FAILED
    assert task.message is not None and "callback was lost" in task.message
    assert step_status == StepStatus.FAILED
    assert await uow.deployment_reservations.get(parents.deployment_id) is None

    # A second pass changes nothing.
    again = await sweep_once(uow, _FakeFlowRuns({flow_run_id: crashed}))
    assert again.stale_holders.tasks == []


async def test_a_task_whose_flow_run_completed_gets_the_lost_callback_state(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    flow_run_id = await _running_task_holder(uow, parents)
    completed = FlowRunState("COMPLETED", "Completed", None, _LONG_AGO)

    report = await sweep_once(uow, _FakeFlowRuns({flow_run_id: completed}))

    assert report.stale_holders.tasks == [parents.task.id]
    task, _ = await _task_and_step(uow, parents)
    assert task.status == TaskStatus.SUCCESS
    assert task.message == task_callback_lost_message("Completed", None)
    assert await uow.deployment_reservations.get(parents.deployment_id) is None


async def test_a_task_whose_flow_run_no_longer_exists_fails(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    await _running_task_holder(uow, parents)

    report = await sweep_once(uow, _FakeFlowRuns())

    assert report.stale_holders.tasks == [parents.task.id]
    task, _ = await _task_and_step(uow, parents)
    assert (task.status, task.message) == (
        TaskStatus.FAILED,
        TASK_FLOW_RUN_MISSING_MESSAGE,
    )


@pytest.mark.parametrize(
    "state",
    [
        FlowRunState("RUNNING", "Running", None, _LONG_AGO),
        # Ended just now: its callback may still be on its way.
        FlowRunState(
            "CRASHED", "Crashed", None, datetime.now(UTC) + timedelta(hours=1)
        ),
    ],
    ids=["running", "ended-just-now"],
)
async def test_a_task_whose_flow_run_may_still_report_is_left_alone(
    uow: SqlModelUnitOfWork, parents: Parents, state: FlowRunState
) -> None:
    flow_run_id = await _running_task_holder(uow, parents)

    report = await sweep_once(uow, _FakeFlowRuns({flow_run_id: state}))

    assert report.stale_holders.tasks == []
    task, _ = await _task_and_step(uow, parents)
    assert task.status == TaskStatus.RUNNING
    assert await uow.deployment_reservations.get(parents.deployment_id) is not None


async def test_a_holder_with_an_open_operation_or_a_young_reservation_is_not_checked(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    await _running_task_holder(uow, parents)
    await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments=_update_instance_arguments(parents),
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
    )
    flow_runs = _FakeFlowRuns()

    report = await sweep_once(uow, flow_runs)

    assert report.stale_holders.tasks == []
    assert flow_runs.asked == []


async def _backup_holder(uow: SqlModelUnitOfWork, parents: Parents) -> None:
    backup = await uow.session.get(BackupModel, parents.backup_id)
    assert backup is not None
    backup.status = BackupStatus.IN_PROGRESS
    await uow.session.flush()
    await uow.deployment_reservations.acquire(
        parents.deployment_id, HolderKind.BACKUP, parents.backup_id
    )
    await _age_stale(uow, parents.deployment_id)
    await uow.commit()


async def test_a_backup_without_an_unfinished_flow_run_fails(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    await _backup_holder(uow, parents)

    report = await sweep_once(uow, _FakeFlowRuns())

    assert report.stale_holders.backups == [parents.backup_id]
    await uow.rollback()
    backup = await uow.session.get(
        BackupModel, parents.backup_id, populate_existing=True
    )
    assert backup is not None
    assert (backup.status, backup.error_message) == (
        BackupStatus.FAILED,
        BACKUP_FLOW_RUN_ENDED_MESSAGE,
    )
    assert await uow.deployment_reservations.get(parents.deployment_id) is None


@pytest.mark.parametrize("unfinished", [None, "own-id"], ids=["unknown", "running"])
async def test_a_backup_whose_flow_run_may_still_run_is_left_alone(
    uow: SqlModelUnitOfWork, parents: Parents, unfinished: str | None
) -> None:
    await _backup_holder(uow, parents)
    values = None if unfinished is None else {str(parents.backup_id)}
    tag = PrefectAction.EXECUTE_BACKUP.to_tag()

    report = await sweep_once(uow, _FakeFlowRuns(unfinished={tag: values}))

    assert report.stale_holders.backups == []
    assert await uow.deployment_reservations.get(parents.deployment_id) is not None


async def test_a_restore_without_an_unfinished_flow_run_fails_with_its_deployment(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    deployment = await uow.session.get(DeploymentModel, parents.deployment_id)
    assert deployment is not None
    deployment.status = DeploymentState.RESTORING
    await uow.deployment_reservations.acquire(
        parents.deployment_id, HolderKind.RESTORE, parents.restore_id
    )
    await _age_stale(uow, parents.deployment_id)
    await uow.commit()

    report = await sweep_once(uow, _FakeFlowRuns())

    assert report.stale_holders.restores == [parents.restore_id]
    await uow.rollback()
    restore = await uow.session.get(
        RestoreModel, parents.restore_id, populate_existing=True
    )
    assert restore is not None
    assert (restore.status, restore.error_message) == (
        RestoreStatus.FAILED,
        RESTORE_FLOW_RUN_ENDED_MESSAGE,
    )
    deployment = await uow.session.get(
        DeploymentModel, parents.deployment_id, populate_existing=True
    )
    assert deployment is not None and deployment.status == DeploymentState.FAILED
    assert await uow.deployment_reservations.get(parents.deployment_id) is None
