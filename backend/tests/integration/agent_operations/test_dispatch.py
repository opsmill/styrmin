"""How a workflow reads the outcome of an agent operation (specs/035-stafett-orchestration, D6).

A task of the test takes the place of a Styrmin workflow, and a handler of the
test the place of the agent's handler. Both run on Stafett in memory.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest
from stafett import RunContext
from stafett.testing import running_in_memory

from styrmin_backend.agent.runtime import worker
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    VeleroBackupArguments,
    VeleroBackupResult,
)
from styrmin_backend.orchestration import dispatch
from styrmin_backend.orchestration.run_context import executing
from styrmin_backend.orchestration.tasks import Workflow, tasks

ARGUMENTS = VeleroBackupArguments(
    backup_id=uuid4(), velero_backup_name="styrmin-1", velero_namespace="velero"
)
Operate = Callable[..., Awaitable[Any]]


class _Workflow:
    """Runs one operation in a workflow and keeps the error that it raised."""

    def __init__(self) -> None:
        self.error: dispatch.AgentOperationFailedError | None = None
        self.result: VeleroBackupResult | None = None

    async def __call__(self, ctx: RunContext[Any], operate: Operate) -> None:
        with executing(ctx):
            try:
                self.result = await dispatch.run_agent_operation(
                    AgentOperationKind.VELERO_BACKUP, ARGUMENTS, parent=None
                )
            except dispatch.AgentOperationFailedError as error:
                self.error = error


async def _outcome(
    monkeypatch: pytest.MonkeyPatch, operate: Operate, *, cancel: bool = False
) -> _Workflow:
    workflow = _Workflow()

    async def execute(**_: Any) -> None:
        ctx = dispatch.current_run()
        assert ctx is not None
        await workflow(ctx, operate)

    monkeypatch.setattr(
        "styrmin_backend.workflows.templates.backup.execute_backup_workflow", execute
    )
    monkeypatch.setattr(worker, "execute_operation", operate)
    async with running_in_memory(tasks) as tester:
        run = await tasks.start(
            Workflow.EXECUTE_BACKUP.task, backup_id=uuid4(), deployment_id=uuid4()
        )
        if cancel:
            async with asyncio.timeout(10):
                while not (children := (await tasks.get_tree(run.id)).children):
                    await asyncio.sleep(0.02)
            await tasks.cancel(children[0].run.id)
        await tester.tasks.wait(run.id, 10)
    return workflow


async def test_the_workflow_gets_the_result_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def operate(ctx: Any, kind: AgentOperationKind, arguments: Any) -> Any:
        assert kind is AgentOperationKind.VELERO_BACKUP
        assert arguments == ARGUMENTS
        return VeleroBackupResult(phase="Completed", volume_bytes=42)

    workflow = await _outcome(monkeypatch, operate)

    assert workflow.result == VeleroBackupResult(phase="Completed", volume_bytes=42)


async def test_a_failed_operation_raises_its_code_and_the_redacted_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def operate(*_: Any) -> Any:
        raise worker.AgentOperationError(
            "ACTION_REFUSED", "connect failed: password=hunter2 to https://user:pw@db/x"
        )

    error = (await _outcome(monkeypatch, operate)).error

    assert isinstance(error, RuntimeError)
    assert error.error_code == "ACTION_REFUSED"
    message = str(error)
    assert "velero_backup" in message and "ACTION_REFUSED" in message
    assert "hunter2" not in message and "user:pw" not in message


async def test_an_error_without_a_code_is_a_handler_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def operate(*_: Any) -> Any:
        raise ValueError("no code")

    error = (await _outcome(monkeypatch, operate)).error

    assert error is not None
    assert (error.error_code, error.error) == ("HANDLER_ERROR", "no code")


async def test_a_cancelled_operation_raises_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def operate(*_: Any) -> Any:
        await asyncio.sleep(60)

    error = (await _outcome(monkeypatch, operate, cancel=True)).error

    assert error is not None
    assert error.error_code == "CANCELLED"


async def test_an_operation_needs_a_workflow() -> None:
    with pytest.raises(RuntimeError, match="only inside a workflow"):
        await dispatch.run_agent_operation(
            AgentOperationKind.VELERO_BACKUP, ARGUMENTS, parent=None
        )
