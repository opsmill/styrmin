"""An in-memory cluster for the tests of the ``velero_backup`` and ``velero_restore`` handlers.

The Velero objects and the target namespace live in memory. Every call that
changes or reads something appends to the fake agent API's ``timeline``, so a
test can check the order of checkpoints and calls.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from kubernetes_asyncio.client import ApiException

from styrmin_backend.agent.handlers import velero_backup, velero_common, velero_restore
from styrmin_backend.operator import restore_recovery
from tests.helpers.agent_api import FakeAgentApi

VELERO_NAMESPACE = "styrmin"
BACKUP_NAME = "backup-a"
RESTORE_NAME = "restore-a"
TARGET_NAMESPACE = f"styrmin-{uuid4()}"
BACKUP_BODY = {
    "apiVersion": "velero.io/v1",
    "kind": "Backup",
    "metadata": {"name": BACKUP_NAME, "namespace": VELERO_NAMESPACE},
    "spec": {"includedNamespaces": [TARGET_NAMESPACE]},
}
RESTORE_BODY = {
    "apiVersion": "velero.io/v1",
    "kind": "Restore",
    "metadata": {"name": RESTORE_NAME, "namespace": VELERO_NAMESPACE},
    "spec": {"backupName": BACKUP_NAME},
}


class FakeCluster:
    """The Velero objects and the target namespace, kept in memory.

    Every call that changes or reads something appends to the agent API's
    timeline, so a test can check the order of checkpoints and calls.
    """

    def __init__(self, api: FakeAgentApi) -> None:
        self.api = api
        self.backups: dict[str, dict[str, Any]] = {}
        self.restores: dict[str, dict[str, Any]] = {}
        self.namespace_present = True
        #: Set when the namespace has a ``deletionTimestamp``.
        self.namespace_deletion_timestamp: str | None = None
        #: The status phase of the restored ``StyrminDeployment``; None when absent.
        self.styrmin_deployment_phase: str | None = None
        #: The phase Velero ends a backup or restore in.
        self.final_phase = "Completed"
        self.failure_reason: str | None = None
        self.recovery_error: Exception | None = None
        self.bsl_names: dict[str, str] = {}
        self.marked_failed: list[tuple[str, str]] = []

    def _log(self, entry: str) -> None:
        self.api.timeline.append(entry)

    def _final_status(self) -> dict[str, Any]:
        status: dict[str, Any] = {"phase": self.final_phase}
        if self.final_phase == "Completed":
            status["expiration"] = "2027-01-01T00:00:00Z"
        if self.failure_reason:
            status["failureReason"] = self.failure_reason
        return status


class FakeVelero:
    """Stands in for ``VeleroClient``."""

    def __init__(self, cluster: FakeCluster) -> None:
        self.cluster = cluster

    async def get_bsl_name(self, bsl_id: str, namespace: str) -> str:
        return self.cluster.bsl_names[bsl_id]

    async def create_backup_from_dict(self, body: dict[str, Any]) -> dict[str, Any]:
        self.cluster._log("create backup")
        self.cluster.backups[body["metadata"]["name"]] = {**body, "status": {}}
        return body

    async def find_backup(
        self, backup_id: str, namespace: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return self.cluster.backups.get(name or BACKUP_NAME)

    async def get_backup(self, name: str, namespace: str) -> dict[str, Any]:
        return self.cluster.backups[name]

    async def poll_backup_status(
        self, name: str, namespace: str, timeout: int, interval: int, on_poll: Any
    ) -> dict[str, Any]:
        self.cluster._log("poll backup")
        backup = self.cluster.backups[name]
        backup["status"] = self.cluster._final_status()
        await on_poll(backup)
        return backup

    async def list_pod_volume_backups(
        self, namespace: str, backup_name: str
    ) -> list[dict[str, Any]]:
        return [
            {
                "spec": {"pod": {"namespace": TARGET_NAMESPACE, "name": "db-0"}},
                "status": {"phase": "Completed", "progress": {"totalBytes": 2048}},
            }
        ]

    async def create_restore_from_dict(self, body: dict[str, Any]) -> dict[str, Any]:
        self.cluster._log("create restore")
        self.cluster.restores[body["metadata"]["name"]] = {**body, "status": {}}
        return body

    async def find_restore(
        self, restore_id: str, namespace: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return self.cluster.restores.get(name or RESTORE_NAME)

    async def get_restore(self, name: str, namespace: str) -> dict[str, Any]:
        return self.cluster.restores[name]

    async def poll_restore_status(
        self, name: str, namespace: str, timeout: int, interval: int
    ) -> dict[str, Any]:
        self.cluster._log("poll restore")
        restore = self.cluster.restores[name]
        restore["status"] = self.cluster._final_status()
        return restore


class FakeCoreV1:
    """Stands in for ``CoreV1Api``: the target namespace and the pods' components."""

    def __init__(self, cluster: FakeCluster) -> None:
        self.cluster = cluster

    async def delete_namespace(self, name: str) -> None:
        self.cluster._log("delete namespace")
        if not self.cluster.namespace_present:
            raise ApiException(status=404, reason="NotFound")
        self.cluster.namespace_present = False

    async def read_namespace(self, name: str) -> SimpleNamespace:
        if not self.cluster.namespace_present:
            raise ApiException(status=404, reason="NotFound")
        if self.cluster.namespace_deletion_timestamp is not None:
            # A terminating namespace is gone by the next read.
            self.cluster.namespace_present = False
        return SimpleNamespace(
            metadata=SimpleNamespace(
                deletion_timestamp=self.cluster.namespace_deletion_timestamp
            ),
            status=SimpleNamespace(phase="Active"),
        )

    async def list_namespaced_pod(
        self, namespace: str, label_selector: str
    ) -> SimpleNamespace:
        return SimpleNamespace(
            items=[
                SimpleNamespace(
                    metadata=SimpleNamespace(
                        name="db-0", labels={"styrmin/component": "database"}
                    )
                )
            ]
        )


@contextmanager
def fake_velero_cluster(api: FakeAgentApi) -> Iterator[FakeCluster]:
    """Patch the Velero handlers onto an in-memory cluster that logs to ``api``."""
    fake = FakeCluster(api)

    @asynccontextmanager
    async def _kubernetes_api() -> AsyncIterator[object]:
        yield object()

    async def _mark_restoring(api_client: Any, namespace: str, name: str) -> None:
        fake._log("mark restoring")

    async def _reapply(api_client: Any, namespace: str, name: str, *args: Any) -> None:
        fake._log("reapply")
        if fake.recovery_error is not None:
            raise fake.recovery_error

    async def _mark_failed(
        api_client: Any, namespace: str, name: str, message: str
    ) -> None:
        fake._log("mark failed")
        fake.marked_failed.append((name, message))

    async def _read_status_phase(
        api_client: Any, namespace: str, name: str
    ) -> str | None:
        return fake.styrmin_deployment_phase

    with (
        patch.object(velero_common, "kubernetes_api", _kubernetes_api),
        patch.object(
            velero_backup, "VeleroClient", lambda api_client: FakeVelero(fake)
        ),
        patch.object(
            velero_restore, "VeleroClient", lambda api_client: FakeVelero(fake)
        ),
        patch.object(
            velero_backup.k8s_client, "CoreV1Api", lambda api_client: FakeCoreV1(fake)
        ),
        patch.object(restore_recovery, "mark_restoring", _mark_restoring),
        patch.object(restore_recovery, "reapply_and_finalize", _reapply),
        patch.object(restore_recovery, "reapply_with_counterpart_identity", _reapply),
        patch.object(restore_recovery, "mark_failed", _mark_failed),
        patch.object(restore_recovery, "read_status_phase", _read_status_phase),
    ):
        yield fake


def order_of(api: FakeAgentApi) -> list[str]:
    """The checkpoints and cluster calls, without the step events."""
    return [
        entry
        for entry in api.timeline
        if not entry.startswith(("STARTED ", "SUCCEEDED ", "FAILED ", "OUTPUT "))
    ]


def backup_arguments(**overrides: Any) -> dict[str, Any]:
    return {
        "backup_id": str(uuid4()),
        "velero_backup_name": BACKUP_NAME,
        "velero_namespace": VELERO_NAMESPACE,
        "components": ["database"],
        **overrides,
    }


def restore_arguments(**overrides: Any) -> dict[str, Any]:
    return {
        "restore_id": str(uuid4()),
        "velero_restore_name": RESTORE_NAME,
        "velero_namespace": VELERO_NAMESPACE,
        "target_namespace": TARGET_NAMESPACE,
        **overrides,
    }
