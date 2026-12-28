"""The operator captures the component profile of an instance once its release is Ready (T056).

``capture_profile_on_ready`` reads the instance and its components from the
StyrminDeployment spec and calls ``capture_profile``; a failure is logged and
does not hold the deployment back (research R8).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest

from styrmin_backend.agent import profiles as profiles_module
from styrmin_backend.operator import kubernetes as operator_kubernetes
from styrmin_backend.operator.handlers.helmrelease import capture_profile_on_ready

from tests.unit.counterpart_crd_fixtures import make_context

NAMESPACE = "styrmin-deployment"


class _Logger:
    def __init__(self) -> None:
        self.exceptions: list[tuple[Any, ...]] = []

    def exception(self, *args: Any, **_: Any) -> None:
        self.exceptions.append(args)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> object:
    sentinel = object()

    @asynccontextmanager
    async def _client():
        yield sentinel

    monkeypatch.setattr(operator_kubernetes, "get_kubernetes_client", _client)
    return sentinel


def _spec(instance_id: Any) -> dict[str, Any]:
    context = make_context(
        deployment_id=uuid4(),
        namespace=NAMESPACE,
        release_reference="rel",
        instance_id=instance_id,
    )
    return {
        "instanceId": str(instance_id) if instance_id else None,
        "context": context.model_dump(mode="json", exclude_none=True),
    }


async def test_capture_reads_the_instance_and_components_from_the_spec(
    monkeypatch: pytest.MonkeyPatch, client: object
) -> None:
    calls: list[tuple[Any, ...]] = []
    workloads = [profiles_module.ComponentWorkload("server", "app=server", "server")]

    async def _capture(instance_id, namespace, components, client):  # noqa: ANN001
        calls.append((instance_id, namespace, components, client))

    monkeypatch.setattr(profiles_module, "capture_profile", _capture)
    monkeypatch.setattr(profiles_module, "component_workloads", lambda _c: workloads)
    instance_id = uuid4()
    logger = _Logger()

    await capture_profile_on_ready(
        crd_spec=_spec(instance_id), namespace=NAMESPACE, logger=logger
    )

    assert calls == [(str(instance_id), NAMESPACE, workloads, client)]
    assert logger.exceptions == []


async def test_a_spec_without_an_instance_captures_nothing(
    monkeypatch: pytest.MonkeyPatch,
    client: object,  # noqa: ARG001
) -> None:
    async def _capture(*_a: Any, **_k: Any) -> None:
        raise AssertionError("no capture without an instance id")

    monkeypatch.setattr(profiles_module, "capture_profile", _capture)

    await capture_profile_on_ready(
        crd_spec={"context": {}}, namespace=NAMESPACE, logger=_Logger()
    )


async def test_a_failed_capture_is_logged_and_not_raised(
    monkeypatch: pytest.MonkeyPatch,
    client: object,  # noqa: ARG001
) -> None:
    async def _capture(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("API server unavailable")

    monkeypatch.setattr(profiles_module, "capture_profile", _capture)
    logger = _Logger()

    await capture_profile_on_ready(
        crd_spec=_spec(uuid4()), namespace=NAMESPACE, logger=logger
    )

    assert len(logger.exceptions) == 1
