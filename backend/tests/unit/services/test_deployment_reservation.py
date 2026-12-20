"""One top-level state-changing operation per deployment (FR-022, FR-023, FR-024).

specs/agent-without-prefect, research R4 and critique E1/E10.

- An upgrade and a restore requested on one deployment: the first wins, the
  second gets ``DEPLOYMENT_BUSY`` naming the winner and changes nothing. With
  the fakes, "changes nothing" means that the refusal comes before any write
  and before any flow run starts; on PostgreSQL, two concurrent requests have
  exactly one winner.
- A child task started by a hook step of the holder runs under its
  reservation.
- Read-only requests do not reserve.
- A reservation is kept while a ``PARENT_ENDED`` operation still runs.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import (
    AgentOperation,
    Backup,
    BackupStatus,
    DeploymentReservation,
    DeploymentReservationHolderKind,
)
from styrmin_backend.db.models import AgentOperationStatus as StatusModel
from styrmin_backend.db.models import Task as TaskModel
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import (
    DeploymentState,
    StepParent,
    TaskStatus,
    TaskType,
)
from styrmin_backend.repository.db_clock import db_now_plus
from styrmin_backend.services.agent_operations.sweeper import (
    RESERVATION_REPAIR_MIN_AGE_SECONDS,
    sweep_once,
)
from styrmin_backend.services.backup.service import create_restore
from styrmin_backend.services.deployment import get_deployment
from styrmin_backend.services.exceptions import DeploymentBusyError
from styrmin_backend.services.reservations import acquire_for
from styrmin_backend.services.tasks import get_tasks_by_deployment, update_task_state
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.unit.services.test_update_version_hook_check import (
    MODULE,
    _fake_apply_state,
    _FakePrefectManager,
    _request_upgrade_to_target,
    _seed,
    _Seeded,
    _starting_step,
)
from tests.unit.steps.conftest import (  # noqa: F401 - pytest fixtures
    Parents,
    database_url,
    parents,
    session,
    uow,
)

HolderKind = DeploymentReservationHolderKind


async def _completed_backup(seeded: _Seeded) -> Backup:
    assert seeded.deployment.active_instance is not None
    backup = Backup(
        id=uuid4(),
        name=f"backup-{uuid4()}",
        status=BackupStatus.COMPLETED,
        instance_id=seeded.deployment.active_instance.id,
    )
    await seeded.uow.backups.create(backup)
    return backup


async def _request_restore(seeded: _Seeded, backup: Backup):
    return await create_restore(backup_id=backup.id, uow=seeded.uow)


# ---------------------------------------------------------------------------
# Upgrade and restore on one deployment: one winner, one DEPLOYMENT_BUSY
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@patch(f"{MODULE}.apply_state", new_callable=AsyncMock)
async def test_restore_after_an_upgrade_is_refused_and_changes_nothing(
    mock_apply_state: AsyncMock,
) -> None:
    mock_apply_state.side_effect = _fake_apply_state
    seeded = await _seed(target_actions=[])
    backup = await _completed_backup(seeded)

    upgrade = await _request_upgrade_to_target(seeded, _FakePrefectManager())
    assert upgrade is not None
    status_before = (await seeded.uow.deployments.find(seeded.deployment.id)).status

    with pytest.raises(DeploymentBusyError) as raised:
        await _request_restore(seeded, backup)

    error = raised.value
    assert error.error_code == "DEPLOYMENT_BUSY"
    assert error.holder_kind == "task"
    assert error.holder_id == str(upgrade.id)
    assert str(upgrade.id) in str(error)
    # The loser wrote nothing: no restore row, and the deployment did not flip
    # to RESTORING.
    assert seeded.uow.restores.models == []
    after = await seeded.uow.deployments.find(seeded.deployment.id)
    assert after is not None
    assert after.status == status_before
    assert after.status != DeploymentState.RESTORING
    reservation = await seeded.uow.deployment_reservations.get(seeded.deployment.id)
    assert reservation is not None
    assert reservation.holder_id == upgrade.id


@pytest.mark.asyncio
@patch(f"{MODULE}.apply_state", new_callable=AsyncMock)
async def test_upgrade_after_a_restore_is_refused_and_changes_nothing(
    mock_apply_state: AsyncMock,
) -> None:
    mock_apply_state.side_effect = _fake_apply_state
    seeded = await _seed(target_actions=[])
    backup = await _completed_backup(seeded)
    restore, _ = await _request_restore(seeded, backup)
    before = await seeded.uow.deployments.find(seeded.deployment.id)
    assert before is not None
    version_before = before.application_version
    driver_before = before.application_driver_version_id
    instance_before = before.active_instance.id if before.active_instance else None
    manager = _FakePrefectManager()

    with pytest.raises(DeploymentBusyError) as raised:
        await _request_upgrade_to_target(seeded, manager)

    error = raised.value
    assert error.holder_kind == "restore"
    assert error.holder_id == str(restore.id)
    # No flow run started, no task, and the deployment kept its version,
    # driver version and active instance.
    mock_apply_state.assert_not_called()
    assert manager.lookups == []
    assert seeded.uow.tasks.models == []
    after = await seeded.uow.deployments.find(seeded.deployment.id)
    assert after is not None
    assert after.application_version == version_before
    assert after.application_driver_version_id == driver_before
    assert after.active_instance is not None
    assert after.active_instance.id == instance_before


@pytest.mark.asyncio
@patch(f"{MODULE}.apply_state", new_callable=AsyncMock)
async def test_the_reservation_is_released_when_the_holder_ends(
    mock_apply_state: AsyncMock,
) -> None:
    mock_apply_state.side_effect = _fake_apply_state
    seeded = await _seed(target_actions=[])
    backup = await _completed_backup(seeded)
    upgrade = await _request_upgrade_to_target(seeded, _FakePrefectManager())
    assert upgrade is not None

    await update_task_state(upgrade.id, "COMPLETED", None, seeded.uow)

    assert await seeded.uow.deployment_reservations.get(seeded.deployment.id) is None
    restore, _ = await _request_restore(seeded, backup)
    reservation = await seeded.uow.deployment_reservations.get(seeded.deployment.id)
    assert reservation is not None
    assert reservation.holder_id == restore.id


async def test_concurrent_upgrade_and_restore_have_exactly_one_winner(
    database_url: str,  # noqa: F811
    uow: SqlModelUnitOfWork,  # noqa: F811
    parents: Parents,  # noqa: F811
) -> None:
    """Two transactions, an upgrade task and a restore, reserve one deployment at once."""
    if not database_url.startswith("postgresql"):
        pytest.skip("concurrent transactions need PostgreSQL")
    await uow.commit()
    upgrade_id = uuid4()
    restore_id = uuid4()

    engine = create_async_engine(database_url)
    try:
        async with (
            AsyncSession(engine, expire_on_commit=False) as upgrade_session,
            AsyncSession(engine, expire_on_commit=False) as restore_session,
        ):

            async def reserve(
                session: AsyncSession, kind: HolderKind, holder_id
            ) -> DeploymentBusyError | None:
                async with SqlModelUnitOfWork(session) as request:
                    try:
                        await acquire_for(
                            kind, holder_id, parents.deployment_id, request
                        )
                        # Hold the row lock long enough for the other insert to wait.
                        await asyncio.sleep(0.2)
                        await request.commit()
                    except DeploymentBusyError as busy:
                        await request.rollback()
                        return busy
                return None

            outcomes = await asyncio.gather(
                reserve(upgrade_session, HolderKind.TASK, upgrade_id),
                reserve(restore_session, HolderKind.RESTORE, restore_id),
            )
    finally:
        await engine.dispose()

    refusals = [outcome for outcome in outcomes if outcome is not None]
    assert len(refusals) == 1
    winner_id = restore_id if refusals[0].holder_id == str(restore_id) else upgrade_id
    assert refusals[0].holder_id == str(winner_id)
    reservation = await uow.deployment_reservations.get(parents.deployment_id)
    assert reservation is not None
    assert reservation.holder_id == winner_id


# ---------------------------------------------------------------------------
# Child tasks run under the holder's reservation (FR-023)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@patch(f"{MODULE}.apply_state", new_callable=AsyncMock)
async def test_a_child_task_started_by_a_step_of_the_holder_passes(
    mock_apply_state: AsyncMock,
) -> None:
    mock_apply_state.side_effect = _fake_apply_state
    seeded = await _seed(target_actions=[])
    step = await _starting_step(seeded)
    assert step.task_id is not None
    # The earlier upgrade task, whose hook step runs, holds the reservation.
    await acquire_for(HolderKind.TASK, step.task_id, seeded.deployment.id, seeded.uow)

    child = await _request_upgrade_to_target(
        seeded, _FakePrefectManager(), started_by_step_id=step.id
    )

    assert child is not None
    assert child.started_by_step_id == step.id
    reservation = await seeded.uow.deployment_reservations.get(seeded.deployment.id)
    assert reservation is not None
    assert reservation.holder_id == step.task_id


@pytest.mark.asyncio
@patch(f"{MODULE}.apply_state", new_callable=AsyncMock)
async def test_a_task_started_by_a_step_of_another_task_is_refused(
    mock_apply_state: AsyncMock,
) -> None:
    mock_apply_state.side_effect = _fake_apply_state
    seeded = await _seed(target_actions=[])
    step = await _starting_step(seeded)
    backup = await _completed_backup(seeded)
    # A restore, not the step's task, holds the deployment.
    restore, _ = await _request_restore(seeded, backup)

    with pytest.raises(DeploymentBusyError) as raised:
        await _request_upgrade_to_target(
            seeded, _FakePrefectManager(), started_by_step_id=step.id
        )

    assert raised.value.holder_id == str(restore.id)


# ---------------------------------------------------------------------------
# Read-only requests do not reserve
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@patch(f"{MODULE}.apply_state", new_callable=AsyncMock)
async def test_read_only_requests_are_unaffected_by_a_reservation(
    mock_apply_state: AsyncMock,
) -> None:
    mock_apply_state.side_effect = _fake_apply_state
    seeded = await _seed(target_actions=[])
    upgrade = await _request_upgrade_to_target(seeded, _FakePrefectManager())
    assert upgrade is not None
    reservations_before = dict(seeded.uow.deployment_reservations.reservations)

    deployment = await get_deployment(seeded.deployment.id, seeded.uow)
    tasks = await get_tasks_by_deployment(seeded.deployment.id, seeded.uow)

    assert deployment.id == seeded.deployment.id
    assert [task.id for task in tasks] == [upgrade.id]
    assert seeded.uow.deployment_reservations.reservations == reservations_before


# ---------------------------------------------------------------------------
# A PARENT_ENDED operation keeps the reservation until it stops (critique E10)
# ---------------------------------------------------------------------------


async def test_reservation_is_kept_while_a_parent_ended_operation_still_runs(
    uow: SqlModelUnitOfWork,  # noqa: F811
    parents: Parents,  # noqa: F811
) -> None:
    await acquire_for(HolderKind.TASK, parents.task.id, parents.deployment_id, uow)
    operation = await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments={"instance_id": str(parents.instance_id)},
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
    )
    [running] = await uow.agent_operations.claim(1, "agent-0")
    assert running.id == operation.id
    await uow.commit()

    # The waiting flow died: the task fails, which fails its operation with
    # PARENT_ENDED in the same transaction.
    await update_task_state(parents.task.id, "FAILED", "worker died", uow)

    failed = await uow.agent_operations.get(operation.id)
    assert failed is not None
    assert failed.status == StatusModel.FAILED
    assert failed.error_code == "PARENT_ENDED"
    assert failed.lease_id is None
    task = await uow.session.get(TaskModel, parents.task.id)
    assert task is not None and task.status == TaskStatus.FAILED
    # The agent may still run it until its lease would have expired, so the
    # deployment stays reserved and a new request is refused.
    reservation = await uow.deployment_reservations.get(parents.deployment_id)
    assert reservation is not None and reservation.holder_id == parents.task.id
    with pytest.raises(DeploymentBusyError):
        await acquire_for(
            HolderKind.RESTORE, parents.restore_id, parents.deployment_id, uow
        )

    # Once the former lease has expired, the sweeper releases the reservation.
    await uow.session.exec(
        update(AgentOperation)
        .where(col(AgentOperation.id) == operation.id)
        .values(lease_expires_at=db_now_plus(-1))
    )
    await uow.session.exec(
        update(DeploymentReservation)
        .where(col(DeploymentReservation.deployment_id) == parents.deployment_id)
        .values(created_at=db_now_plus(-RESERVATION_REPAIR_MIN_AGE_SECONDS - 5))
    )
    report = await sweep_once(uow)

    assert report.released == [parents.deployment_id]
    assert await uow.deployment_reservations.get(parents.deployment_id) is None


async def test_reservation_is_kept_while_an_operation_of_a_child_still_runs(
    uow: SqlModelUnitOfWork,  # noqa: F811
    parents: Parents,  # noqa: F811
) -> None:
    """The holder ends while an operation that is not its own still runs on the deployment.

    ``PARENT_ENDED`` fails only the holder's operations; the agent keeps
    running the other one until its lease expires, and the reservation stays
    until then (critique E1).
    """
    await acquire_for(HolderKind.TASK, parents.task.id, parents.deployment_id, uow)
    await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments={"instance_id": str(parents.instance_id)},
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.other_task.id),
    )
    [running] = await uow.agent_operations.claim(1, "agent-0")
    await uow.commit()

    await update_task_state(parents.task.id, "FAILED", "worker died", uow)

    reservation = await uow.deployment_reservations.get(parents.deployment_id)
    assert reservation is not None
    assert reservation.holder_id == parents.task.id
    with pytest.raises(DeploymentBusyError) as raised:
        await acquire_for(
            HolderKind.RESTORE, parents.restore_id, parents.deployment_id, uow
        )
    assert raised.value.holder_id == str(parents.task.id)
    assert raised.value.work == TaskType.UPGRADE_INSTANCE.value

    # The agent stops the operation: the reservation is releasable.
    assert running.lease_id is not None
    await uow.agent_operations.complete(running.id, running.lease_id, succeeded=False)
    assert await uow.deployment_reservations.release_if_settled(parents.deployment_id)
