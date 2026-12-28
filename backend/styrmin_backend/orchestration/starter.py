"""Start a workflow in the transaction of the request that asks for it.

The run is saved with the unit of work's session, so the workflow starts only
if the request's own changes are committed, and never without them. A request
that commits its record before it calls :meth:`WorkflowStarter.start` commits
again after it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from stafett import ChildRun, RunContext

from styrmin_backend.orchestration.run_context import (
    DEPLOYMENT_CONTEXT,
    deployment_resource,
)
from styrmin_backend.orchestration.tasks import Workflow, tasks
from styrmin_backend.services.unit_of_work import UnitOfWork


@dataclass(frozen=True)
class StartedRun:
    """A run that a request started."""

    id: UUID


@dataclass
class ChildStart:
    """Makes the next workflow a child of ``ctx``, and keeps the child."""

    ctx: RunContext[Any]
    key: str
    child: ChildRun[Any] | None = None


_child_start: ContextVar[ChildStart | None] = ContextVar(
    "styrmin_child_start", default=None
)


@contextmanager
def starting_as_child(ctx: RunContext[Any], key: str) -> Iterator[ChildStart]:
    """Inside the block, a service that starts a workflow starts it as a child of ``ctx``."""
    holder = ChildStart(ctx, key)
    token = _child_start.set(holder)
    try:
        yield holder
    finally:
        _child_start.reset(token)


class WorkflowStarter:
    """Starts workflows. Tests replace it with a mock."""

    async def start(
        self, workflow: Workflow, inputs: Mapping[str, Any], *, uow: UnitOfWork
    ) -> StartedRun:
        """Start ``workflow`` when the transaction of ``uow`` is committed."""
        parent = _child_start.get()
        if parent is not None:
            parent.child = await parent.ctx.start(
                workflow.task, key=parent.key, session=uow.session, **inputs
            )
            return StartedRun(UUID(parent.child.id))
        deployment_id = inputs.get("deployment_id")
        run = await tasks.start(
            workflow.task,
            session=uow.session,
            context=(
                None
                if deployment_id is None
                else {DEPLOYMENT_CONTEXT: str(deployment_id)}
            ),
            resource=(
                None if deployment_id is None else deployment_resource(deployment_id)
            ),
            **inputs,
        )
        return StartedRun(UUID(run.id))


def get_workflow_starter() -> WorkflowStarter:
    """The starter, for ``fast_depends.Depends``."""
    return WorkflowStarter()
