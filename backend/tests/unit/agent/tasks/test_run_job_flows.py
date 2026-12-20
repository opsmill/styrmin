"""The ``run_job`` split (spec 019, research D11; specs/agent-without-prefect T043).

``run_job`` is the INTERNAL flow: it keeps the task callbacks, saves the
environment values in the block ``styrmin-job-<task_id>-env`` and queues a
``run_job_command`` agent operation that carries the variable names only. The
USER flow ``run_job_command`` stays until the Prefect flows are removed.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from styrmin_backend import config
from styrmin_backend.agent.service.kubernetes.exceptions import JobFailedError
from styrmin_backend.agent.tasks import orchestration
from styrmin_backend.agent.tasks.orchestration import (
    RUN_JOB_COMMAND_DEPLOYMENT,
    orchestration_callback,
    run_job,
    run_job_command,
)
from styrmin_backend.agent.tasks.utils import (
    BACKUP_ID_ENV,
    RESTORE_ID_ENV,
    STEP_ID_ENV,
    TASK_ID_ENV,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RunJobCommandArguments,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.workflows.catalogue import PrefectCatalogue
from styrmin_backend.workflows.constants import WorkflowType
from styrmin_backend.workflows.models import PrefectAction
from tests.helpers.step_api import FakeStepApi

Event = tuple[Any, ...]
DEPLOYMENT_ID = uuid4()


def _job(task_id: UUID) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "runtime_class": "kata",
        "env": [{"name": "GREETING", "value": "hello"}],
        "namespace": "styrmin-app",
        "commands": ["sh", "-c", "echo $GREETING"],
        "image": "busybox:1.36",
    }


def _expected_manifest(task_id: UUID) -> dict[str, Any]:
    """The Job manifest ``run_job`` built before the split."""
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "namespace": "styrmin-app",
            "generateName": f"job-run-{task_id}-",
            "labels": {
                "app.kubernetes.io/managed-by": "styrmin",
                orchestration.TASK_ID_LABEL: str(task_id),
            },
        },
        "spec": {
            "ttlSecondsAfterFinished": orchestration._JOB_FINISHED_TTL_SECONDS,
            "template": {
                "spec": {
                    "parallelism": 1,
                    "completions": 1,
                    "restartPolicy": "Never",
                    "runtimeClassName": "kata",
                    "affinity": {
                        "podAffinity": {
                            "requiredDuringSchedulingIgnoredDuringExecution": [
                                {
                                    "labelSelector": {
                                        "matchLabels": {
                                            "helm.neo4j.com/pod_category": "neo4j-instance"
                                        }
                                    },
                                    "topologyKey": "kubernetes.io/hostname",
                                }
                            ]
                        }
                    },
                    "tolerations": [
                        {
                            "effect": "NoExecute",
                            "key": "node.kubernetes.io/not-ready",
                            "operator": "Exists",
                            "tolerationSeconds": 60,
                        },
                        {
                            "effect": "NoExecute",
                            "key": "node.kubernetes.io/unreachable",
                            "operator": "Exists",
                            "tolerationSeconds": 60,
                        },
                    ],
                    "containers": [
                        {
                            "name": "prefect-job",
                            "image": "busybox:1.36",
                            "env": [{"name": "GREETING", "value": "hello"}],
                            "command": ["sh", "-c", "echo $GREETING"],
                        }
                    ],
                }
            },
        },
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

        async def post(self, _url: str, *, headers: dict, json: dict) -> None:
            assert headers == {"Authorization": "Bearer action-token"}
            variables = json["variables"]
            events.append(("callback", variables["stateName"], variables["taskId"]))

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


def test_only_run_job_reports_the_task_state() -> None:
    for hooks in (
        run_job.on_running_hooks,
        run_job.on_completion_hooks,
        run_job.on_failure_hooks,
        run_job.on_crashed_hooks,
        run_job.on_cancellation_hooks,
    ):
        assert hooks == [orchestration_callback]
    assert not any(
        (
            run_job_command.on_running_hooks,
            run_job_command.on_completion_hooks,
            run_job_command.on_failure_hooks,
            run_job_command.on_crashed_hooks,
            run_job_command.on_cancellation_hooks,
        )
    )


def test_catalogue_runs_run_job_internally_and_its_command_as_a_user_flow() -> None:
    catalogue = PrefectCatalogue()

    wrapper = catalogue.get_workflow_definition(PrefectAction.RUN_JOB)
    command = catalogue.get_workflow_definition(PrefectAction.RUN_JOB_COMMAND)

    assert (wrapper.type, wrapper.get_function()) == (WorkflowType.INTERNAL, run_job)
    assert (command.type, command.get_function()) == (
        WorkflowType.USER,
        run_job_command,
    )
    assert command.full_name == RUN_JOB_COMMAND_DEPLOYMENT
    assert "action/run_job_command" in command.tags


# run_job_command (USER)


@pytest.fixture
def step_api(
    monkeypatch: pytest.MonkeyPatch, events: list[Event]
) -> tuple[FakeStepApi, UUID]:
    for name in (BACKUP_ID_ENV, RESTORE_ID_ENV, STEP_ID_ENV):
        monkeypatch.delenv(name, raising=False)
    task_id = uuid4()
    monkeypatch.setattr(config.SETTINGS.agent, "api_token", SecretStr("action-token"))
    monkeypatch.setenv(TASK_ID_ENV, str(task_id))
    monkeypatch.setattr(config.SETTINGS.url, "api", "http://styrmin.test")
    api = FakeStepApi(events)
    api.install(monkeypatch)
    return api, task_id


@pytest.fixture
def kubernetes_job(monkeypatch: pytest.MonkeyPatch, events: list[Event]) -> AsyncMock:
    async def _run(*, manifest: dict, namespace: str) -> None:
        events.append(("kubernetes job", namespace))

    run = AsyncMock(side_effect=_run)
    monkeypatch.setattr(orchestration, "run_kubernetes_job", run)
    return run


async def test_run_job_command_runs_the_job_as_the_command_step(
    step_api: tuple[FakeStepApi, UUID],
    kubernetes_job: AsyncMock,
    events: list[Event],
) -> None:
    api, task_id = step_api

    await run_job_command(**_job(task_id))

    kubernetes_job.assert_awaited_once_with(
        manifest=_expected_manifest(task_id), namespace="styrmin-app"
    )
    assert events == [
        ("STARTED", "command"),
        ("kubernetes job", "styrmin-app"),
        ("SUCCEEDED", "command"),
    ]
    started = api.started("command")
    assert (started["taskId"], started["name"], started["kind"]) == (
        str(task_id),
        "Run the job's command",
        "COMMAND",
    )


async def test_run_job_command_records_a_failed_job_and_raises(
    step_api: tuple[FakeStepApi, UUID],
    kubernetes_job: AsyncMock,
    events: list[Event],
) -> None:
    api, task_id = step_api
    kubernetes_job.side_effect = JobFailedError("Job job-run-1 failed in namespace x")

    with pytest.raises(JobFailedError):
        await run_job_command(**_job(task_id))

    assert events == [("STARTED", "command"), ("FAILED", "command")]
    assert api.failed("command")["error"] == (
        "JobFailedError: Job job-run-1 failed in namespace x"
    )


async def test_run_job_command_records_the_job_output_on_the_command_step(
    step_api: tuple[FakeStepApi, UUID],
    kubernetes_job: AsyncMock,
    events: list[Event],
) -> None:
    api, task_id = step_api
    kubernetes_job.side_effect = JobFailedError(
        "Job job-run-1 failed in namespace x",
        output="Traceback: boom\n",
        truncated=True,
    )

    with pytest.raises(JobFailedError):
        await run_job_command(**_job(task_id))

    assert events == [
        ("STARTED", "command"),
        ("OUTPUT", "command"),
        ("FAILED", "command"),
    ]
    output = next(r for r in api.records if r["event"] == "OUTPUT")
    assert output["stepId"] == str(api.ids["command"])
    assert (output["output"], output["outputTruncated"]) == ("Traceback: boom\n", True)
    assert api.failed("command")["error"] == (
        "JobFailedError: Job job-run-1 failed in namespace x"
    )


async def test_run_job_command_without_runtime_class_keeps_the_default(
    step_api: tuple[FakeStepApi, UUID], kubernetes_job: AsyncMock
) -> None:
    _api, task_id = step_api

    await run_job_command(**{**_job(task_id), "runtime_class": ""})

    assert kubernetes_job.await_args is not None
    manifest = kubernetes_job.await_args.kwargs["manifest"]
    assert manifest["spec"]["template"]["spec"]["runtimeClassName"] is None


def test_build_job_manifest_is_findable_by_id_and_bounded_in_lifetime() -> None:
    """Without an id label and a ``ttlSecondsAfterFinished``, every ``runJob``
    call permanently leaks one more Job (and its pod) in the namespace, since
    nothing in the codebase ever deletes a ``job-run-*`` Job (#634). Per
    ADR-073, the Job must also be selectable by a Styrmin record id label, not
    only by its ``generateName`` prefix."""
    task_id = uuid4()

    manifest = orchestration._build_job_manifest(**_job(task_id))

    labels = manifest["metadata"].get("labels") or {}
    assert str(task_id) in labels.values()
    ttl = manifest["spec"].get("ttlSecondsAfterFinished")
    assert isinstance(ttl, int) and ttl > 0
