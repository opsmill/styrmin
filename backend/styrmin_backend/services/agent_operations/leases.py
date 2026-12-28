"""The lease rules of the agent API (specs/035-stafett-orchestration, contracts/agent-api.md).

Every request that names an operation first checks that the agent still executes
this attempt of it. Any other case raises ``AgentLeaseInvalidError`` (FR-018),
and the agent stops the handler.

A step is always recorded on the operation's own task, backup or restore. The
request carries a step key, never a parent.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from stafett import LeaseLostError, NotFoundError

from styrmin_backend.agent.redaction import redact
from styrmin_backend.domain.models import StepEvent, StepKind
from styrmin_backend.orchestration.operations import AgentOperation, operation_of
from styrmin_backend.orchestration.tasks import AGENT_QUEUE, tasks
from styrmin_backend.services.auth.bootstrap import AGENT_SERVICE_ACCOUNT
from styrmin_backend.services.exceptions import (
    AgentLeaseInvalidError,
    ValidationError,
)
from styrmin_backend.services.steps.recorder import StepRecord, record_event

if TYPE_CHECKING:
    from styrmin_backend.services.unit_of_work import UnitOfWork


@dataclass(frozen=True)
class AgentStepRecord:
    """A step event from the agent. It names no parent: the operation gives it."""

    key: str
    event: StepEvent
    name: str | None = None
    kind: StepKind | None = None
    error: str | None = None
    output: str | None = None
    output_truncated: bool = False
    occurred_at: datetime | None = None


async def require_lease(
    operation_id: UUID, attempt: int, uow: UnitOfWork
) -> AgentOperation:
    """The operation, when the agent executes this attempt of it now.

    Call inside ``async with uow``. The run keeps its state until the
    transaction of ``uow`` ends, so what the transaction writes belongs to this
    attempt.

    Raises:
        AgentLeaseInvalidError: The operation ended, was started again, or is
            not an operation that a workflow or a mutation started.
    """
    try:
        run = await tasks.check_lease(
            str(operation_id),
            attempt,
            worker=AGENT_SERVICE_ACCOUNT,
            session=uow.session,
        )
    except LeaseLostError, NotFoundError:
        raise AgentLeaseInvalidError(
            operation_id,
            f"The agent does not execute attempt {attempt} of agent operation "
            f"{operation_id}",
        ) from None
    # Only the server starts agent operations. An operation that the agent
    # started itself could name any deployment or storage location.
    if run.queue != AGENT_QUEUE or await _started_by_agent(run.parent_id):
        raise AgentLeaseInvalidError(
            operation_id,
            f"Run {operation_id} is not an agent operation that the server started",
        )
    return operation_of(run)


async def _started_by_agent(parent_id: str | None) -> bool:
    if parent_id is None:
        return False
    return (await tasks.get_run(parent_id)).queue == AGENT_QUEUE


def _redact(text: str | None) -> str | None:
    return None if text is None else redact(text)


async def record_step(
    operation_id: UUID, attempt: int, record: AgentStepRecord, uow: UnitOfWork
) -> UUID:
    """Record a step on the operation's own task, backup or restore; returns the step id.

    The step rules are those of ``recordStep``. Error and output are redacted.
    """
    async with uow:
        operation = await require_lease(operation_id, attempt, uow)
        if (
            operation.task_id is None
            and operation.backup_id is None
            and operation.restore_id is None
        ):
            raise ValidationError(
                f"Agent operation {operation.id} has no task, backup or restore "
                "to record steps on"
            )
        # ``record_event`` commits.
        step = await record_event(
            StepRecord(
                event=record.event,
                task_id=operation.task_id,
                backup_id=operation.backup_id,
                restore_id=operation.restore_id,
                key=record.key,
                name=record.name,
                kind=record.kind,
                error=_redact(record.error),
                output=_redact(record.output),
                output_truncated=record.output_truncated,
                occurred_at=record.occurred_at,
            ),
            uow,
        )
    return step.id
