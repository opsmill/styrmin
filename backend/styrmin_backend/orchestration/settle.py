"""End what a workflow left open when it was cancelled or lost, and repair orphaned work.

A workflow that ends by itself writes the result of its task, backup or restore
and releases the deployment. A workflow that a user cancelled, or whose server
was lost too many times, cannot do that. Stafett then publishes
``stafett.run.cancelled`` or ``stafett.run.failed``, and
:func:`settle_ended_run` does it instead.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from uuid import UUID

from loguru import logger
from stafett import Run, RunState, RunTree

from styrmin_backend.db.models import (
    BackupStatus,
    DeploymentReservation,
    DeploymentReservationHolderKind,
    RestoreStatus,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.orchestration.tasks import Workflow, tasks
from styrmin_backend.services.backup.service import (
    settle_undispatched_backup,
    settle_undispatched_restore,
)
from styrmin_backend.services.reservations import release
from styrmin_backend.services.steps.internal_flows import fail_open_steps
from styrmin_backend.services.tasks import TERMINAL_TASK_STATUSES, update_task_state
from styrmin_backend.services.unit_of_work import get_unit_of_work

#: Seconds that a cancelled run has to end. The lease of a lost agent ends earlier.
CANCEL_WAIT_SECONDS = 300
#: The repair leaves younger reservations alone: a request can reserve a
#: deployment and create the holder, or its run, in a later transaction.
REPAIR_MIN_AGE_SECONDS = 60

ORPHAN_MESSAGE = (
    "The work was recorded, but no workflow executes it. Request the change again."
)

_ACTIVE_BACKUP = frozenset({BackupStatus.PENDING, BackupStatus.IN_PROGRESS})
_ACTIVE_RESTORE = frozenset({RestoreStatus.PENDING, RestoreStatus.IN_PROGRESS})


async def _fail_task(task_id: UUID, message: str) -> None:
    async with get_unit_of_work() as uow:
        task = await uow.tasks.find(task_id)
        if task is None or task.status in TERMINAL_TASK_STATUSES:
            return
        await update_task_state(
            task_id=task_id, state_name="FAILED", state_message=message, uow=uow
        )
    logger.warning("task_settled task_id={} error={}", task_id, message)


async def _fail_backup(backup_id: UUID, message: str) -> None:
    async with get_unit_of_work() as uow:
        await settle_undispatched_backup(
            backup_id, uow, error=message, only_if=_ACTIVE_BACKUP
        )
    await fail_open_steps(StepParent.of_backup(backup_id), message)


async def _fail_restore(restore_id: UUID, deployment_id: UUID, message: str) -> None:
    async with get_unit_of_work() as uow:
        await settle_undispatched_restore(
            restore_id, deployment_id, uow, error=message, only_if=_ACTIVE_RESTORE
        )
    await fail_open_steps(StepParent.of_restore(restore_id), message)


def _end_message(run: Run) -> str:
    if run.state is RunState.CANCELLED:
        return "The run was cancelled"
    if run.failure_reason == "worker_lost":
        return "The server stopped too many times while it executed the run"
    if run.error is None:
        return "The run failed"
    return f"{run.error.type}: {run.error.message}"


def _descendants(tree: RunTree) -> Iterator[Run]:
    for child in tree.children:
        yield child.run
        yield from _descendants(child)


async def _stop_descendants(run_id: str) -> None:
    """Cancel the runs that the ended run started, and wait until they stopped.

    The agent stops a cancelled operation at its next report, or the operation
    ends with its lease. The deployment stays reserved until then.
    """
    open_runs = [
        run
        for run in _descendants(await tasks.get_tree(run_id))
        if not run.state.finished
    ]
    for run in open_runs:
        await tasks.cancel(run.id)
    for run in open_runs:
        try:
            await tasks.wait(run.id, CANCEL_WAIT_SECONDS)
        except TimeoutError:
            logger.error("Run {} ({}) did not stop when cancelled", run.id, run.task)


async def _release(deployment_id: UUID) -> None:
    async with get_unit_of_work() as uow:
        await release(deployment_id, uow)
        await uow.commit()


async def settle_ended_run(run_id: str) -> None:
    """Fail the record of an ended workflow, stop its children and release the deployment.

    A record that already ended keeps its result, so repeating it changes nothing.
    """
    run = await tasks.get_run(run_id)
    message = _end_message(run)
    deployment_id = UUID(run.inputs["deployment_id"])
    match Workflow(run.task):
        case Workflow.APPLY_STATE | Workflow.RUN_JOB:
            await _fail_task(UUID(run.inputs["task_id"]), message)
        case Workflow.EXECUTE_BACKUP:
            await _fail_backup(UUID(run.inputs["backup_id"]), message)
        case Workflow.EXECUTE_RESTORE:
            await _fail_restore(UUID(run.inputs["restore_id"]), deployment_id, message)
    await _stop_descendants(run_id)
    await _release(deployment_id)


async def _fail_holder(reservation: DeploymentReservation) -> None:
    holder_id = reservation.holder_id
    match reservation.holder_kind:
        case DeploymentReservationHolderKind.TASK:
            await _fail_task(holder_id, ORPHAN_MESSAGE)
        case DeploymentReservationHolderKind.BACKUP:
            await _fail_backup(holder_id, ORPHAN_MESSAGE)
        case DeploymentReservationHolderKind.RESTORE:
            await _fail_restore(holder_id, reservation.deployment_id, ORPHAN_MESSAGE)


async def repair_orphaned_work() -> None:
    """End each holder that no run executes, then release the settled reservations."""
    async with get_unit_of_work() as uow:
        orphans = await uow.deployment_reservations.list_holders_without_run(
            REPAIR_MIN_AGE_SECONDS
        )
    for reservation in orphans:
        logger.warning(
            "orphaned_holder deployment_id={} holder_kind={} holder_id={}",
            reservation.deployment_id,
            reservation.holder_kind.value,
            reservation.holder_id,
        )
        try:
            await _fail_holder(reservation)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the other holders must still be repaired
            logger.exception("Could not end holder {}", reservation.holder_id)
    async with get_unit_of_work() as uow:
        inactive = await uow.deployment_reservations.list_inactive(
            REPAIR_MIN_AGE_SECONDS
        )
    for deployment_id in inactive:
        await _release(deployment_id)
