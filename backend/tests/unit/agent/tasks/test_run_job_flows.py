"""The ``run_job`` flow (spec 019, research D11; specs/agent-without-prefect T043).

``run_job`` runs on the task-worker: it keeps the task callbacks, saves the
environment values in the block ``styrmin-job-<task_id>-env`` and queues a
``run_job_command`` agent operation that carries the variable names only. The
agent runs the Job (``agent/handlers/run_job_command.py``).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest

from styrmin_backend.agent.tasks import orchestration
from styrmin_backend.agent.tasks.orchestration import (
    orchestration_callback,
    run_job,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RunJobCommandArguments,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.workflows.catalogue import PrefectCatalogue
from styrmin_backend.workflows.constants import WorkflowType
from styrmin_backend.workflows.models import PrefectAction

Event = tuple[Any, ...]
DEPLOYMENT_ID = uuid4()


#: What the server answers when it records the posted task state.
_CALLBACK_RECORDED = httpx.Response(
    200, json={"data": {"callback": {"message": "ok", "success": True}}}
)


def _job(task_id: UUID) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "runtime_class": "kata",
        "env": [{"name": "GREETING", "value": "hello"}],
        "namespace": "styrmin-app",
        "commands": ["sh", "-c", "echo $GREETING"],
        "image": "busybox:1.36",
    }


@pytest.fixture
def events() -> list[Event]:
    return []


# run_job (INTERNAL)


@pytest.fixture
def wrapper(monkeypatch: pytest.MonkeyPatch, events: list[Event]) -> SimpleNamespace:
    """Mocks of the token, the command flow, the step writes and the task callback."""

    @asynccontextmanager
    async def _action_api_token():
        events.append(("token created",))
        try:
            yield "action-token"
        finally:
            events.append(("token revoked",))

    async def _run_command(kind, arguments, **kwargs: Any) -> None:
        events.append(("agent operation", kind.value))

    async def _save_env(task_id: UUID, env: list[dict]) -> None:
        events.append(("env saved", task_id))

    async def _delete_env(task_id: UUID) -> None:
        events.append(("env deleted", task_id))

    async def _fail_open_steps(parent: StepParent, message: str) -> None:
        events.append(("open steps failed", parent, message))

    class _CallbackClient:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self) -> _CallbackClient:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def post(self, _url: str, *, headers: dict, json: dict) -> httpx.Response:
            assert headers == {"Authorization": "Bearer action-token"}
            variables = json["variables"]
            events.append(("callback", variables["stateName"], variables["taskId"]))
            return _CALLBACK_RECORDED

    run_command = AsyncMock(side_effect=_run_command)
    fail_open = AsyncMock(side_effect=_fail_open_steps)
    monkeypatch.setattr(orchestration, "action_api_token", _action_api_token)
    monkeypatch.setattr(orchestration, "run_agent_operation", run_command)
    monkeypatch.setattr(orchestration, "save_job_env", _save_env)
    monkeypatch.setattr(orchestration, "delete_job_env", _delete_env)
    monkeypatch.setattr(
        orchestration, "_task_deployment_id", AsyncMock(return_value=DEPLOYMENT_ID)
    )
    monkeypatch.setattr(orchestration, "fail_open_steps", fail_open)
    monkeypatch.setattr(
        orchestration, "httpx", SimpleNamespace(AsyncClient=_CallbackClient)
    )
    return SimpleNamespace(run_command=run_command, fail_open=fail_open)


async def test_run_job_queues_the_command_with_the_variable_names_only(
    wrapper: SimpleNamespace, events: list[Event]
) -> None:
    task_id = uuid4()

    await run_job(**_job(task_id))

    wrapper.run_command.assert_awaited_once_with(
        AgentOperationKind.RUN_JOB_COMMAND,
        RunJobCommandArguments(
            task_id=task_id,
            namespace="styrmin-app",
            image="busybox:1.36",
            commands=["sh", "-c", "echo $GREETING"],
            runtime_class="kata",
            env_names=["GREETING"],
        ),
        parent=StepParent.of_task(task_id),
        deployment_id=DEPLOYMENT_ID,
    )
    wrapper.fail_open.assert_not_awaited()
    assert events == [
        ("token created",),
        ("callback", "Running", str(task_id)),
        ("token revoked",),
        ("env saved", task_id),
        ("agent operation", "run_job_command"),
        ("env deleted", task_id),
        ("token created",),
        ("callback", "Completed", str(task_id)),
        ("token revoked",),
    ]


async def test_run_job_fails_open_steps_before_raising(
    wrapper: SimpleNamespace, events: list[Event]
) -> None:
    task_id = uuid4()
    error = RuntimeError("Deployment flow run 42 crashed: pod evicted")
    wrapper.run_command.side_effect = error

    with pytest.raises(RuntimeError, match="pod evicted"):
        await run_job(**_job(task_id))

    wrapper.fail_open.assert_awaited_once_with(StepParent.of_task(task_id), str(error))
    assert events == [
        ("token created",),
        ("callback", "Running", str(task_id)),
        ("token revoked",),
        ("env saved", task_id),
        ("open steps failed", StepParent.of_task(task_id), str(error)),
        ("env deleted", task_id),
        ("token created",),
        ("callback", "Failed", str(task_id)),
        ("token revoked",),
    ]


def test_run_job_reports_the_task_state() -> None:
    for hooks in (
        run_job.on_running_hooks,
        run_job.on_completion_hooks,
        run_job.on_failure_hooks,
        run_job.on_crashed_hooks,
        run_job.on_cancellation_hooks,
    ):
        assert hooks == [orchestration_callback]


def test_catalogue_runs_run_job_on_the_task_worker_and_has_no_command_flow() -> None:
    catalogue = PrefectCatalogue()

    wrapper = catalogue.get_workflow_definition(PrefectAction.RUN_JOB)

    assert (wrapper.type, wrapper.get_function()) == (WorkflowType.INTERNAL, run_job)
    assert not hasattr(PrefectAction, "RUN_JOB_COMMAND")
    assert {workflow.type for workflow in catalogue.workflows} == {
        WorkflowType.INTERNAL
    }
