"""The lease sweeper: expired leases, unclaimed operations and reservation repair.

specs/agent-without-prefect, research R3, R4 and R5; critique E1, E4 and E11.

Every API server process runs :func:`run_sweeper` from its lifespan. Each pass
(:func:`sweep_once`) does, in one transaction:

1. **Expired leases.** A ``running`` operation whose lease has expired goes
   back to ``pending`` with ``attempt + 1`` when its kind resumes and it has
   attempts left; otherwise it fails with ``AGENT_LOST``.
2. **Unclaimed operations.** A ``pending`` operation past its claim deadline
   fails with ``AGENT_UNAVAILABLE``.
3. **Reservation repair.** A reservation whose holder has ended and whose
   deployment has no running operation is released.
4. **No agent.** When operations have waited at least 5 minutes with no
   claim, it logs a warning with the time of the last claim.

The row queries use ``SKIP LOCKED``, so several server replicas sweep at the
same time without handling one row twice.

Detection time (SC-007): an agent that stops just after a renewal leaves a
lease that expires ``LEASE_SECONDS`` later; the next pass starts at most
``SWEEP_INTERVAL_SECONDS`` after that.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from uuid import UUID

from loguru import logger

from styrmin_backend.db.models import AgentOperationRecovery
from styrmin_backend.domain.agent_operations import (
    MAX_ATTEMPTS,
    AgentOperationErrorCode,
)
from styrmin_backend.services.agent_operations.dispatch import UnitOfWorkFactory
from styrmin_backend.services.unit_of_work import UnitOfWork, get_unit_of_work

#: Seconds between two passes.
SWEEP_INTERVAL_SECONDS = 10
#: A pass warns when operations have waited this long with no claim (critique E11).
NO_CLAIM_WARNING_SECONDS = 300
#: The sweeper leaves younger reservations alone: a request may reserve a
#: deployment and create the holder in a later transaction.
RESERVATION_REPAIR_MIN_AGE_SECONDS = 60

AGENT_LOST_MESSAGE = (
    "The agent stopped renewing the lease of this operation, so the server "
    "considers the agent lost."
)
AGENT_LOST_AFTER_ATTEMPTS_MESSAGE = (
    f"The agent was lost {MAX_ATTEMPTS} times while running this operation; "
    "it is not resumed again."
)
AGENT_UNAVAILABLE_MESSAGE = (
    "No agent claimed this operation before its claim deadline. Check that the "
    "agent is installed and running, that its token is valid, and that its "
    "version matches the server."
)


@dataclass
class SweepReport:
    """What one pass did, for logs and tests."""

    resumed: list[UUID] = field(default_factory=list)
    lost: list[UUID] = field(default_factory=list)
    unavailable: list[UUID] = field(default_factory=list)
    released: list[UUID] = field(default_factory=list)
    pending_without_claim: int = 0


async def _handle_expired_leases(uow: UnitOfWork, report: SweepReport) -> None:
    for operation in await uow.agent_operations.list_expired():
        attempt = operation.attempt
        if await uow.agent_operations.requeue_for_resume(operation):
            report.resumed.append(operation.id)
            logger.warning(
                "agent_operation_lease_expired operation_id={} kind={} "
                "deployment_id={} decision=resume attempt={}",
                operation.id,
                operation.kind.value,
                operation.deployment_id,
                operation.attempt,
            )
            continue
        resumable = operation.recovery == AgentOperationRecovery.RESUME
        await uow.agent_operations.fail(
            operation,
            AgentOperationErrorCode.AGENT_LOST.value,
            AGENT_LOST_AFTER_ATTEMPTS_MESSAGE if resumable else AGENT_LOST_MESSAGE,
        )
        report.lost.append(operation.id)
        logger.warning(
            "agent_operation_lease_expired operation_id={} kind={} "
            "deployment_id={} decision=fail error_code={} attempt={}",
            operation.id,
            operation.kind.value,
            operation.deployment_id,
            AgentOperationErrorCode.AGENT_LOST.value,
            attempt,
        )


async def _handle_unclaimed(uow: UnitOfWork, report: SweepReport) -> None:
    for operation in await uow.agent_operations.list_unclaimed_past_deadline():
        await uow.agent_operations.fail(
            operation,
            AgentOperationErrorCode.AGENT_UNAVAILABLE.value,
            AGENT_UNAVAILABLE_MESSAGE,
        )
        report.unavailable.append(operation.id)
        logger.warning(
            "agent_operation_unclaimed operation_id={} kind={} deployment_id={} "
            "error_code={}",
            operation.id,
            operation.kind.value,
            operation.deployment_id,
            AgentOperationErrorCode.AGENT_UNAVAILABLE.value,
        )


async def _repair_reservations(uow: UnitOfWork, report: SweepReport) -> None:
    await uow.session.flush()
    releasable = await uow.deployment_reservations.list_releasable(
        min_age_seconds=RESERVATION_REPAIR_MIN_AGE_SECONDS
    )
    for deployment_id in releasable:
        if await uow.deployment_reservations.release_if_settled(deployment_id):
            report.released.append(deployment_id)
            logger.info(
                "deployment_reservation_released deployment_id={} by=sweeper",
                deployment_id,
            )


async def _warn_when_no_agent_claims(uow: UnitOfWork, report: SweepReport) -> None:
    waiting = await uow.agent_operations.count_pending_unclaimed_for(
        NO_CLAIM_WARNING_SECONDS
    )
    report.pending_without_claim = waiting
    if waiting:
        last_claim = await uow.agent_operations.last_claimed_at()
        logger.warning(
            "agent_operations_waiting_for_agent pending={} waiting_seconds_at_least={} "
            "last_claim_at={}",
            waiting,
            NO_CLAIM_WARNING_SECONDS,
            last_claim.isoformat() if last_claim is not None else "never",
        )


async def sweep_once(uow: UnitOfWork) -> SweepReport:
    """Run one pass in ``uow`` and commit it."""
    report = SweepReport()
    async with uow:
        await _handle_expired_leases(uow, report)
        await _handle_unclaimed(uow, report)
        # After the two steps above: an operation they failed no longer keeps
        # a reservation.
        await _repair_reservations(uow, report)
        await _warn_when_no_agent_claims(uow, report)
        await uow.commit()
    return report


async def run_sweeper(
    unit_of_work: UnitOfWorkFactory = get_unit_of_work,
    interval: float = SWEEP_INTERVAL_SECONDS,
) -> None:
    """Run :func:`sweep_once` every ``interval`` seconds until cancelled.

    A failed pass is logged and the next one runs on schedule.
    """
    logger.info("agent_operation_sweeper_started interval_seconds={}", interval)
    while True:
        try:
            async with unit_of_work() as uow:
                await sweep_once(uow)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the next pass must still run
            logger.exception("agent_operation_sweep_failed")
        await asyncio.sleep(interval)
