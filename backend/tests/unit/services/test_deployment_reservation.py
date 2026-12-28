"""One top-level state-changing operation per deployment (FR-022, FR-023, FR-024).

specs/agent-without-prefect, research R4 and critique E1/E10.

- An upgrade and a restore requested on one deployment: the first wins, the
  second gets ``DEPLOYMENT_BUSY`` naming the winner and changes nothing. With
  the fakes, "changes nothing" means that the refusal comes before any write
  and before any workflow starts.
- A child task started by a hook step of the holder runs under its
  reservation.
- Read-only requests do not reserve.

On PostgreSQL: ``tests/integration/agent_operations/test_concurrent_reservations.py``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from styrmin_backend.db.models import (
    Backup,
    BackupStatus,
    DeploymentReservationHolderKind,
)
from styrmin_backend.domain.models import (
    DeploymentState,
)
from styrmin_backend.services.backup.service import create_restore
from styrmin_backend.services.deployment import get_deployment
from styrmin_backend.services.exceptions import DeploymentBusyError
from styrmin_backend.services.reservations import acquire_for
from styrmin_backend.services.tasks import get_tasks_by_deployment, update_task_state
from tests.unit.services.test_update_deployment_version_request import (
    MODULE,
    _fake_apply_state,
    _request_upgrade_to_target,
    _seed,
    _Seeded,
    _starting_step,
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

    upgrade = await _request_upgrade_to_target(seeded)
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
    with pytest.raises(DeploymentBusyError) as raised:
        await _request_upgrade_to_target(seeded)

    error = raised.value
    assert error.holder_kind == "restore"
    assert error.holder_id == str(restore.id)
    # No flow run started, no task, and the deployment kept its version,
    # driver version and active instance.
    mock_apply_state.assert_not_called()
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
    upgrade = await _request_upgrade_to_target(seeded)
    assert upgrade is not None

    await update_task_state(upgrade.id, "COMPLETED", None, seeded.uow)

    assert await seeded.uow.deployment_reservations.get(seeded.deployment.id) is None
    restore, _ = await _request_restore(seeded, backup)
    reservation = await seeded.uow.deployment_reservations.get(seeded.deployment.id)
    assert reservation is not None
    assert reservation.holder_id == restore.id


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

    child = await _request_upgrade_to_target(seeded, started_by_step_id=step.id)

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
        await _request_upgrade_to_target(seeded, started_by_step_id=step.id)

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
    upgrade = await _request_upgrade_to_target(seeded)
    assert upgrade is not None
    reservations_before = dict(seeded.uow.deployment_reservations.reservations)

    deployment = await get_deployment(seeded.deployment.id, seeded.uow)
    tasks = await get_tasks_by_deployment(seeded.deployment.id, seeded.uow)

    assert deployment.id == seeded.deployment.id
    assert [task.id for task in tasks] == [upgrade.id]
    assert seeded.uow.deployment_reservations.reservations == reservations_before
