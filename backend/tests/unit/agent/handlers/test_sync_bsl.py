"""The ``sync_bsl`` handler (specs/agent-without-prefect T044, T046).

``create`` converges after a partial failure: a second run after a run that
created the credentials Secret but not the Velero location updates the Secret
and creates the location. The keys come only from
``agentOperationCredentials``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from kubernetes_asyncio.client.api_client import ApiException

from styrmin_backend.agent.handlers import sync_bsl as handler
from styrmin_backend.agent.runtime.client import AgentOperationCredentials
from styrmin_backend.agent.service.kubernetes.velero.client import VeleroClient
from styrmin_backend.agent.service.kubernetes.velero.resources import BSL_ID_LABEL
from styrmin_backend.domain.agent_operations import AgentOperationKind

from .conftest import OperationRun

KIND = AgentOperationKind.SYNC_BSL
ACCESS_KEY = "test-access-key-id"
SECRET_KEY = "test-secret-access-key-9c1e"


class FakeCluster:
    """The Secrets and Velero locations of one namespace, kept in memory."""

    def __init__(self) -> None:
        self.secrets: dict[str, dict[str, Any]] = {}
        self.locations: dict[str, dict[str, Any]] = {}
        #: Errors the next location creates raise, in order.
        self.location_create_errors: list[Exception] = []
        self.secret_patches: list[str] = []

    # CoreV1Api

    async def create_namespaced_secret(self, namespace: str, body: Any) -> None:
        name = body["metadata"]["name"]
        if name in self.secrets:
            raise ApiException(status=409, reason="AlreadyExists")
        self.secrets[name] = body

    async def patch_namespaced_secret(
        self, name: str, namespace: str, body: Any
    ) -> None:
        if name not in self.secrets:
            raise ApiException(status=404, reason="NotFound")
        self.secret_patches.append(name)
        self.secrets[name] = {**self.secrets[name], **body}

    async def list_namespaced_secret(
        self, namespace: str, label_selector: str
    ) -> SimpleNamespace:
        return SimpleNamespace(
            items=[
                SimpleNamespace(metadata=SimpleNamespace(name=name))
                for name, body in self.secrets.items()
                if _matches(body, label_selector)
            ]
        )

    async def delete_namespaced_secret(self, name: str, namespace: str) -> None:
        self.secrets.pop(name)

    # CustomObjectsApi

    async def create_namespaced_custom_object(self, **kwargs: Any) -> dict[str, Any]:
        if self.location_create_errors:
            raise self.location_create_errors.pop(0)
        body = kwargs["body"]
        self.locations[body["metadata"]["name"]] = body
        return body

    async def list_namespaced_custom_object(
        self, label_selector: str, **_: Any
    ) -> dict[str, Any]:
        return {
            "items": [
                body
                for body in self.locations.values()
                if _matches(body, label_selector)
            ]
        }

    async def delete_namespaced_custom_object(self, name: str, **_: Any) -> None:
        self.locations.pop(name)


def _matches(body: dict[str, Any], label_selector: str) -> bool:
    key, value = label_selector.split("=")
    return (body["metadata"].get("labels") or {}).get(key) == value


@pytest.fixture
def cluster() -> Iterator[FakeCluster]:
    fake = FakeCluster()

    @asynccontextmanager
    async def _velero_client() -> AsyncIterator[VeleroClient]:
        yield VeleroClient(object())

    with (
        patch("kubernetes_asyncio.client.CoreV1Api", return_value=fake),
        patch("kubernetes_asyncio.client.CustomObjectsApi", return_value=fake),
        patch.object(handler, "velero_client", _velero_client),
    ):
        yield fake


@pytest.fixture
def run(run_operation: OperationRun) -> OperationRun:
    run_operation.api.credential_values = AgentOperationCredentials(
        access_key_id=ACCESS_KEY, secret_access_key=SECRET_KEY
    )
    return run_operation


def _create(bsl_id: str) -> dict[str, Any]:
    return {
        "action": "create",
        "bsl_id": bsl_id,
        "namespace": "styrmin",
        "bucket": "backups",
        "region": "us-east-1",
        "endpoint": "https://s3.example.com",
    }


async def test_create_converges_after_a_partial_failure(
    run: OperationRun, cluster: FakeCluster
) -> None:
    bsl_id = str(uuid4())
    cluster.location_create_errors = [
        ApiException(status=500, reason="Internal Server Error")
    ]

    first = await run(KIND, _create(bsl_id))
    # The first run created the Secret, then failed on the location.
    assert first["succeeded"] is False
    assert list(cluster.secrets) == [f"styrmin-bsl-{bsl_id}-credentials"]
    assert cluster.locations == {}
    run.api.completions.clear()

    second = await run(KIND, _create(bsl_id))

    assert second["succeeded"] is True
    assert cluster.secret_patches == [f"styrmin-bsl-{bsl_id}-credentials"]
    assert list(cluster.locations) == [f"styrmin-bsl-{bsl_id}"]
    location = cluster.locations[f"styrmin-bsl-{bsl_id}"]
    assert location["metadata"]["labels"][BSL_ID_LABEL] == bsl_id


async def test_create_writes_the_keys_from_the_credentials(
    run: OperationRun, cluster: FakeCluster
) -> None:
    bsl_id = str(uuid4())

    completion = await run(KIND, _create(bsl_id))

    assert completion["succeeded"] is True
    secret = cluster.secrets[f"styrmin-bsl-{bsl_id}-credentials"]
    cloud = secret["stringData"]["cloud"]
    assert f"aws_access_key_id = {ACCESS_KEY}" in cloud
    assert f"aws_secret_access_key = {SECRET_KEY}" in cloud


async def test_create_does_nothing_when_the_location_exists(
    run: OperationRun, cluster: FakeCluster
) -> None:
    bsl_id = str(uuid4())
    await run(KIND, _create(bsl_id))
    run.api.completions.clear()
    cluster.secret_patches.clear()

    completion = await run(KIND, _create(bsl_id))

    assert completion["succeeded"] is True
    assert cluster.secret_patches == []
    assert len(cluster.locations) == 1


async def test_a_failure_never_carries_the_keys(
    run: OperationRun, cluster: FakeCluster
) -> None:
    """FR-019: an error that quotes a key is redacted before it is sent."""
    cluster.location_create_errors = [RuntimeError(f"refused key {SECRET_KEY}")]

    completion = await run(KIND, _create(str(uuid4())))

    assert completion["succeeded"] is False
    assert SECRET_KEY not in completion["error"]


async def test_update_credentials_patches_the_secret_of_the_location(
    run: OperationRun, cluster: FakeCluster
) -> None:
    bsl_id = str(uuid4())
    await run(KIND, _create(bsl_id))
    run.api.completions.clear()

    completion = await run(
        KIND,
        {"action": "update_credentials", "bsl_id": bsl_id, "namespace": "styrmin"},
    )

    assert completion["succeeded"] is True
    assert cluster.secret_patches == [f"styrmin-bsl-{bsl_id}-credentials"]


async def test_delete_removes_the_location_and_its_secret(
    run: OperationRun, cluster: FakeCluster
) -> None:
    bsl_id = str(uuid4())
    await run(KIND, _create(bsl_id))
    run.api.completions.clear()

    completion = await run(
        KIND, {"action": "delete", "bsl_id": bsl_id, "namespace": "styrmin"}
    )

    assert completion["succeeded"] is True
    assert cluster.secrets == {}
    assert cluster.locations == {}
