"""The ``velero_backup`` and ``velero_restore`` handlers (specs/agent-without-prefect T069).

Each handler records a checkpoint before each call that creates or deletes
something in the cluster, and the following one after it confirms the
result, in the order of ``contracts/operation-kinds.md``. The handler returns
its result as the operation's result. A resumed run reports what it observes
and starts at the stage the server names.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from kubernetes_asyncio.client import ApiException

from styrmin_backend.agent.handlers import velero_backup, velero_common, velero_restore
from styrmin_backend.agent.runtime.client import (
    AgentOperationInput,
    RecoveryDecision,
)
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.operator import restore_recovery
from tests.helpers.agent_api import FakeAgentApi

from .conftest import OperationRun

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
        return SimpleNamespace(status=SimpleNamespace(phase="Active"))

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


@pytest.fixture
def cluster(run_operation: OperationRun) -> Iterator[FakeCluster]:
    fake = FakeCluster(run_operation.api)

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
    ):
        yield fake


def _order(api: FakeAgentApi) -> list[str]:
    """The checkpoints and cluster calls, without the step events."""
    return [
        entry
        for entry in api.timeline
        if not entry.startswith(("STARTED ", "SUCCEEDED ", "FAILED ", "OUTPUT "))
    ]


def _backup_arguments(**overrides: Any) -> dict[str, Any]:
    return {
        "backup_id": str(uuid4()),
        "velero_backup_name": BACKUP_NAME,
        "velero_namespace": VELERO_NAMESPACE,
        "components": ["database"],
        **overrides,
    }


def _restore_arguments(**overrides: Any) -> dict[str, Any]:
    return {
        "restore_id": str(uuid4()),
        "velero_restore_name": RESTORE_NAME,
        "velero_namespace": VELERO_NAMESPACE,
        "target_namespace": TARGET_NAMESPACE,
        **overrides,
    }


# velero_backup ---------------------------------------------------------------


async def test_backup_records_checkpoints_around_create_and_poll(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_BACKUP, _backup_arguments()
    )

    assert completion["succeeded"], completion
    assert _order(run_operation.api) == [
        "checkpoint backup_create_requested",
        "create backup",
        "checkpoint backup_created",
        "poll backup",
        "checkpoint backup_terminal",
    ]
    assert completion["result"] == {
        "volume_bytes": 2048,
        "phase": "Completed",
        "failure_reason": None,
        "expiration": "2027-01-01T00:00:00Z",
    }


async def test_backup_keeps_one_step_per_component(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)

    await run_operation(AgentOperationKind.VELERO_BACKUP, _backup_arguments())

    assert ("STARTED", "backup:component:database") in run_operation.step_events()
    assert ("SUCCEEDED", "backup:component:database") in run_operation.step_events()


async def test_backup_uses_the_storage_location_found_by_its_id(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    bsl_id = str(uuid4())
    cluster.bsl_names[bsl_id] = "renamed-location"
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)

    await run_operation(
        AgentOperationKind.VELERO_BACKUP, _backup_arguments(bsl_id=bsl_id)
    )

    assert cluster.backups[BACKUP_NAME]["spec"]["storageLocation"] == "renamed-location"


async def test_failed_backup_returns_the_failure_reason(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.final_phase = "Failed"
    cluster.failure_reason = "the storage location is unavailable"
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_BACKUP, _backup_arguments()
    )

    assert completion["succeeded"]
    assert completion["result"]["phase"] == "Failed"
    assert (
        completion["result"]["failure_reason"] == "the storage location is unavailable"
    )
    assert completion["result"]["volume_bytes"] is None


async def test_backup_without_a_body_fails_before_any_checkpoint(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    completion = await run_operation(
        AgentOperationKind.VELERO_BACKUP, _backup_arguments()
    )

    assert not completion["succeeded"]
    assert completion["error_code"] == "VELERO_INPUT_MISSING"
    assert run_operation.api.checkpoints == []
    assert cluster.backups == {}


async def test_resumed_backup_continues_from_the_stage_the_server_names(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.backups[BACKUP_NAME] = {**BACKUP_BODY, "status": {"phase": "InProgress"}}
    run_operation.api.decision = RecoveryDecision(continue_from="monitor")

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_BACKUP, _backup_arguments(), "backup_created"
    )

    assert completion["succeeded"], completion
    assert run_operation.api.observations == [
        {"backup_present": True, "backup_phase": "InProgress"}
    ]
    assert _order(run_operation.api) == [
        "observe",
        "poll backup",
        "checkpoint backup_terminal",
    ]


async def test_resumed_backup_stops_when_the_server_cannot_tell(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.decision = RecoveryDecision(fail_reason="Manual recovery")

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_BACKUP, _backup_arguments(), "backup_created"
    )

    assert completion["error_code"] == "RECOVERY_AMBIGUOUS"
    assert _order(run_operation.api) == ["observe"]


# velero_restore --------------------------------------------------------------


async def test_restore_records_checkpoints_in_contract_order(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, _restore_arguments()
    )

    assert completion["succeeded"], completion
    assert _order(run_operation.api) == [
        "checkpoint namespace_delete_requested",
        "delete namespace",
        "checkpoint namespace_deleted",
        "checkpoint restore_create_requested",
        "create restore",
        "checkpoint restore_created",
        "poll restore",
        "checkpoint restore_terminal",
        "checkpoint finalize_requested",
        "mark restoring",
        "reapply",
        "checkpoint finalized",
    ]
    assert completion["result"] == {
        "phase": "Completed",
        "failure_reason": None,
        "recovered": True,
        "recovery_error": None,
        "aliases_error": None,
    }
    assert run_operation.step_events() == [
        ("STARTED", "restore:namespace"),
        ("SUCCEEDED", "restore:namespace"),
        ("STARTED", "restore:velero"),
        ("SUCCEEDED", "restore:velero"),
        ("STARTED", "restore:recovery"),
        ("SUCCEEDED", "restore:recovery"),
    ]


async def test_restore_into_an_absent_namespace_goes_on(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_present = False
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, _restore_arguments()
    )

    assert completion["succeeded"], completion
    assert completion["result"]["recovered"] is True


async def test_failed_velero_restore_marks_the_deployment_failed(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.final_phase = "PartiallyFailed"
    cluster.failure_reason = "volume restore failed"
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, _restore_arguments()
    )

    assert completion["succeeded"], completion
    assert completion["result"]["phase"] == "PartiallyFailed"
    assert completion["result"]["failure_reason"] == "volume restore failed"
    assert completion["result"]["recovered"] is False
    assert "checkpoint finalize_requested" not in _order(run_operation.api)
    assert cluster.marked_failed == [
        (TARGET_NAMESPACE, "Velero restore failed: volume restore failed")
    ]
    assert ("FAILED", "restore:velero") in run_operation.step_events()


async def test_failed_recovery_is_in_the_result_and_not_finalized(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.recovery_error = RuntimeError("the operator is not ready")
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, _restore_arguments()
    )

    assert completion["succeeded"], completion
    result = completion["result"]
    assert result["recovered"] is False
    assert (
        result["recovery_error"] == "Restore reapply failed: the operator is not ready"
    )
    order = _order(run_operation.api)
    assert order[-4:] == [
        "checkpoint finalize_requested",
        "mark restoring",
        "reapply",
        "mark failed",
    ]
    assert "checkpoint finalized" not in order
    assert ("FAILED", "restore:recovery") in run_operation.step_events()


async def test_cross_target_restore_with_a_malformed_counterpart_changes_nothing(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(
        velero_body=RESTORE_BODY,
        counterpart_crd_body={"metadata": {"name": "counterpart"}, "spec": {}},
    )

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE,
        _restore_arguments(in_place=False, restored_crd_name="source"),
    )

    assert not completion["succeeded"]
    assert run_operation.api.checkpoints == []
    assert cluster.namespace_present


async def test_resumed_restore_never_deletes_the_namespace_again(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_present = False
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)
    run_operation.api.decision = RecoveryDecision(continue_from="create_restore")

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_RESTORE,
        _restore_arguments(),
        "namespace_deleted",
    )

    assert completion["succeeded"], completion
    assert run_operation.api.observations == [
        {
            "namespace_present": False,
            "namespace_terminating": False,
            "restore_present": False,
            "restore_phase": None,
        }
    ]
    order = _order(run_operation.api)
    assert "delete namespace" not in order
    assert order[:3] == [
        "observe",
        "checkpoint restore_create_requested",
        "create restore",
    ]


async def test_restore_resumed_after_finalized_only_collects_the_result(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_present = False
    cluster.restores[RESTORE_NAME] = {**RESTORE_BODY, "status": {"phase": "Completed"}}
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)
    run_operation.api.decision = RecoveryDecision(continue_from="collect_result")

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_RESTORE, _restore_arguments(), "finalized"
    )

    assert completion["succeeded"], completion
    assert _order(run_operation.api) == ["observe"]
    assert completion["result"]["recovered"] is True


@pytest.mark.parametrize(
    ("stage", "expected"),
    [
        ("finalize", ["observe", "checkpoint finalize_requested", "mark restoring"]),
        ("report_failure", ["observe", "mark failed"]),
    ],
)
async def test_restore_resumes_after_velero_ended(
    run_operation: OperationRun, cluster: FakeCluster, stage: str, expected: list[str]
) -> None:
    phase = "Completed" if stage == "finalize" else "Failed"
    cluster.restores[RESTORE_NAME] = {**RESTORE_BODY, "status": {"phase": phase}}
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)
    run_operation.api.decision = RecoveryDecision(continue_from=stage)

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_RESTORE, _restore_arguments(), "restore_terminal"
    )

    assert completion["succeeded"], completion
    assert _order(run_operation.api)[: len(expected)] == expected
    assert completion["result"]["phase"] == phase
