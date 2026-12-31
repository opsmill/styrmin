"""Use Stafett on a test's own database, and act as the agent in it.

:func:`agent_claims` and :class:`ClaimedOperation` do what the worker API does
for a remote agent, without HTTP. ``tests/integration/orchestration`` runs a
server and an agent that talk over HTTP.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine
from stafett import Run
from stafett.auth import WorkerTokens
from stafett.plugins import WorkerIdentity
from stafett.storage import SQLStorage, Tables

from styrmin_backend.domain.agent_operations import (
    ARGUMENTS_MODELS,
    AgentOperationKind,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.orchestration.run_context import (
    DEPLOYMENT_CONTEXT,
    deployment_resource,
)
from styrmin_backend.orchestration.tasks import AGENT_QUEUE, AGENT_TASKS, tasks
from styrmin_backend.services.auth.bootstrap import AGENT_SERVICE_ACCOUNT
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork

AGENT = WorkerIdentity(
    name=AGENT_SERVICE_ACCOUNT,
    queues=frozenset({AGENT_QUEUE}),
    tasks=frozenset(task.name for task in AGENT_TASKS.values()),
)
RUNS = Tables().runs


@contextmanager
def stafett_on(engine: AsyncEngine) -> Iterator[None]:
    """Connect the Styrmin tasks to ``engine``. No worker executes anything."""
    previous, tasks._server = tasks._server, None
    try:
        tasks.configure(storage=SQLStorage(engine), worker_auth=WorkerTokens())
        yield
    finally:
        tasks._server = previous


async def start_operation(
    uow: SqlModelUnitOfWork,
    kind: AgentOperationKind,
    arguments: dict[str, Any],
    *,
    deployment_id: UUID | None = None,
    parent: StepParent | None = None,
) -> UUID:
    """Start an agent operation of a deployment, as a workflow does, and commit."""
    run = await tasks.start(
        AGENT_TASKS[kind],
        parent=parent,
        arguments=ARGUMENTS_MODELS[kind].model_validate(arguments),
        context=(
            None if deployment_id is None else {DEPLOYMENT_CONTEXT: str(deployment_id)}
        ),
        resource=(
            None if deployment_id is None else deployment_resource(deployment_id)
        ),
        session=uow.session,
    )
    await uow.commit()
    return UUID(run.id)


@dataclass(frozen=True)
class ClaimedOperation:
    """An operation that the agent executes."""

    run: Run

    @property
    def id(self) -> UUID:
        return UUID(self.run.id)

    @property
    def attempt(self) -> int:
        return self.run.attempt

    async def complete(self) -> None:
        """Report that the operation succeeded."""
        await tasks._engine.complete(AGENT, self.run.id, self.attempt, "succeeded")


async def agent_claims() -> ClaimedOperation | None:
    """Give the next operation to the agent, which confirms that it executes it."""
    assignment = await tasks._engine.claim(
        AGENT,
        str(uuid4()),
        [AGENT_QUEUE],
        [task.name for task in AGENT_TASKS.values()],
    )
    if assignment is None:
        return None
    await tasks._engine.report(AGENT, assignment.run.id, assignment.run.attempt)
    return ClaimedOperation(assignment.run)


async def lose_agent(uow: SqlModelUnitOfWork, operation_id: UUID) -> None:
    """End the lease of an operation, as if the agent stopped renewing it."""
    await uow.session.exec(
        update(RUNS)
        .where(RUNS.c.id == str(operation_id))
        .values(lease_expires_at=tasks._engine.clock() - timedelta(seconds=1))
    )
    await uow.commit()
