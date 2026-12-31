"""An agent operation as the server reads it: a run of an agent task."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.orchestration.run_context import DEPLOYMENT_CONTEXT

if TYPE_CHECKING:
    from stafett import Run


@dataclass(frozen=True)
class AgentOperation:
    """What an agent operation does, and for which task, backup or restore."""

    id: UUID
    kind: AgentOperationKind
    attempt: int = 1
    deployment_id: UUID | None = None
    task_id: UUID | None = None
    backup_id: UUID | None = None
    restore_id: UUID | None = None
    arguments: dict[str, Any] = field(default_factory=dict)


def operation_of(run: Run) -> AgentOperation:
    """Read a run of an agent task as an agent operation."""
    parent = run.inputs.get("parent") or {}

    def parent_id(name: str) -> UUID | None:
        value = parent.get(name)
        return None if value is None else UUID(value)

    deployment_id = run.context.get(DEPLOYMENT_CONTEXT)
    return AgentOperation(
        id=UUID(run.id),
        kind=AgentOperationKind(run.task),
        attempt=run.attempt,
        deployment_id=None if deployment_id is None else UUID(deployment_id),
        task_id=parent_id("task_id"),
        backup_id=parent_id("backup_id"),
        restore_id=parent_id("restore_id"),
        arguments=dict(run.inputs["arguments"]),
    )
