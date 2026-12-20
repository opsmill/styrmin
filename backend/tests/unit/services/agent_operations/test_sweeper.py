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
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import update
from sqlmodel import col

from styrmin_backend.db.models import (
    AgentOperation,
    DeploymentReservation,
    DeploymentReservationHolderKind,
)
from styrmin_backend.db.models import AgentOperationStatus as StatusModel
from styrmin_backend.db.models import Task as TaskModel
from styrmin_backend.db.models import TaskStatus
from styrmin_backend.domain.agent_operations import MAX_ATTEMPTS, AgentOperationKind
from styrmin_backend.domain.models import StepParent
from styrmin_backend.repository.agent_operation import LEASE_SECONDS
from styrmin_backend.repository.db_clock import db_now_plus
from styrmin_backend.services.agent_operations import sweeper
from styrmin_backend.services.agent_operations.sweeper import (
    NO_CLAIM_WARNING_SECONDS,
    RESERVATION_REPAIR_MIN_AGE_SECONDS,
    SWEEP_INTERVAL_SECONDS,
    sweep_once,
)
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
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
