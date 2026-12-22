"""``write_styrmin_deployment`` leaves a later instance in place and says why (#386).

Moved from the tests of the removed Prefect flows ``*_instance_crd``
(specs/agent-without-prefect T086): the agent handlers write the
StyrminDeployment with the same helper.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from kubernetes_asyncio.client.api_client import ApiException

from styrmin_backend.agent.handlers import styrmin_deployment_write as write
from styrmin_backend.agent.handlers.styrmin_deployment_write import KeptInstance
from styrmin_backend.agent.steps.reporter import ReportedStep, StepRecorder
from styrmin_backend.domain.models import StepEvent
from styrmin_backend.operator.config import ANNOTATION_INSTANCE_SEQUENCE

NAMESPACE = "styrmin-app"
NEWER = KeptInstance(instance_id="newer-instance", sequence=8, resource_uid="uid-1")


class _Recorder(StepRecorder):
    def __init__(self) -> None:
        self.events: list[tuple[StepEvent, dict[str, Any] | None]] = []

    @property
    def enabled(self) -> bool:
        return True

    async def _send(
        self,
        event: StepEvent,
        *,
        key: str | None = None,
        step_id: UUID | None = None,
        fields: dict[str, Any] | None = None,
        at: Any = None,
    ) -> UUID | None:
        self.events.append((event, fields))
        return step_id


def _body(sequence: int) -> dict[str, Any]:
    return {
        "metadata": {
            "name": NAMESPACE,
            "annotations": {ANNOTATION_INSTANCE_SEQUENCE: str(sequence)},
        },
        "spec": {"instanceId": "older-instance"},
    }


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> dict[str, AsyncMock]:
    mocks = {
        "apply_kubernetes_namespace": AsyncMock(),
        "apply_styrmin_deployment_crd": AsyncMock(return_value=None),
        "create_event": AsyncMock(),
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(write, name, mock)
    return mocks


async def _write(recorder: _Recorder, sequence: int = 7) -> bool:
    return await write.write_styrmin_deployment(
        recorder,
        ReportedStep(key="resource:styrmindeployment", id=uuid4()),
        body=_body(sequence),
        namespace=NAMESPACE,
        namespace_labels={"styrmin.io/environment": "dev"},
    )


async def test_the_namespace_is_created_with_its_labels_before_the_write(
    cluster: dict[str, AsyncMock],
) -> None:
    recorder = _Recorder()

    assert await _write(recorder) is True

    cluster["apply_kubernetes_namespace"].assert_awaited_once_with(
        namespace=NAMESPACE, labels={"styrmin.io/environment": "dev"}
    )
    assert recorder.events == []
    cluster["create_event"].assert_not_awaited()


async def test_a_newer_instance_is_kept_and_the_step_and_an_event_say_why(
    cluster: dict[str, AsyncMock],
) -> None:
    cluster["apply_styrmin_deployment_crd"].return_value = NEWER
    recorder = _Recorder()

    assert await _write(recorder) is False

    message = (
        f"Left StyrminDeployment {NAMESPACE}/{NAMESPACE} unchanged: it holds instance "
        "newer-instance (sequence 8) of a later change. This task's instance is "
        "older-instance (sequence 7)."
    )
    assert recorder.events == [
        (StepEvent.OUTPUT, {"output": message, "outputTruncated": False})
    ]
    kwargs = cluster["create_event"].await_args.kwargs
    involved = kwargs["involved_object"]
    assert (involved.kind, involved.name, involved.namespace, involved.uid) == (
        "StyrminDeployment",
        NAMESPACE,
        NAMESPACE,
        "uid-1",
    )
    assert (kwargs["reason"], kwargs["message"]) == ("NewerInstanceKept", message)


async def test_a_failed_event_write_does_not_fail_the_write(
    cluster: dict[str, AsyncMock],
) -> None:
    cluster["apply_styrmin_deployment_crd"].return_value = NEWER
    cluster["create_event"].side_effect = ApiException(status=403, reason="Forbidden")
    recorder = _Recorder()

    assert await _write(recorder) is False

    assert [event for event, _ in recorder.events] == [StepEvent.OUTPUT]
