"""The ``run_job_command`` handler (specs/agent-without-prefect T043, T046).

The Job has a fixed name built from the task id (FR-027), a second run finds it
and fails instead of running the command again, and the environment values come
only from ``agentOperationCredentials`` (critique E2, FR-019).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from kubernetes_asyncio.client.api_client import ApiException
from pydantic import ValidationError

from styrmin_backend.agent.handlers import run_job_command as handler
from styrmin_backend.agent.handlers.job_manifest import (
    TASK_ID_LABEL,
    build_job_manifest,
)
from styrmin_backend.agent.runtime.client import AgentOperationCredentials
from styrmin_backend.agent.service.kubernetes.exceptions import JobFailedError
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RunJobCommandArguments,
)

from .conftest import OperationRun

KIND = AgentOperationKind.RUN_JOB_COMMAND
SECRET_VALUE = "not-a-real-password-7f3a"


def _arguments(task_id: UUID, **changes: Any) -> dict[str, Any]:
    return {
        "task_id": str(task_id),
        "namespace": "styrmin-app",
        "image": "busybox:1.36",
        "commands": ["sh", "-c", "echo $GREETING"],
        "runtime_class": "kata",
        "env_names": ["GREETING"],
        **changes,
    }


@pytest.fixture
def kubernetes_job(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    run = AsyncMock()
    monkeypatch.setattr(handler, "run_kubernetes_job", run)
    return run


@pytest.fixture
def run(run_operation: OperationRun) -> OperationRun:
    run_operation.api.credential_values = AgentOperationCredentials(
        env=[{"name": "GREETING", "value": SECRET_VALUE}]
    )
    return run_operation


async def test_the_job_is_named_after_the_task_and_labelled_with_its_id(
    run: OperationRun, kubernetes_job: AsyncMock
) -> None:
    task_id = uuid4()

    completion = await run(KIND, _arguments(task_id))

    assert completion["succeeded"] is True
    assert kubernetes_job.await_args is not None
    manifest = kubernetes_job.await_args.kwargs["manifest"]
    metadata = manifest["metadata"]
    assert metadata["name"] == f"job-run-{task_id}"
    assert "generateName" not in metadata
    assert metadata["labels"]["styrmin.io/task-id"] == str(task_id)
    assert kubernetes_job.await_args.kwargs["namespace"] == "styrmin-app"
    assert run.step_events() == [("STARTED", "command"), ("SUCCEEDED", "command")]


async def test_an_existing_job_of_the_task_fails_the_operation(
    run: OperationRun, kubernetes_job: AsyncMock
) -> None:
    """FR-027: a second run of the task finds its Job and does not run the command again."""
    task_id = uuid4()
    kubernetes_job.side_effect = ApiException(status=409, reason="Conflict")

    completion = await run(KIND, _arguments(task_id))

    assert completion["succeeded"] is False
    assert completion["error_code"] == "JOB_RUN_ALREADY_EXISTS"
    assert f"job-run-{task_id}" in completion["error"]
    kubernetes_job.assert_awaited_once()
    assert run.step_events() == [("STARTED", "command"), ("FAILED", "command")]


async def test_another_kubernetes_error_is_not_reported_as_an_existing_job(
    run: OperationRun, kubernetes_job: AsyncMock
) -> None:
    kubernetes_job.side_effect = ApiException(status=403, reason="Forbidden")

    completion = await run(KIND, _arguments(uuid4()))

    assert completion["succeeded"] is False
    assert completion["error_code"] == "HANDLER_ERROR"


async def test_the_environment_values_come_from_the_credentials(
    run: OperationRun, kubernetes_job: AsyncMock
) -> None:
    await run(KIND, _arguments(uuid4()))

    assert kubernetes_job.await_args is not None
    manifest = kubernetes_job.await_args.kwargs["manifest"]
    (container,) = manifest["spec"]["template"]["spec"]["containers"]
    assert container["env"] == [{"name": "GREETING", "value": SECRET_VALUE}]


def test_the_arguments_cannot_carry_environment_values() -> None:
    """Critique E2: an ``env`` with values is refused when the operation is created."""
    with pytest.raises(ValidationError):
        RunJobCommandArguments.model_validate(
            _arguments(uuid4(), env=[{"name": "GREETING", "value": SECRET_VALUE}])
        )


async def test_credentials_for_other_variables_fail_the_operation(
    run: OperationRun, kubernetes_job: AsyncMock
) -> None:
    run.api.credential_values = AgentOperationCredentials(
        env=[{"name": "OTHER", "value": SECRET_VALUE}]
    )

    completion = await run(KIND, _arguments(uuid4()))

    assert completion["succeeded"] is False
    assert completion["error_code"] == "AGENT_CREDENTIALS_UNAVAILABLE"
    assert SECRET_VALUE not in completion["error"]
    kubernetes_job.assert_not_awaited()


async def test_without_variables_no_credentials_are_read(
    run: OperationRun, kubernetes_job: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials = AsyncMock()
    monkeypatch.setattr(run.api, "credentials", credentials)

    completion = await run(KIND, _arguments(uuid4(), env_names=[]))

    assert completion["succeeded"] is True
    credentials.assert_not_awaited()
    assert kubernetes_job.await_args is not None
    manifest = kubernetes_job.await_args.kwargs["manifest"]
    assert manifest["spec"]["template"]["spec"]["containers"][0]["env"] == []


async def test_a_failed_job_records_its_output_without_the_values(
    run: OperationRun, kubernetes_job: AsyncMock
) -> None:
    """FR-019: the output and the error are redacted with the operation's values."""
    kubernetes_job.side_effect = JobFailedError(
        "Job failed", output=f"greeting is {SECRET_VALUE}\n", truncated=False
    )

    completion = await run(KIND, _arguments(uuid4()))

    assert completion["succeeded"] is False
    assert run.step_events() == [
        ("STARTED", "command"),
        ("OUTPUT", "command"),
        ("FAILED", "command"),
    ]
    output = next(step["output"] for step in run.api.steps if step["output"])
    assert SECRET_VALUE not in output
    assert "greeting is" in output


def test_the_job_is_findable_by_id_and_bounded_in_lifetime() -> None:
    """Nothing deletes a ``job-run-*`` Job, so it needs a ttl and an id label (#634, ADR-073)."""
    task_id = uuid4()

    manifest = build_job_manifest(
        task_id=task_id,
        runtime_class="kata",
        env=[],
        namespace="styrmin-app",
        commands=["true"],
        image="busybox:1.36",
    )

    assert manifest["metadata"]["labels"][TASK_ID_LABEL] == str(task_id)
    ttl = manifest["spec"].get("ttlSecondsAfterFinished")
    assert isinstance(ttl, int) and ttl > 0
    assert manifest["spec"]["template"]["spec"]["runtimeClassName"] == "kata"


def test_a_job_without_runtime_class_keeps_the_default() -> None:
    manifest = build_job_manifest(
        task_id=uuid4(),
        runtime_class=None,
        env=[],
        namespace="styrmin-app",
        commands=["true"],
        image="busybox:1.36",
    )

    assert manifest["spec"]["template"]["spec"]["runtimeClassName"] is None


def test_a_job_uses_the_image_that_the_node_already_has() -> None:
    """A ``latest`` image is not pulled for each Job, so a Job runs without the registry."""
    manifest = build_job_manifest(
        task_id=uuid4(),
        runtime_class=None,
        env=[],
        namespace="styrmin-app",
        commands=["true"],
        image="registry.opsmill.io/opsmill/styrmin:latest",
    )

    (container,) = manifest["spec"]["template"]["spec"]["containers"]
    assert container["imagePullPolicy"] == "IfNotPresent"
