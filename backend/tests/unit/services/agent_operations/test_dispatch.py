"""``run_agent_operation``: create the row, wait for it, return or raise (research R1, R6; critique E4, E9).

On SQLite and PostgreSQL. The wait runs against the test's unit of work, with
the sleep replaced so no real time passes.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from uuid import UUID

import pytest

from styrmin_backend.db.models import AgentOperationStatus as StatusModel
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    NoResult,
    VeleroBackupResult,
)
from styrmin_backend.domain.models import (
    Step,
    StepKind,
    StepParent,
    StepStatus,
    Task,
    TaskType,
)
from styrmin_backend.repository.agent_operation import CLAIM_DEADLINE_SECONDS
from styrmin_backend.services.agent_operations import dispatch
from styrmin_backend.services.agent_operations.dispatch import (
    AgentOperationFailedError,
    poll_interval,
    run_agent_operation,
)
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.unit.steps.conftest import Parents


def _factory(uow: SqlModelUnitOfWork):
    @asynccontextmanager
    async def unit_of_work():
        yield uow

    return unit_of_work


class _Clock:
    """A clock that advances only when the waiter sleeps, recording each sleep."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(dispatch, "_monotonic", clock.monotonic)
    monkeypatch.setattr(dispatch, "_sleep", clock.sleep)
    return clock


def test_polls_every_second_for_30_seconds_then_every_5_seconds() -> None:
    assert poll_interval(0) == 1
    assert poll_interval(29.9) == 1
    assert poll_interval(30) == 5
    assert poll_interval(600) == 5


async def test_without_wait_the_row_is_created_pending_with_a_claim_deadline(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation_id = await run_agent_operation(
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(parents.instance_id)},
        StepParent.of_task(parents.task.id),
        parents.deployment_id,
        wait=False,
        unit_of_work=_factory(uow),
    )

    assert isinstance(operation_id, UUID)
    operation = await uow.agent_operations.get(operation_id)
    assert operation is not None
    assert operation.status == StatusModel.PENDING
    assert operation.task_id == parents.task.id
    assert operation.deployment_id == parents.deployment_id
    assert operation.counts_toward_capacity is True
    assert operation.claim_deadline is not None
    assert operation.created_at is not None
    waited = operation.claim_deadline.replace(
        tzinfo=None
    ) - operation.created_at.replace(tzinfo=None)
    assert abs(waited.total_seconds() - CLAIM_DEADLINE_SECONDS) < 5


async def test_the_operation_of_a_child_task_does_not_count_toward_capacity(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    child = Task.create(
        type=TaskType.STOP_COMPONENTS,
        deployment_id=parents.deployment_id,
    )
    # A hook step of the upgrade task started the child task (research R6).
    step = Step.create(
        StepParent.of_task(parents.task.id),
        "hook:upgrade:core",
        "Run the upgrade hook",
        StepKind.HOOK,
        StepStatus.RUNNING,
    )
    await uow.steps.save(step)
    await uow.session.flush()
    await uow.tasks.save(child.model_copy(update={"started_by_step_id": step.id}))
    await uow.session.flush()

    operation_id = await run_agent_operation(
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(parents.instance_id)},
        StepParent.of_task(child.id),
        parents.deployment_id,
        wait=False,
        unit_of_work=_factory(uow),
    )

    operation = await uow.agent_operations.get(operation_id)
    assert operation is not None
    assert operation.counts_toward_capacity is False


async def test_wait_returns_the_result_once_the_agent_succeeds(
    uow: SqlModelUnitOfWork, parents: Parents, clock: _Clock
) -> None:
    async def agent_completes_after_three_polls(seconds: float) -> None:
        await _Clock.sleep(clock, seconds)
        if len(clock.sleeps) == 3:
            [claimed] = await uow.agent_operations.claim(1, "agent-0")
            assert claimed.lease_id is not None
            await uow.agent_operations.complete(
                claimed.id,
                claimed.lease_id,
                succeeded=True,
                result={"phase": "Completed", "volume_bytes": 42},
            )

    dispatch._sleep = agent_completes_after_three_polls  # type: ignore[assignment]

    result = await run_agent_operation(
        AgentOperationKind.VELERO_BACKUP,
        {
            "backup_id": str(parents.backup_id),
            "velero_backup_name": "styrmin-backup",
            "velero_namespace": "velero",
        },
        StepParent.of_backup(parents.backup_id),
        parents.deployment_id,
        unit_of_work=_factory(uow),
    )

    assert isinstance(result, VeleroBackupResult)
    assert result.volume_bytes == 42
    assert clock.sleeps == [1, 1, 1]


async def test_wait_slows_down_after_30_seconds(
    uow: SqlModelUnitOfWork, parents: Parents, clock: _Clock
) -> None:
    async def agent_completes_after_40_seconds(seconds: float) -> None:
        await _Clock.sleep(clock, seconds)
        if clock.now >= 40:
            [claimed] = await uow.agent_operations.claim(1, "agent-0")
            assert claimed.lease_id is not None
            await uow.agent_operations.complete(
                claimed.id, claimed.lease_id, succeeded=True
            )

    dispatch._sleep = agent_completes_after_40_seconds  # type: ignore[assignment]

    result = await run_agent_operation(
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(parents.instance_id)},
        StepParent.of_task(parents.task.id),
        parents.deployment_id,
        unit_of_work=_factory(uow),
    )

    assert isinstance(result, NoResult)
    assert clock.sleeps == [1] * 30 + [5, 5]


async def test_wait_raises_the_redacted_error_and_its_code(
    uow: SqlModelUnitOfWork, parents: Parents, clock: _Clock
) -> None:
    async def agent_fails(seconds: float) -> None:
        await _Clock.sleep(clock, seconds)
        [claimed] = await uow.agent_operations.claim(1, "agent-0")
        assert claimed.lease_id is not None
        await uow.agent_operations.complete(
            claimed.id,
            claimed.lease_id,
            succeeded=False,
            error_code="HANDLER_ERROR",
            error="connect failed: password=hunter2 to https://user:pw@db/x",
        )

    dispatch._sleep = agent_fails  # type: ignore[assignment]

    with pytest.raises(AgentOperationFailedError) as raised:
        await run_agent_operation(
            AgentOperationKind.UPDATE_INSTANCE,
            {"instance_id": str(parents.instance_id)},
            StepParent.of_task(parents.task.id),
            parents.deployment_id,
            unit_of_work=_factory(uow),
        )

    error = raised.value
    assert isinstance(error, RuntimeError)
    assert error.error_code == "HANDLER_ERROR"
    message = str(error)
    assert "HANDLER_ERROR" in message
    assert "hunter2" not in message
    assert "user:pw" not in message
    assert "update_instance" in message
