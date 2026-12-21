"""An interrupted hook fails and is not replayed (T084, FR-025, research R5).

When the agent stops while ``create_instance`` or ``upgrade_instance`` runs a
hook, on SQLite and PostgreSQL:

1. the sweeper fails the operation with ``AGENT_LOST`` once its lease expires,
   and does not return it to ``pending``;
2. the waiting ``apply_state`` raises the operation's error;
3. ``fail_open_steps`` fails the hook step that was running;
4. the steps that completed before the interruption keep their result;
5. no agent can claim the operation again, so the hook does not run twice.

The server side never touches the cluster on this path: the sweeper, the wait
and ``fail_open_steps`` only write rows, so a Job the hook started keeps
running. ``test_agent_replacement_recovery.py`` checks the Job in a cluster.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
from sqlalchemy import update
from sqlmodel import col

from styrmin_backend.agent.tasks import orchestration
from styrmin_backend.db.models import AgentOperation
from styrmin_backend.db.models import AgentOperationStatus as StatusModel
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import StepEvent, StepParent, StepStatus
from styrmin_backend.repository.db_clock import db_now_plus
from styrmin_backend.services.agent_operations import dispatch, leases, sweeper
from styrmin_backend.services.agent_operations.dispatch import (
    AgentOperationFailedError,
)
from styrmin_backend.services.agent_operations.leases import AgentStepRecord
from styrmin_backend.services.steps import internal_flows
from styrmin_backend.services.steps.reads import steps_of_parent
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.unit.steps.conftest import Parents

HOOK = {"action_name": "migrate", "function": "run"}


def _arguments(kind: AgentOperationKind, parents: Parents) -> dict[str, Any]:
    if kind is AgentOperationKind.CREATE_INSTANCE:
        return {"instance_id": str(parents.instance_id), "prehook": HOOK}
    return {
        "instance_id": str(parents.instance_id),
        "previous_instance_id": str(parents.instance_id),
        "target_version": "2.0.0",
        "prehook": HOOK,
        "corehook": HOOK,
    }


def _steps_of(kind: AgentOperationKind) -> tuple[steps.StepDefinition, ...]:
    """The step that completed, then the hook step that was running."""
    if kind is AgentOperationKind.CREATE_INSTANCE:
        return (steps.STYRMIN_DEPLOYMENT_WRITE, steps.SETUP_PRE_HOOK)
    return (steps.UPGRADE_PRE_HOOK, steps.UPGRADE_CORE_HOOK)


def _factory(uow: SqlModelUnitOfWork):  # type: ignore[no-untyped-def]
    @asynccontextmanager
    async def unit_of_work() -> AsyncIterator[SqlModelUnitOfWork]:
        yield uow

    return unit_of_work


async def _record(
    uow: SqlModelUnitOfWork,
    operation: AgentOperation,
    definition: steps.StepDefinition,
    event: StepEvent,
) -> None:
    assert operation.lease_id is not None
    await leases.record_step(
        operation.id,
        operation.lease_id,
        AgentStepRecord(
            key=definition.key,
            event=event,
            name=definition.name,
            kind=definition.kind,
        ),
        uow,
    )


class _Remediation:
    """Stands in for the remediation: it waits on the operation, as ``Remediation.apply`` does."""

    def __init__(
        self, operation_id: UUID, kind: AgentOperationKind, uow: SqlModelUnitOfWork
    ) -> None:
        self.operation_id = operation_id
        self.kind = kind
        self.uow = uow

    async def apply(self, api_token: str, task_id: UUID) -> None:
        await dispatch.wait_for_agent_operation(
            self.operation_id, self.kind, _factory(self.uow)
        )


@asynccontextmanager
async def _no_token() -> AsyncIterator[str]:
    yield "token"


@pytest.mark.parametrize(
    "kind", [AgentOperationKind.CREATE_INSTANCE, AgentOperationKind.UPGRADE_INSTANCE]
)
async def test_an_interrupted_hook_fails_and_is_not_replayed(
    uow: SqlModelUnitOfWork,
    parents: Parents,
    kind: AgentOperationKind,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dispatch, "_sleep", AsyncMock())
    task_id = parents.task.id
    created = await uow.agent_operations.create(
        kind=kind,
        arguments=_arguments(kind, parents),
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(task_id),
    )
    await uow.commit()
    [operation] = await uow.agent_operations.claim(1, "agent-0")
    assert operation.id == created.id
    await uow.commit()
    completed, hook = _steps_of(kind)
    await _record(uow, operation, completed, StepEvent.STARTED)
    await _record(uow, operation, completed, StepEvent.SUCCEEDED)
    await _record(uow, operation, hook, StepEvent.STARTED)

    # The agent pod is deleted while the hook's Job runs: no more renewals.
    async with uow:
        await uow.session.exec(
            update(AgentOperation)
            .where(col(AgentOperation.id) == operation.id)
            .values(lease_expires_at=db_now_plus(-1))
        )
        await uow.commit()
    report = await sweeper.sweep_once(uow)

    assert report.lost == [operation.id]
    assert report.resumed == []
    lost = await uow.agent_operations.get(operation.id)
    assert lost is not None
    assert lost.status == StatusModel.FAILED
    assert lost.error_code == "AGENT_LOST"
    assert lost.attempt == 1

    # The waiting apply_state raises and fails the open steps.
    with (
        patch.object(
            orchestration,
            "_plan_remediation",
            AsyncMock(return_value=_Remediation(operation.id, kind, uow)),
        ),
        patch.object(orchestration, "open_task_step", AsyncMock(return_value=None)),
        patch.object(orchestration, "end_step", AsyncMock()),
        patch.object(orchestration, "action_api_token", _no_token),
        patch.object(internal_flows, "get_unit_of_work", _factory(uow)),
        pytest.raises(AgentOperationFailedError) as raised,
    ):
        await orchestration.apply_state.fn(
            task_id=task_id,
            deployment_id=parents.deployment_id,
            new_instance_id=parents.instance_id,
            current_instance_id=None,
        )

    assert raised.value.error_code == "AGENT_LOST"
    async with uow:
        recorded = {
            step.key: step
            for step in await steps_of_parent(StepParent.of_task(task_id), uow)
        }
    assert recorded[completed.key].status is StepStatus.SUCCEEDED
    assert recorded[hook.key].status is StepStatus.FAILED
    assert any("AGENT_LOST" in error.message for error in recorded[hook.key].errors)

    # Not replayed: no agent can claim the operation again.
    async with uow:
        assert await uow.agent_operations.claim(1, "agent-1") == []
        await uow.commit()
    still_failed = await uow.agent_operations.get(operation.id)
    assert still_failed is not None
    assert still_failed.status == StatusModel.FAILED
    assert still_failed.attempt == 1
