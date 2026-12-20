"""Queue work for the agent and wait for its outcome (specs/agent-without-prefect, research R1, R3, R6).

:func:`run_agent_operation` replaces ``run_deployment_or_fail`` for the work
that runs in the cluster. A server-side flow calls it: it creates a pending
agent operation in its own transaction, and when ``wait`` is true it polls the
row until the operation succeeds or fails.

The caller keeps the responsibilities it has today: on failure it fails the
steps its operation left open (``fail_open_steps``) and lets its task fail.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, Literal, overload
from uuid import UUID

from loguru import logger
from pydantic import BaseModel

from styrmin_backend.agent.tasks.utils import redact_secrets
from styrmin_backend.db.models import AgentOperationStatus
from styrmin_backend.domain.agent_operations import RESULT_MODELS, AgentOperationKind
from styrmin_backend.domain.models import StepParent
from styrmin_backend.services.unit_of_work import UnitOfWork, get_unit_of_work

#: The first ``FAST_POLL_SECONDS`` of a wait poll every ``FAST_POLL_INTERVAL``
#: seconds, then every ``SLOW_POLL_INTERVAL`` seconds (critique E9).
FAST_POLL_SECONDS = 30.0
FAST_POLL_INTERVAL = 1.0
SLOW_POLL_INTERVAL = 5.0

UnitOfWorkFactory = Callable[[], AbstractAsyncContextManager[UnitOfWork]]

# Replaced in tests so a wait takes no real time.
_sleep = asyncio.sleep
_monotonic = time.monotonic


class AgentOperationFailedError(RuntimeError):
    """The agent operation failed. The message holds its redacted error and error code.

    A ``RuntimeError``, as the error of ``run_deployment_or_fail`` is, so the
    callers that catch that keep working.
    """

    def __init__(
        self,
        operation_id: UUID,
        kind: AgentOperationKind,
        error_code: str | None,
        error: str | None,
    ) -> None:
        self.operation_id = operation_id
        self.kind = kind
        self.error_code = error_code
        # TODO(T040): use the single redaction function of
        # ``styrmin_backend.agent.redaction`` once it exists.
        self.error = redact_secrets(error) if error else None
        super().__init__(
            f"Agent operation {operation_id} ({kind.value}) failed "
            f"[{error_code or 'UNKNOWN'}]: {self.error or 'no error message'}"
        )


def poll_interval(elapsed: float) -> float:
    """Seconds to wait before the next poll, ``elapsed`` seconds into the wait."""
    return FAST_POLL_INTERVAL if elapsed < FAST_POLL_SECONDS else SLOW_POLL_INTERVAL


async def create_agent_operation(
    kind: AgentOperationKind,
    arguments: Any,
    parent: StepParent | None,
    deployment_id: UUID | None,
    uow: UnitOfWork,
) -> UUID:
    """Create a pending operation in the caller's unit of work and commit it.

    The operation does not count toward the agent's capacity when its parent
    task was started by a hook step (research R6): its parent waits on it, so
    it must never wait for a free slot.
    """
    async with uow:
        counts_toward_capacity = True
        if parent is not None and parent.task_id is not None:
            task = await uow.tasks.find(parent.task_id)
            counts_toward_capacity = task is None or task.started_by_step_id is None
        operation = await uow.agent_operations.create(
            kind=kind,
            arguments=arguments,
            deployment_id=deployment_id,
            parent=parent,
            counts_toward_capacity=counts_toward_capacity,
        )
        await uow.commit()
        logger.info(
            "agent_operation_created operation_id={} kind={} deployment_id={} "
            "counts_toward_capacity={}",
            operation.id,
            kind.value,
            deployment_id,
            counts_toward_capacity,
        )
        return operation.id


async def wait_for_agent_operation(
    operation_id: UUID,
    kind: AgentOperationKind,
    unit_of_work: UnitOfWorkFactory = get_unit_of_work,
) -> BaseModel:
    """Poll the operation until it ends; return its result or raise its error.

    Raises:
        AgentOperationFailedError: The operation failed, or its row was deleted.
    """
    started = _monotonic()
    while True:
        async with unit_of_work() as uow:
            operation = await uow.agent_operations.get(operation_id)
        if operation is None:
            raise AgentOperationFailedError(
                operation_id, kind, None, "The operation record no longer exists"
            )
        if operation.status == AgentOperationStatus.SUCCEEDED:
            return RESULT_MODELS[kind].model_validate(operation.result or {})
        if operation.status == AgentOperationStatus.FAILED:
            raise AgentOperationFailedError(
                operation_id, kind, operation.error_code, operation.error
            )
        await _sleep(poll_interval(_monotonic() - started))


@overload
async def run_agent_operation(
    kind: AgentOperationKind,
    arguments: Any,
    parent: StepParent | None,
    deployment_id: UUID | None,
    wait: Literal[True] = True,
    unit_of_work: UnitOfWorkFactory = ...,
) -> BaseModel: ...


@overload
async def run_agent_operation(
    kind: AgentOperationKind,
    arguments: Any,
    parent: StepParent | None,
    deployment_id: UUID | None,
    wait: Literal[False],
    unit_of_work: UnitOfWorkFactory = ...,
) -> UUID: ...


async def run_agent_operation(
    kind: AgentOperationKind,
    arguments: Any,
    parent: StepParent | None,
    deployment_id: UUID | None,
    wait: bool = True,
    unit_of_work: UnitOfWorkFactory = get_unit_of_work,
) -> BaseModel | UUID:
    """Queue an agent operation; with ``wait``, return its result once it succeeds.

    ``arguments`` are validated against the kind's arguments model: ids and
    non-sensitive values only (critique E2). The claim deadline is set when
    the row is created (critique E4).

    Returns:
        With ``wait``, the kind's result model. Without it, the operation id.

    Raises:
        AgentOperationFailedError: With ``wait``, when the operation fails. Its
            message holds the redacted error and the error code.
    """
    async with unit_of_work() as uow:
        operation_id = await create_agent_operation(
            kind, arguments, parent, deployment_id, uow
        )
    if not wait:
        return operation_id
    return await wait_for_agent_operation(operation_id, kind, unit_of_work)
