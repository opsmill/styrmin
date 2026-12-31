"""``execute_commands`` writes the Job's output to the hook step (#372).

Moved from the tests of the removed Prefect primitive (specs/agent-without-prefect
T087): the agent's primitive keeps the same output rules. The Job runs as the
component of the selected profile; its output, or the end of a failed Job's
output, is written to the hook step.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from styrmin_backend.agent.actions import primitives as module
from styrmin_backend.agent.actions.monty_host import HookOutput
from styrmin_backend.agent.actions.primitives import HookPrimitives, OperationTargets
from styrmin_backend.agent.profiles import ComponentProfile, InstanceProfile
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.service.kubernetes.exceptions import (
    JobFailedError,
    JobOutputUnreadableError,
)
from styrmin_backend.agent.service.kubernetes.job_logs import JobOutput
from tests.unit.agent.handlers.instance_fakes import make_context

PROFILE = ComponentProfile(
    image="registry.example/app:2.0",
    images=["registry.example/app:2.0", "registry.example/proxy:1.0"],
    env=[{"name": "MODE", "value": "b"}],
    labels={"app": "server"},
    serviceAccountName="app",
)


class Recorder:
    def __init__(self) -> None:
        self.outputs: list[tuple[UUID | None, str, bool]] = []

    async def record_output(
        self, step_id: UUID | None, output: str, truncated: bool = False
    ) -> None:
        self.outputs.append((step_id, output, truncated))


@pytest.fixture
def kube(monkeypatch: pytest.MonkeyPatch) -> dict[str, AsyncMock]:
    mocks = {
        "run_job": AsyncMock(),
        "read_job_output_tail": AsyncMock(
            return_value=JobOutput(text="migrated\n", truncated=False)
        ),
        "check_secret_references": AsyncMock(),
    }
    monkeypatch.setattr(module.kubernetes, "run_job", mocks["run_job"])
    monkeypatch.setattr(
        module.job_logs, "read_job_output_tail", mocks["read_job_output_tail"]
    )
    monkeypatch.setattr(
        module.profiles, "check_secret_references", mocks["check_secret_references"]
    )
    return mocks


def _primitives(recorder: Recorder, step_id: UUID) -> HookPrimitives:
    instance = make_context("2.0.0", uuid4())
    targets = OperationTargets(
        instance=instance,
        target_profile=InstanceProfile(
            instance_id=str(uuid4()),
            captured_at=datetime(2026, 12, 1, tzinfo=UTC),
            components={"server": PROFILE},
        ),
    )
    return HookPrimitives(
        cast(OperationContext, object()),
        targets,
        HookOutput(cast(Any, recorder), step_id),
    )


async def test_the_job_runs_as_the_component_and_its_output_reaches_the_step(
    kube: dict[str, AsyncMock],
) -> None:
    recorder, step_id = Recorder(), uuid4()
    primitives = _primitives(recorder, step_id)

    output = await primitives.execute_commands("server", ["migrate"])

    assert output == "migrated\n"
    assert recorder.outputs == [(step_id, "migrated\n", False)]
    body = kube["run_job"].await_args.kwargs["body"]
    (container,) = body["spec"]["template"]["spec"]["containers"]
    assert (container["image"], container["command"], container["env"]) == (
        PROFILE.image,
        ["migrate"],
        PROFILE.env,
    )
    assert body["spec"]["backoffLimit"] == 0
    assert body["metadata"]["labels"][module.kubernetes.ACTION_JOB_LABEL] == "true"
    assert body["spec"]["template"]["spec"]["serviceAccountName"] == "app"


async def test_a_failed_job_writes_its_output_to_the_step_then_fails_the_hook(
    kube: dict[str, AsyncMock],
) -> None:
    recorder, step_id = Recorder(), uuid4()
    kube["run_job"].side_effect = JobFailedError(
        "Job x failed in namespace y", output="step-output-1\nstep-output-2\n"
    )

    with pytest.raises(RuntimeError, match="Job x failed in namespace y"):
        await _primitives(recorder, step_id).execute_commands("server", ["migrate"])

    assert recorder.outputs == [(step_id, "step-output-1\nstep-output-2\n", False)]
    kube["read_job_output_tail"].assert_not_awaited()


async def test_output_that_cannot_be_read_is_named_on_the_step(
    kube: dict[str, AsyncMock],
) -> None:
    recorder, step_id = Recorder(), uuid4()
    kube["read_job_output_tail"].side_effect = JobOutputUnreadableError("pod gone")

    output = await _primitives(recorder, step_id).execute_commands(
        "server", ["migrate"]
    )

    assert output == ""
    assert recorder.outputs == [
        (step_id, "The output of the Job could not be read: pod gone\n", False)
    ]


async def test_an_empty_command_list_is_refused_before_a_job_is_created(
    kube: dict[str, AsyncMock],
) -> None:
    with pytest.raises(ValueError, match="non-empty list of strings"):
        await _primitives(Recorder(), uuid4()).execute_commands("server", [])

    kube["run_job"].assert_not_awaited()


async def test_the_images_list_the_component_container_first(
    kube: dict[str, AsyncMock],
) -> None:
    images = await _primitives(Recorder(), uuid4()).get_component_images("server")

    assert images == PROFILE.images
