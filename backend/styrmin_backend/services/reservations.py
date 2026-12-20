"""Deployment reservations: one top-level state-changing operation per deployment.

specs/agent-without-prefect, research R4 and critique E1.

- A request that changes a deployment calls :func:`acquire_for` in the
  transaction that creates its holder (a task, a backup or a restore), before
  anything else is written or started. A second request on the same deployment
  gets ``DeploymentBusyError`` and its transaction rolls back, so it changes
  nothing (FR-022, FR-024).
- A child task, started by a hook step of the task that holds the reservation,
  runs under that reservation and does not reserve (:func:`is_child_of_holder`,
  FR-023).
- When a holder reaches a terminal state, :func:`end_holder` fails the
  holder's agent operations that are not finished with ``PARENT_ENDED`` and
  releases the reservation once no agent operation on the deployment still
  runs. The sweeper releases the ones that stay
  (:mod:`styrmin_backend.services.agent_operations.sweeper`).

Read-only requests never call this module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from loguru import logger

from styrmin_backend.db.models import DeploymentReservationHolderKind
from styrmin_backend.domain.agent_operations import AgentOperationErrorCode
from styrmin_backend.services.exceptions import DeploymentBusyError

if TYPE_CHECKING:
    from styrmin_backend.domain.models import StepParent
    from styrmin_backend.services.unit_of_work import UnitOfWork

HolderKind = DeploymentReservationHolderKind

#: Most started-by links followed from a child task to the task that holds the reservation.
MAX_CHILD_DEPTH = 16


async def acquire_for(
    holder_kind: HolderKind, holder_id: UUID, deployment_id: UUID, uow: UnitOfWork
) -> None:
    """Reserve ``deployment_id`` for the holder, in the caller's transaction.

    Raises:
        DeploymentBusyError: Another holder has the deployment. The message
            names that holder and its type of work (critique P4).
    """
    try:
        await uow.deployment_reservations.acquire(deployment_id, holder_kind, holder_id)
    except DeploymentBusyError as error:
        logger.info(
            "deployment_reservation_conflict deployment_id={} holder_kind={} "
            "holder_id={} blocking_kind={} blocking_id={} blocking_work={}",
            deployment_id,
            holder_kind.value,
            holder_id,
            error.holder_kind,
            error.holder_id,
            error.work,
        )
        raise
    logger.info(
        "deployment_reserved deployment_id={} holder_kind={} holder_id={}",
        deployment_id,
        holder_kind.value,
        holder_id,
    )


async def is_child_of_holder(
    started_by_step_id: UUID | None, deployment_id: UUID, uow: UnitOfWork
) -> bool:
    """Whether a task started by ``started_by_step_id`` runs under the deployment's reservation.

    True when the step belongs to the task that holds the reservation of
    ``deployment_id``, directly or through a chain of child tasks. The caller
    has already checked the step with ``check_starting_step``.
    """
    if started_by_step_id is None:
        return False
    reservation = await uow.deployment_reservations.get(deployment_id)
    if reservation is None or reservation.holder_kind != HolderKind.TASK:
        return False
    step_id: UUID | None = started_by_step_id
    for _ in range(MAX_CHILD_DEPTH):
        if step_id is None:
            return False
        step = await uow.steps.get(step_id)
        if step is None or step.task_id is None:
            return False
        if step.task_id == reservation.holder_id:
            return True
        task = await uow.tasks.find(step.task_id)
        if task is None or task.deployment_id != deployment_id:
            return False
        step_id = task.started_by_step_id
    return False


async def release(deployment_id: UUID, uow: UnitOfWork) -> bool:
    """Release the deployment's reservation when it is settled; ``True`` when released.

    Settled means the holder is not pending or running (or does not exist)
    and no agent operation on the deployment is running.
    """
    await uow.session.flush()
    released = await uow.deployment_reservations.release_if_settled(deployment_id)
    if released:
        logger.info("deployment_reservation_released deployment_id={}", deployment_id)
    return released


async def end_holder(
    parent: StepParent,
    uow: UnitOfWork,
    *,
    deployment_id: UUID | None = None,
    message: str | None = None,
) -> None:
    """Run the rules for a task, backup or restore that reached a terminal state.

    In the caller's unit of work (critique E1):

    1. Fail its agent operations that are still pending or running with
       ``PARENT_ENDED``. Their leases are cleared, so the agent stops them.
    2. Release the deployment's reservation when it is settled. An operation
       that the agent still runs keeps the reservation until its lease
       expires and the sweeper fails it.

    ``deployment_id`` is the deployment the holder acts on. Without it, the
    deployment is the one the holder has reserved, if any.
    """
    failed = await uow.agent_operations.fail_non_terminal_for_parent(
        parent, AgentOperationErrorCode.PARENT_ENDED.value, message
    )
    for operation in failed:
        logger.info(
            "agent_operation_parent_ended operation_id={} kind={} deployment_id={}",
            operation.id,
            operation.kind.value,
            operation.deployment_id,
        )
    if deployment_id is None:
        holder_id = parent.task_id or parent.backup_id or parent.restore_id
        assert holder_id is not None
        reservation = await uow.deployment_reservations.get_by_holder(holder_id)
        if reservation is None:
            return
        deployment_id = reservation.deployment_id
    await release(deployment_id, uow)
