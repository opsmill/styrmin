"""The agent's operation loop: claim, run under a lease, complete (research R1, R3, R6).

The loop claims pending agent operations from the server, runs each one as an
asyncio task next to a renewal task that extends its lease every 10 s, and
completes it with a redacted result or error. It asks only for as many
top-level operations as ``agent.maxConcurrentOperations`` leaves free; the
server returns the operations of child tasks whatever that number is.

When the server answers ``AGENT_LEASE_INVALID`` (:class:`LeaseLost`), or the
lease expires without a successful renewal, the loop cancels the handler and
writes nothing more about the operation. It does not
remove what the handler created in the cluster: the server decides what
happens to the operation (critique E1).

The loop keeps no state on disk (FR-028). Everything it knows about an
operation lives in memory and on the server.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError

from styrmin_backend.agent.redaction import redact
from styrmin_backend.agent.runtime.client import (
    AgentApiClient,
    AgentOperationLease,
    AgentTokenUnavailableError,
    LeaseLost,
    is_transient,
)
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.steps.reporter import StepReporter
from styrmin_backend.domain.agent_operations import (
    ARGUMENTS_MODELS,
    AgentOperationErrorCode,
    AgentOperationKind,
)
from styrmin_backend.services.exceptions import (
    AgentProtocolMismatchError,
    ServiceError,
)

logger = logging.getLogger(__name__)

#: The agent renews each lease this often. The server grants 30 s (research R3).
RENEW_INTERVAL_SECONDS = 10.0
#: How often the loop asks for work.
CLAIM_INTERVAL_SECONDS = 2.0
#: How long the loop waits after a claim that failed.
CLAIM_ERROR_BACKOFF_SECONDS = 10.0
#: How many times the loop tries to complete an operation before it gives up.
COMPLETE_ATTEMPTS = 3
COMPLETE_RETRY_DELAY_SECONDS = 2.0
#: Error code of an operation whose kind this agent has no handler for.
HANDLER_MISSING = "HANDLER_MISSING"
#: Error code of an operation whose arguments do not match the kind's model.
INVALID_ARGUMENTS = "INVALID_ARGUMENTS"

#: A handler runs one operation and returns its result (validated by the server).
Handler = Callable[[OperationContext], Awaitable[BaseModel | Mapping[str, Any] | None]]

_HANDLERS: dict[AgentOperationKind, Handler] = {}


def register_handler(kind: AgentOperationKind) -> Callable[[Handler], Handler]:
    """Register the decorated function as the handler of ``kind``."""

    def decorate(handler: Handler) -> Handler:
        _HANDLERS[kind] = handler
        return handler

    return decorate


def registered_handlers() -> dict[AgentOperationKind, Handler]:
    """The handlers registered with :func:`register_handler`."""
    return dict(_HANDLERS)


@dataclass(frozen=True)
class Outcome:
    """How an operation ended, before it is sent with ``completeAgentOperation``."""

    succeeded: bool
    result: dict[str, Any] | None = None
    error: str | None = None
    error_code: str | None = None

    @classmethod
    def failed(cls, error_code: str, error: str) -> Outcome:
        return cls(succeeded=False, error=error, error_code=error_code)


@dataclass
class _Running:
    lease: AgentOperationLease
    task: asyncio.Task[None]


class OperationLoop:
    """Claims and runs agent operations until it is stopped."""

    def __init__(
        self,
        client: AgentApiClient,
        *,
        max_concurrent_operations: int,
        holder: str | None = None,
        handlers: Mapping[AgentOperationKind, Handler] | None = None,
        claim_interval: float = CLAIM_INTERVAL_SECONDS,
        renew_interval: float = RENEW_INTERVAL_SECONDS,
        error_backoff: float = CLAIM_ERROR_BACKOFF_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self._max = max_concurrent_operations
        self._holder = holder or socket.gethostname()
        self._handlers = dict(_HANDLERS if handlers is None else handlers)
        self._claim_interval = claim_interval
        self._renew_interval = renew_interval
        self._error_backoff = error_backoff
        self._clock = clock or (lambda: datetime.now(UTC))
        self._running: dict[UUID, _Running] = {}

    # -- capacity -------------------------------------------------------------

    @property
    def running_top_level(self) -> int:
        """Running operations that count toward ``maxConcurrentOperations``."""
        return sum(1 for r in self._running.values() if r.lease.counts_toward_capacity)

    @property
    def top_level_capacity(self) -> int:
        """Top-level operations the agent can start now (research R6)."""
        return max(0, self._max - self.running_top_level)

    @property
    def running(self) -> dict[UUID, asyncio.Task[None]]:
        return {operation_id: r.task for operation_id, r in self._running.items()}

    # -- main loop --------------------------------------------------------------

    async def run(self, shutdown: asyncio.Event) -> None:
        """Claim and run operations until ``shutdown`` is set, then cancel the running ones."""
        logger.info(
            "Operation loop starting (holder=%s, maxConcurrentOperations=%d)",
            self._holder,
            self._max,
        )
        try:
            while not shutdown.is_set():
                delay = self._claim_interval
                try:
                    await self.claim_once()
                except AgentProtocolMismatchError as exc:
                    # The agent and the server are from different releases (research R12).
                    logger.error("Not claiming work: %s", exc)
                    delay = self._error_backoff
                except AgentTokenUnavailableError as exc:
                    logger.error("Not claiming work: %s", exc)
                    delay = self._error_backoff
                except Exception as exc:  # noqa: BLE001 - the loop must keep running
                    logger.warning(
                        "Claiming agent operations failed: %s", redact(str(exc))
                    )
                    delay = self._error_backoff
                try:
                    await asyncio.wait_for(shutdown.wait(), timeout=delay)
                except TimeoutError:
                    pass
        finally:
            await self.stop()
        logger.info("Operation loop stopped")

    async def stop(self) -> None:
        """Cancel the running operations. Their leases expire and the server decides."""
        tasks = [r.task for r in self._running.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def claim_once(self) -> list[asyncio.Task[None]]:
        """Claim what the server offers and start each operation; returns their tasks."""
        leases = await self._client.claim(self.top_level_capacity, self._holder)
        return [self._start(lease) for lease in leases]

    def _start(self, lease: AgentOperationLease) -> asyncio.Task[None]:
        task = asyncio.create_task(
            self._execute(lease), name=f"agent-operation-{lease.operation_id}"
        )
        self._running[lease.operation_id] = _Running(lease=lease, task=task)
        task.add_done_callback(lambda _: self._running.pop(lease.operation_id, None))
        return task

    # -- one operation --------------------------------------------------------

    async def _execute(self, lease: AgentOperationLease) -> None:
        known_secrets: set[str] = set()
        context = self._context(lease, known_secrets)
        handler_task = asyncio.create_task(
            self._outcome(lease, context),
            name=f"agent-handler-{lease.operation_id}",
        )
        lost = asyncio.Event()
        renew_task = asyncio.create_task(
            self._renew(lease, handler_task, lost),
            name=f"agent-renew-{lease.operation_id}",
        )
        try:
            try:
                outcome = await handler_task
            except LeaseLost:
                lost.set()
            except asyncio.CancelledError:
                if not lost.is_set():
                    raise
            if lost.is_set():
                logger.warning(
                    "Lost the lease on %s operation %s; stopped it and left its "
                    "cluster objects in place",
                    lease.kind_name,
                    lease.operation_id,
                )
                return
            await self._complete(lease, outcome, known_secrets, lost)
        finally:
            renew_task.cancel()
            await asyncio.gather(renew_task, return_exceptions=True)

    def _context(
        self, lease: AgentOperationLease, known_secrets: set[str]
    ) -> OperationContext | Outcome:
        """The handler's context, or the failure to report when there is none."""
        if lease.kind is None or lease.kind not in self._handlers:
            return Outcome.failed(
                HANDLER_MISSING,
                f"This agent has no handler for operations of kind {lease.kind_name}. "
                "Install the agent of the same release as the server.",
            )
        try:
            arguments = ARGUMENTS_MODELS[lease.kind].model_validate(lease.arguments)
        except ValidationError as exc:
            return Outcome.failed(
                INVALID_ARGUMENTS,
                f"The arguments of {lease.kind_name} operation {lease.operation_id} "
                f"do not match its model: {exc}",
            )
        return OperationContext(
            client=self._client,
            lease=lease,
            arguments=arguments,
            reporter=StepReporter(
                self._client,
                lease.operation_id,
                lease.lease_id,
                known_secrets=known_secrets,
            ),
            known_secrets=known_secrets,
        )

    async def _outcome(
        self, lease: AgentOperationLease, context: OperationContext | Outcome
    ) -> Outcome:
        """Run the handler and turn what it returns or raises into an outcome."""
        if isinstance(context, Outcome):
            return context
        assert lease.kind is not None
        handler = self._handlers[lease.kind]
        logger.info(
            "Running %s operation %s (attempt %d)",
            lease.kind_name,
            lease.operation_id,
            lease.attempt,
        )
        try:
            result = await handler(context)
        except LeaseLost:
            raise
        except ServiceError as exc:
            return Outcome.failed(exc.error_code, str(exc))
        except Exception as exc:  # noqa: BLE001 - every handler error fails the operation
            return Outcome.failed(
                AgentOperationErrorCode.HANDLER_ERROR.value,
                f"{type(exc).__name__}: {exc}",
            )
        try:
            if isinstance(result, BaseModel):
                payload = result.model_dump(mode="json")
            else:
                payload = dict(result or {})
            # The completion request sends the result as JSON; a value that
            # cannot be encoded would fail every attempt to send it.
            json.dumps(payload)
        except (TypeError, ValueError) as exc:
            return Outcome.failed(
                AgentOperationErrorCode.HANDLER_ERROR.value,
                f"The {lease.kind_name} handler returned a result that cannot be "
                f"encoded as JSON: {type(exc).__name__}: {exc}",
            )
        return Outcome(succeeded=True, result=payload)

    async def _renew(
        self,
        lease: AgentOperationLease,
        handler_task: asyncio.Task[Outcome],
        lost: asyncio.Event,
    ) -> None:
        """Extend the lease every ``renew_interval``; cancel the handler when it is lost.

        The lease is lost when the server refuses a renewal, or when its expiry
        passes without a successful renewal: the server then fails or requeues
        the operation, so the handler must stop and report nothing.
        """
        expires_at = lease.lease_expires_at
        while True:
            await asyncio.sleep(self._renew_interval)
            try:
                expires_at = await self._client.renew(
                    lease.operation_id, lease.lease_id
                )
            except LeaseLost:
                lost.set()
                handler_task.cancel()
                return
            except Exception as exc:  # noqa: BLE001 - try again until the lease expires
                logger.warning(
                    "Could not renew the lease on operation %s: %s",
                    lease.operation_id,
                    redact(str(exc)),
                )
                if self._clock() >= _aware(expires_at):
                    logger.warning(
                        "The lease on operation %s expired at %s without a "
                        "renewal; stopping it without reporting a result",
                        lease.operation_id,
                        expires_at.isoformat(),
                    )
                    lost.set()
                    handler_task.cancel()
                    return

    async def _complete(
        self,
        lease: AgentOperationLease,
        outcome: Outcome,
        known_secrets: set[str],
        lost: asyncio.Event,
    ) -> None:
        error = None if outcome.error is None else redact(outcome.error, known_secrets)
        attempt = 0
        while attempt < COMPLETE_ATTEMPTS:
            attempt += 1
            if lost.is_set():
                return
            try:
                status = await self._client.complete(
                    lease.operation_id,
                    lease.lease_id,
                    succeeded=outcome.succeeded,
                    result=outcome.result if outcome.succeeded else None,
                    error=error,
                    error_code=outcome.error_code,
                )
            except LeaseLost:
                logger.warning(
                    "Lost the lease on operation %s before it was completed",
                    lease.operation_id,
                )
                return
            except Exception as exc:  # noqa: BLE001 - retried while the lease is renewed
                reason = redact(str(exc), known_secrets)
                if not is_transient(exc):
                    if not outcome.succeeded:
                        logger.error(
                            "The server refused to complete operation %s: %s; "
                            "it ends the operation when its lease expires",
                            lease.operation_id,
                            reason,
                        )
                        return
                    # Sending the same result again cannot succeed: report the
                    # refusal as the operation's error instead.
                    logger.warning(
                        "The server refused the result of operation %s: %s",
                        lease.operation_id,
                        reason,
                    )
                    outcome = Outcome.failed(
                        AgentOperationErrorCode.HANDLER_ERROR.value,
                        f"The server refused the result of the {lease.kind_name} "
                        f"operation: {reason}",
                    )
                    error = outcome.error
                    # The failure is a new request, with its own attempts.
                    attempt = 0
                    continue
                logger.warning(
                    "Could not complete operation %s (attempt %d/%d): %s",
                    lease.operation_id,
                    attempt,
                    COMPLETE_ATTEMPTS,
                    reason,
                )
                await asyncio.sleep(COMPLETE_RETRY_DELAY_SECONDS)
                continue
            if outcome.succeeded:
                logger.info(
                    "Completed %s operation %s: %s",
                    lease.kind_name,
                    lease.operation_id,
                    status.value,
                )
            else:
                logger.warning(
                    "Completed %s operation %s: %s [%s] %s",
                    lease.kind_name,
                    lease.operation_id,
                    status.value,
                    outcome.error_code,
                    error,
                )
            return
        logger.error(
            "Gave up completing operation %s; the server ends it when its lease expires",
            lease.operation_id,
        )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def run_operation_loop(
    shutdown_event: asyncio.Event,
    graphql_url: str,
    max_concurrent_operations: int,
) -> None:
    """Run the operation loop with an authenticated client until shutdown."""
    # Registers every handler. Imported here: the handlers import this module.
    import styrmin_backend.agent.handlers  # noqa: F401, PLC0415

    from styrmin_backend.agent.actions.monty_host import (  # noqa: PLC0415
        close_shared_monty_host,
    )

    try:
        async with AgentApiClient(graphql_url) as client:
            loop = OperationLoop(
                client, max_concurrent_operations=max_concurrent_operations
            )
            await loop.run(shutdown_event)
    finally:
        # The Monty pool starts with the first hook; stop its workers with the loop.
        await close_shared_monty_host()
