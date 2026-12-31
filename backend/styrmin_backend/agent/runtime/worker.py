"""Execute the agent operations that the server hands to this agent.

The agent is a remote Stafett worker. It polls the server over HTTPS with the
token of the ``styrmin-agent`` user, so the server never connects to the agent.
Stafett renews the lease of each operation, stops an operation that the agent no
longer owns, and reports its result.

The agent keeps no state on disk (FR-028). When it is lost, the server fails the
operation, or hands it out again for the kinds of :data:`RESUMABLE_KINDS`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from stafett import RunContext, StafettError

from styrmin_backend import config
from styrmin_backend.agent.redaction import redact
from styrmin_backend.agent.runtime.client import (
    AgentApiClient,
    AgentTokenUnavailableError,
    LeaseLost,
    read_agent_token,
)
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.steps.reporter import StepReporter
from styrmin_backend.domain.agent_operations import (
    RESUMABLE_KINDS,
    AgentOperationErrorCode,
    AgentOperationKind,
)
from styrmin_backend.orchestration.tasks import AGENT_QUEUE, MOUNT_PATH, tasks
from styrmin_backend.services.exceptions import ServiceError

logger = logging.getLogger(__name__)

#: How long the agent waits before it connects again after the server refused it.
RECONNECT_SECONDS = 10.0
#: How long operations can continue when the agent stops. Kubernetes ends the pod
#: after its termination grace period.
STOP_GRACE_SECONDS = 5.0

#: A handler runs one operation and returns its result.
Handler = Callable[[OperationContext], Awaitable[BaseModel]]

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


class AgentOperationError(Exception):
    """An operation failed. The message is redacted and starts with the error code.

    ``styrmin_backend.orchestration.dispatch`` reads the code from the message.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")


def _failure(exc: Exception, known_secrets: set[str]) -> AgentOperationError:
    if isinstance(exc, ServiceError):
        return AgentOperationError(exc.error_code, redact(str(exc), known_secrets))
    return AgentOperationError(
        AgentOperationErrorCode.HANDLER_ERROR.value,
        redact(f"{type(exc).__name__}: {exc}", known_secrets),
    )


async def execute_operation(
    ctx: RunContext[Any], kind: AgentOperationKind, arguments: BaseModel
) -> BaseModel:
    """Execute one operation with the handler of its kind.

    Raises:
        AgentOperationError: The operation failed. The error is redacted, and
            holds no reference to the original one, because Stafett sends the
            traceback to the server.
    """
    handler = _HANDLERS.get(kind)
    if handler is None:
        raise AgentOperationError(
            AgentOperationErrorCode.HANDLER_MISSING.value,
            f"This agent has no handler for operations of kind {kind.value}. "
            "Install the agent of the same release as the server.",
        )
    if ctx.attempt > 1 and kind not in RESUMABLE_KINDS:
        raise AgentOperationError(
            AgentOperationErrorCode.ALREADY_STARTED.value,
            f"The agent started this {kind.value} operation before, and cannot "
            "tell how far it got. Request the change again.",
        )
    known_secrets: set[str] = set()
    operation_id = UUID(ctx.run_id)
    logger.info(
        "Running %s operation %s (attempt %d)", kind.value, operation_id, ctx.attempt
    )
    async with AgentApiClient() as client:
        try:
            return await handler(
                OperationContext(
                    client=client,
                    run=ctx,
                    kind=kind,
                    arguments=arguments,
                    reporter=StepReporter(
                        client, operation_id, ctx.attempt, known_secrets=known_secrets
                    ),
                    known_secrets=known_secrets,
                )
            )
        except LeaseLost:
            logger.warning(
                "Lost %s operation %s; stopped it and left its cluster objects in place",
                kind.value,
                operation_id,
            )
            raise
        except Exception as exc:  # noqa: BLE001 - every handler error fails the operation
            failure = _failure(exc, known_secrets)
    logger.warning("%s operation %s failed: %s", kind.value, operation_id, failure)
    # Raised outside the except block, so it has no context that holds secrets.
    raise failure


async def run_worker(
    shutdown_event: asyncio.Event,
    server_url: str | None = None,
    max_concurrent_operations: int | None = None,
) -> None:
    """Execute agent operations until ``shutdown_event`` is set."""
    # Registers every handler. Imported here: the handlers import this module.
    import styrmin_backend.agent.handlers  # noqa: F401, PLC0415

    from styrmin_backend.agent.actions.monty_host import (  # noqa: PLC0415
        close_shared_monty_host,
    )

    server = (server_url or config.SETTINGS.url.api).rstrip("/") + MOUNT_PATH
    slots = max_concurrent_operations or config.SETTINGS.agent.max_concurrent_operations
    try:
        while not shutdown_event.is_set():
            try:
                await tasks.work(
                    server,
                    token=read_agent_token,
                    queues=[AGENT_QUEUE],
                    slots=slots,
                    grace_seconds=STOP_GRACE_SECONDS,
                    stop=shutdown_event,
                )
            except (StafettError, AgentTokenUnavailableError) as exc:
                logger.error("The agent receives no work: %s", redact(str(exc)))
            except Exception as exc:  # noqa: BLE001 - the agent must keep running
                logger.warning("The agent worker stopped: %s", redact(str(exc)))
            if shutdown_event.is_set():
                break
            try:
                await asyncio.wait_for(shutdown_event.wait(), RECONNECT_SECONDS)
            except TimeoutError:
                pass
    finally:
        # The Monty pool starts with the first hook; stop its workers with the agent.
        await close_shared_monty_host()
