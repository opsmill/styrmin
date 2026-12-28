"""Hand work on the cluster to the agent, and wait for its outcome.

:func:`run_agent_operation` runs an agent operation as a child of the workflow
that calls it. The key of the child is constant, so a workflow that is executed
again after a server restart finds the operation that it already started, and
waits for that one.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from stafett import ChildRunError, RunState

from styrmin_backend.agent.redaction import redact
from styrmin_backend.domain.agent_operations import (
    AgentOperationErrorCode,
    AgentOperationKind,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.orchestration.run_context import current_run
from styrmin_backend.orchestration.tasks import AGENT_TASKS, tasks
from styrmin_backend.services.unit_of_work import UnitOfWork

#: An operation that no agent started in this time fails with ``AGENT_UNAVAILABLE``.
START_WITHIN = timedelta(minutes=10)

AGENT_LOST_MESSAGE = "The agent stopped or was lost while it ran this operation."
AGENT_UNAVAILABLE_MESSAGE = (
    "No agent started this operation within 10 minutes. Check that the agent is "
    "installed and running, that its token is valid, and that its version matches "
    "the server."
)
CANCELLED_MESSAGE = "The operation was cancelled."

#: The agent writes the error code of an operation at the start of its message.
_CODED_MESSAGE = re.compile(r"\[([A-Z][A-Z0-9_]*)\] (.*)", re.DOTALL)


class AgentOperationFailedError(RuntimeError):
    """The agent operation failed. The message holds its redacted error and error code.

    A ``RuntimeError``, so callers that catch ``RuntimeError`` also catch it.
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
        self.error = redact(error) if error else None
        super().__init__(
            f"Agent operation {operation_id} ({kind.value}) failed "
            f"[{error_code or 'UNKNOWN'}]: {self.error or 'no error message'}"
        )


def _failure(kind: AgentOperationKind, exc: ChildRunError) -> AgentOperationFailedError:
    error = exc.error or {}
    code: str = AgentOperationErrorCode.HANDLER_ERROR.value
    message: str | None = error.get("message")
    if exc.state == RunState.CANCELLED:
        code, message = AgentOperationErrorCode.CANCELLED.value, CANCELLED_MESSAGE
    elif error.get("type") in ("WorkerLost", "WorkerStopped"):
        code, message = AgentOperationErrorCode.AGENT_LOST.value, AGENT_LOST_MESSAGE
    elif error.get("type") == "NotStarted":
        code = AgentOperationErrorCode.AGENT_UNAVAILABLE.value
        message = AGENT_UNAVAILABLE_MESSAGE
    elif message and (coded := _CODED_MESSAGE.fullmatch(message)):
        code, message = coded.group(1), coded.group(2)
    return AgentOperationFailedError(UUID(exc.run_id), kind, code, message)


async def run_agent_operation(
    kind: AgentOperationKind, arguments: BaseModel, parent: StepParent | None
) -> Any:
    """Run an agent operation as a child of the current workflow; return its result model.

    ``arguments`` hold ids and non-sensitive values only (critique E2 of
    specs/agent-without-prefect). The operation acts on the deployment of the
    workflow. A workflow runs at most one operation of each kind.

    Raises:
        AgentOperationFailedError: The operation failed or was cancelled. Its
            message holds the redacted error and the error code.
    """
    ctx = current_run()
    if ctx is None:
        raise RuntimeError("An agent operation can run only inside a workflow")
    try:
        return await ctx.run(
            AGENT_TASKS[kind],
            parent=parent,
            arguments=arguments,
            key=kind.value,
            start_within=START_WITHIN,
        )
    except ChildRunError as exc:
        raise _failure(kind, exc) from None


async def start_agent_operation(
    kind: AgentOperationKind, arguments: BaseModel, *, uow: UnitOfWork
) -> UUID:
    """Start an agent operation of no workflow when ``uow`` is committed; return its id."""
    run = await tasks.start(
        AGENT_TASKS[kind],
        parent=None,
        arguments=arguments,
        session=uow.session,
        start_within=START_WITHIN,
    )
    return UUID(run.id)
