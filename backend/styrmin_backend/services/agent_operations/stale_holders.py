"""End the reservation holders whose Prefect flow run stopped without ending them.

A task, a backup or a restore is ended by its Prefect flow run on the
task-worker: a task by the flow's ``callback`` hook, a backup or a restore by
the flow body. When the task-worker pod dies, or the callback request is lost,
nothing ends the holder, so it stays running and keeps its deployment's
reservation for ever.

On each pass the sweeper calls :func:`end_stale_holders` before it repairs
reservations. It looks only at reservations older than
:data:`STALE_HOLDER_MIN_AGE_SECONDS` whose holder is still pending or running
while no agent operation on the deployment is pending or running, and then
asks Prefect about their flow runs:

- **Task.** The flow run is read by ``task.prefect_flow_run_id``. When it has
  been in a terminal state for at least :data:`FLOW_RUN_SETTLE_SECONDS`, the
  task gets the state its callback would have reported (``Completed`` ends it
  as succeeded, every other terminal state as failed), with a message saying
  the callback was lost. When the flow run no longer exists, the task fails.
  A task without a flow run id is left alone.
- **Backup and restore.** They do not store a flow run id, so the sweeper reads
  the flow runs of ``execute_backup`` and ``execute_restore`` that are not
  finished and fails a holder whose id is the parameter of none of them.

Ending a holder goes through the paths a flow uses, so its open steps fail,
its agent operations end and the reservation is released. A holder that has
ended is no longer listed, so a second pass changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from loguru import logger

from styrmin_backend.db.models import (
    BackupStatus,
    DeploymentReservationHolderKind,
    RestoreStatus,
)
from styrmin_backend.services.backup.service import (
    settle_undispatched_backup,
    settle_undispatched_restore,
)
from styrmin_backend.services.tasks import update_task_state
from styrmin_backend.services.unit_of_work import UnitOfWork

#: Reservations younger than this are left alone: a request creates the holder
#: and then starts its flow run, and the flow run needs time to start.
STALE_HOLDER_MIN_AGE_SECONDS = 300
#: A flow run must have been in its terminal state this long: its last hook
#: (the callback of a task) runs after the state is set.
FLOW_RUN_SETTLE_SECONDS = 120
#: Prefect state types after which a flow run does nothing more.
TERMINAL_FLOW_RUN_STATES = frozenset({"COMPLETED", "FAILED", "CRASHED", "CANCELLED"})
#: Most flow runs read in one request.
FLOW_RUN_PAGE_SIZE = 200

_ACTIVE_BACKUP = frozenset({BackupStatus.PENDING, BackupStatus.IN_PROGRESS})
_ACTIVE_RESTORE = frozenset({RestoreStatus.PENDING, RestoreStatus.IN_PROGRESS})

TASK_FLOW_RUN_MISSING_MESSAGE = (
    "The Prefect flow run of this task no longer exists, so the task cannot "
    "end. The task-worker that ran it probably stopped. Request the change again."
)
BACKUP_FLOW_RUN_ENDED_MESSAGE = (
    "The workflow of this backup stopped without recording its result, for "
    "example because the task-worker that ran it stopped. Create the backup again."
)
RESTORE_FLOW_RUN_ENDED_MESSAGE = (
    "The workflow of this restore stopped without recording its result, for "
    "example because the task-worker that ran it stopped. Start the restore again."
)


def task_callback_lost_message(state_name: str, state_message: str | None) -> str:
    """The message of a task whose flow run ended but whose callback never arrived."""
    detail = f": {state_message}" if state_message else ""
    return (
        f"The Prefect flow run of this task ended in state {state_name}, but the "
        f"server never received that state (the callback was lost){detail}"
    )


@dataclass(frozen=True)
class FlowRunState:
    """The state of a flow run as Prefect reports it."""

    #: The state type, for example ``COMPLETED`` or ``CRASHED``.
    type: str
    #: The state name, for example ``Completed`` or ``Cancelled``.
    name: str
    message: str | None = None
    #: When the flow run entered the state.
    timestamp: datetime | None = None

    @property
    def is_terminal(self) -> bool:
        return self.type.upper() in TERMINAL_FLOW_RUN_STATES


class FlowRunLookup(Protocol):
    """What the sweeper asks Prefect about flow runs."""

    async def states(self, flow_run_ids: list[UUID]) -> dict[UUID, FlowRunState]:
        """The state of each flow run that exists; a missing id is left out."""
        ...

    async def unfinished_parameter_values(
        self, action_tag: str, parameter: str
    ) -> set[str] | None:
        """``parameter`` of every unfinished flow run of the deployment tagged ``action_tag``.

        ``None`` when the answer may be incomplete, so the caller ends nothing.
        """
        ...


class PrefectFlowRunLookup:
    """Reads flow runs from the Prefect API the server is configured with."""

    async def states(self, flow_run_ids: list[UUID]) -> dict[UUID, FlowRunState]:
        from prefect.client.orchestration import get_client  # noqa: PLC0415
        from prefect.client.schemas.filters import (  # noqa: PLC0415
            FlowRunFilter,
            FlowRunFilterId,
        )

        found: dict[UUID, FlowRunState] = {}
        async with get_client() as client:
            runs = await client.read_flow_runs(
                flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=flow_run_ids)),
                limit=len(flow_run_ids),
            )
        for run in runs:
            if run.state is None:
                continue
            found[run.id] = FlowRunState(
                type=run.state.type.value,
                name=run.state.name,
                message=run.state.message,
                timestamp=run.state.timestamp,
            )
        return found

    async def unfinished_parameter_values(
        self, action_tag: str, parameter: str
    ) -> set[str] | None:
        from prefect.client.orchestration import get_client  # noqa: PLC0415
        from prefect.client.schemas.filters import (  # noqa: PLC0415
            DeploymentFilter,
            DeploymentFilterTags,
            FlowRunFilter,
            FlowRunFilterState,
            FlowRunFilterStateType,
        )
        from prefect.client.schemas.objects import StateType  # noqa: PLC0415

        unfinished = [
            state for state in StateType if state.value not in TERMINAL_FLOW_RUN_STATES
        ]
        async with get_client() as client:
            runs = await client.read_flow_runs(
                flow_run_filter=FlowRunFilter(
                    state=FlowRunFilterState(
                        type=FlowRunFilterStateType(any_=unfinished)
                    )
                ),
                deployment_filter=DeploymentFilter(
                    tags=DeploymentFilterTags(all_=[action_tag])
                ),
                limit=FLOW_RUN_PAGE_SIZE,
            )
        if len(runs) >= FLOW_RUN_PAGE_SIZE:
            return None
        return {
            str(run.parameters[parameter])
            for run in runs
            if run.parameters.get(parameter) is not None
        }


@dataclass
class StaleHolderReport:
    """What :func:`end_stale_holders` did, for the sweep report."""

    tasks: list[UUID] = field(default_factory=list)
    backups: list[UUID] = field(default_factory=list)
    restores: list[UUID] = field(default_factory=list)


def _settled(state: FlowRunState, now: datetime) -> bool:
    if not state.is_terminal:
        return False
    if state.timestamp is None:
        return True
    stamp = state.timestamp
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return now - stamp >= timedelta(seconds=FLOW_RUN_SETTLE_SECONDS)


async def _end_tasks(
    uow: UnitOfWork,
    task_ids: list[UUID],
    lookup: FlowRunLookup,
    report: StaleHolderReport,
    now: datetime,
) -> None:
    async with uow:
        tasks = [
            task for task_id in task_ids if (task := await uow.tasks.find(task_id))
        ]
    flow_run_ids = [t.prefect_flow_run_id for t in tasks if t.prefect_flow_run_id]
    if not flow_run_ids:
        return
    states = await lookup.states(flow_run_ids)
    for task in tasks:
        if task.prefect_flow_run_id is None:
            continue
        state = states.get(task.prefect_flow_run_id)
        if state is None:
            state_name, message = "FAILED", TASK_FLOW_RUN_MISSING_MESSAGE
        elif _settled(state, now):
            # The state the callback would have sent; COMPLETED ends the task
            # as succeeded, every other terminal state as failed.
            state_name = "COMPLETED" if state.type.upper() == "COMPLETED" else "FAILED"
            message = task_callback_lost_message(state.name, state.message)
        else:
            continue
        await update_task_state(
            task_id=task.id, state_name=state_name, state_message=message, uow=uow
        )
        report.tasks.append(task.id)
        logger.warning(
            "stale_holder_ended holder_kind=task holder_id={} deployment_id={} "
            "flow_run_id={} flow_run_state={} task_state={}",
            task.id,
            task.deployment_id,
            task.prefect_flow_run_id,
            state.name if state is not None else "missing",
            state_name,
        )


async def end_stale_holders(
    uow: UnitOfWork,
    lookup: FlowRunLookup,
    *,
    now: datetime | None = None,
) -> StaleHolderReport:
    """End each reservation holder whose flow run stopped without ending it.

    Each holder ends in its own transaction. A Prefect error stops the pass
    for the holders not yet handled; the next pass tries again.
    """
    now = now or datetime.now(UTC)
    report = StaleHolderReport()
    async with uow:
        reservations = await uow.deployment_reservations.list_idle_active_holders(
            min_age_seconds=STALE_HOLDER_MIN_AGE_SECONDS
        )
    if not reservations:
        return report
    by_kind: dict[DeploymentReservationHolderKind, list[tuple[UUID, UUID]]] = {}
    for reservation in reservations:
        by_kind.setdefault(reservation.holder_kind, []).append(
            (reservation.holder_id, reservation.deployment_id)
        )

    if task_holders := by_kind.get(DeploymentReservationHolderKind.TASK):
        await _end_tasks(
            uow, [holder for holder, _ in task_holders], lookup, report, now
        )

    from styrmin_backend.workflows.models import PrefectAction  # noqa: PLC0415

    if backup_holders := by_kind.get(DeploymentReservationHolderKind.BACKUP):
        running = await lookup.unfinished_parameter_values(
            PrefectAction.EXECUTE_BACKUP.to_tag(), "backup_id"
        )
        for backup_id, deployment_id in backup_holders:
            if running is None or str(backup_id) in running:
                continue
            backup = await settle_undispatched_backup(
                backup_id, uow, BACKUP_FLOW_RUN_ENDED_MESSAGE, only_if=_ACTIVE_BACKUP
            )
            if backup is not None and backup.status == BackupStatus.FAILED:
                report.backups.append(backup_id)
                logger.warning(
                    "stale_holder_ended holder_kind=backup holder_id={} "
                    "deployment_id={} flow_run_state=not_running",
                    backup_id,
                    deployment_id,
                )

    if restore_holders := by_kind.get(DeploymentReservationHolderKind.RESTORE):
        running = await lookup.unfinished_parameter_values(
            PrefectAction.EXECUTE_RESTORE.to_tag(), "restore_id"
        )
        for restore_id, deployment_id in restore_holders:
            if running is None or str(restore_id) in running:
                continue
            restore = await settle_undispatched_restore(
                restore_id,
                deployment_id,
                uow,
                RESTORE_FLOW_RUN_ENDED_MESSAGE,
                only_if=_ACTIVE_RESTORE,
            )
            if restore is not None and restore.status == RestoreStatus.FAILED:
                report.restores.append(restore_id)
                logger.warning(
                    "stale_holder_ended holder_kind=restore holder_id={} "
                    "deployment_id={} flow_run_state=not_running",
                    restore_id,
                    deployment_id,
                )
    return report
