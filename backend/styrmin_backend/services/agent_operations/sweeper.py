"""The lease sweeper: expired leases, unclaimed operations and reservation repair.

specs/agent-without-prefect, research R3, R4 and R5; critique E1, E4 and E11.

Every API server process runs :func:`run_sweeper` from its lifespan. Each pass
(:func:`sweep_once`) first ends the reservation holders whose Prefect flow run
stopped without ending them (:mod:`.stale_holders`), each in its own
transaction, then does, in one transaction:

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

:func:`run_sweeper` also refreshes the session of the ``styrmin-agent`` user
every :data:`AGENT_SESSION_REFRESH_SECONDS`, so the agent token does not
expire through the idle or absolute session limits while
``STYRMIN_AGENT_TOKEN`` is unchanged.

Detection time (SC-007): an agent that stops just after a renewal leaves a
lease that expires ``LEASE_SECONDS`` later; the next pass starts at most
``SWEEP_INTERVAL_SECONDS`` after that.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import UUID

from loguru import logger

from styrmin_backend.db.models import AgentOperationRecovery
from styrmin_backend.domain.agent_operations import (
    MAX_ATTEMPTS,
    AgentOperationErrorCode,
)
from styrmin_backend.services.agent_operations.dispatch import UnitOfWorkFactory
from styrmin_backend.services.agent_operations.stale_holders import (
    FlowRunLookup,
    PrefectFlowRunLookup,
    StaleHolderReport,
    end_stale_holders,
)
from styrmin_backend.services.auth.bootstrap import ensure_agent_token_from_settings
from styrmin_backend.services.unit_of_work import UnitOfWork, get_unit_of_work

#: Seconds between two passes.
SWEEP_INTERVAL_SECONDS = 10
#: A pass warns when operations have waited this long with no claim (critique E11).
NO_CLAIM_WARNING_SECONDS = 300
#: The sweeper leaves younger reservations alone: a request may reserve a
#: deployment and create the holder in a later transaction.
RESERVATION_REPAIR_MIN_AGE_SECONDS = 60
#: The sweeper refreshes the agent's session this often, well within the
#: 7-day idle limit of a session.
AGENT_SESSION_REFRESH_SECONDS = 3600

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
    stale_holders: StaleHolderReport = field(default_factory=StaleHolderReport)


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


async def _end_stale_holders(
    uow: UnitOfWork, report: SweepReport, flow_runs: FlowRunLookup
) -> None:
    try:
        report.stale_holders = await end_stale_holders(uow, flow_runs)
    except Exception:  # noqa: BLE001 — the rest of the pass must still run
        logger.exception("stale_holder_check_failed")


async def sweep_once(
    uow: UnitOfWork, flow_runs: FlowRunLookup | None = None
) -> SweepReport:
    """Run one pass in ``uow`` and commit it.

    ``flow_runs`` reads flow run states from Prefect; tests pass a fake.
    """
    report = SweepReport()
    # Before the reservation repair: a holder that this step ends releases
    # its reservation in the same pass.
    await _end_stale_holders(uow, report, flow_runs or PrefectFlowRunLookup())
    async with uow:
        await _handle_expired_leases(uow, report)
        await _handle_unclaimed(uow, report)
        # After the two steps above: an operation they failed no longer keeps
        # a reservation.
        await _repair_reservations(uow, report)
        await _warn_when_no_agent_claims(uow, report)
        await uow.commit()
    return report


async def _refresh_agent_session_when_due(
    refresh: Callable[[], Awaitable[None]],
    last_refresh: float | None,
    clock: Callable[[], float],
    every: float,
) -> float | None:
    """Call ``refresh`` when ``every`` seconds have passed; returns the time of the last refresh."""
    now = clock()
    if last_refresh is not None and now - last_refresh < every:
        return last_refresh
    try:
        await refresh()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — tried again on the next pass
        logger.exception("agent_session_refresh_failed")
        return last_refresh
    return now


async def run_sweeper(
    unit_of_work: UnitOfWorkFactory = get_unit_of_work,
    interval: float = SWEEP_INTERVAL_SECONDS,
    *,
    refresh_agent_session: Callable[
        [], Awaitable[None]
    ] = ensure_agent_token_from_settings,
    agent_session_refresh_seconds: float = AGENT_SESSION_REFRESH_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Run :func:`sweep_once` every ``interval`` seconds until cancelled.

    A failed pass is logged and the next one runs on schedule. Every
    ``agent_session_refresh_seconds`` it also refreshes the agent's session
    (``ensure_agent_token``), which renews its idle and absolute expiry, keeps
    the configured token the only one, and leaves a deactivated agent user
    deactivated.
    """
    logger.info("agent_operation_sweeper_started interval_seconds={}", interval)
    # The server refreshed the session at start.
    last_refresh: float | None = clock()
    while True:
        last_refresh = await _refresh_agent_session_when_due(
            refresh_agent_session,
            last_refresh,
            clock,
            agent_session_refresh_seconds,
        )
        try:
            async with unit_of_work() as uow:
                await sweep_once(uow)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the next pass must still run
            logger.exception("agent_operation_sweep_failed")
        await asyncio.sleep(interval)
