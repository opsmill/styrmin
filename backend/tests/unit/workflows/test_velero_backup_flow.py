"""Unit tests for the result payload of ``execute_velero_backup_flow`` (#136).

The USER flow hands its result to ``execute_backup_workflow`` through a Prefect
Variable. These tests pin what that payload says about the backup size: the
byte sum of the PodVolumeBackups, never Velero's ``backupItemOperationsCompleted``
count. The flow body runs through ``Flow.fn`` with every Kubernetes and Prefect
boundary patched.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from styrmin_backend.agent.service.kubernetes.velero.client import VeleroClientError
from styrmin_backend.workflows.templates.backup import execute_velero_backup_flow

MODULE = "styrmin_backend.workflows.templates.backup"
VELERO_CLIENT = "styrmin_backend.agent.service.kubernetes.velero.client.VeleroClient"
LOAD_CONFIG = (
    "styrmin_backend.agent.service.kubernetes.dependency.load_kubernetes_config"
)


@dataclass
class FlowRun:
    variable: MagicMock
    velero_client: MagicMock
    logger: MagicMock
    raised: VeleroClientError | None = None

    @property
    def payload(self) -> dict[str, Any]:
        """What the flow stored in the Prefect Variable for the INTERNAL flow."""
        self.variable.set.assert_awaited_once()
        return self.variable.set.await_args.kwargs["value"]


async def _run_flow(
    *,
    phase: str,
    pod_volume_backups: list[dict[str, Any]] | Exception | None = None,
    bsl_id: str | None = None,
    bsl_lookup_error: VeleroClientError | None = None,
    required_volumes: dict[str, list[str]] | None = None,
) -> FlowRun:
    velero_backup = {
        "metadata": {"name": "styrmin-backup-1"},
        "status": {
            "phase": phase,
            "backupItemOperationsCompleted": 7,
            "expiration": "2026-11-05T10:00:00Z",
        },
    }
    velero_client = MagicMock()
    velero_client.create_backup_from_dict = AsyncMock()
    velero_client.get_bsl_name = AsyncMock(
        return_value="styrmin-bsl-old-name", side_effect=bsl_lookup_error
    )
    velero_client.poll_backup_status = AsyncMock(return_value=velero_backup)
    if isinstance(pod_volume_backups, Exception):
        velero_client.list_pod_volume_backups = AsyncMock(
            side_effect=pod_volume_backups
        )
    else:
        velero_client.list_pod_volume_backups = AsyncMock(
            return_value=pod_volume_backups or []
        )

    api_client = MagicMock()
    api_client.close = AsyncMock()
    variable = MagicMock()
    variable.set = AsyncMock()
    logger = MagicMock()
    raised: VeleroClientError | None = None

    with (
        patch("kubernetes_asyncio.client.ApiClient", return_value=api_client),
        patch(LOAD_CONFIG, AsyncMock()),
        patch(VELERO_CLIENT, return_value=velero_client),
        patch(f"{MODULE}.config", MagicMock()),
        patch(f"{MODULE}.get_run_logger", return_value=logger),
        patch(f"{MODULE}.flow_run_ctx", MagicMock(id="flow-run-1")),
        patch(f"{MODULE}.Variable", variable),
    ):
        try:
            await execute_velero_backup_flow.fn(
                crd_body={"kind": "Backup", "spec": {"ttl": "720h"}},
                velero_backup_name="styrmin-backup-1",
                velero_namespace="styrmin",
                bsl_id=bsl_id,
                required_volumes=required_volumes,
            )
        except VeleroClientError as e:
            raised = e

    return FlowRun(
        variable=variable, velero_client=velero_client, logger=logger, raised=raised
    )


async def test_completed_backup_reports_pod_volume_bytes_not_operation_count() -> None:
    run = await _run_flow(
        phase="Completed",
        pod_volume_backups=[
            {"status": {"phase": "Completed", "progress": {"totalBytes": 2_048}}}
        ],
    )

    assert run.payload["volume_bytes"] == 2_048
    assert "backupItemOperationsCompleted" not in run.payload["status"]
    run.velero_client.list_pod_volume_backups.assert_awaited_once_with(
        "styrmin", "styrmin-backup-1"
    )


@pytest.mark.parametrize("phase", ["PartiallyFailed", "Failed"])
async def test_backup_that_did_not_complete_reports_no_size(phase: str) -> None:
    run = await _run_flow(phase=phase)

    assert run.payload["volume_bytes"] is None
    run.velero_client.list_pod_volume_backups.assert_not_awaited()


async def test_unreadable_size_warns_and_still_reports_the_completed_backup() -> None:
    run = await _run_flow(
        phase="Completed", pod_volume_backups=VeleroClientError("403 Forbidden")
    )

    assert run.payload["volume_bytes"] is None
    assert run.payload["status"]["phase"] == "Completed"
    run.logger.warning.assert_called_once()
    assert "403 Forbidden" in run.logger.warning.call_args.args[0]
    assert run.payload["volume_error"] is None


async def test_unreadable_pod_volume_backups_fail_the_volume_check() -> None:
    """Without the list, the flow cannot tell that Velero copied the database's dump (#560)."""
    run = await _run_flow(
        phase="Completed",
        pod_volume_backups=VeleroClientError("403 Forbidden"),
        required_volumes={"db": ["backup"]},
    )

    assert run.payload["status"]["phase"] == "Completed"
    assert run.payload["volume_error"] == (
        "Could not check that Velero copied the volume of component db: 403 Forbidden"
    )


async def test_backup_targets_the_velero_bsl_found_by_location_id() -> None:
    """The location's Velero object is found by id, so a renamed location still resolves (#488)."""
    run = await _run_flow(phase="Completed", bsl_id="bsl-1")

    run.velero_client.get_bsl_name.assert_awaited_once_with("bsl-1", "styrmin")
    created = run.velero_client.create_backup_from_dict.await_args.args[0]
    assert created["spec"] == {"ttl": "720h", "storageLocation": "styrmin-bsl-old-name"}


async def test_backup_without_location_uses_the_velero_default() -> None:
    run = await _run_flow(phase="Completed")

    run.velero_client.get_bsl_name.assert_not_awaited()
    created = run.velero_client.create_backup_from_dict.await_args.args[0]
    assert "storageLocation" not in created["spec"]


async def test_backup_without_a_velero_bsl_fails_before_creating_the_backup() -> None:
    """A location with no Velero BSL in the cluster fails the flow, and no Backup is created (#488)."""
    error = VeleroClientError("No Velero BSL labelled styrmin.io/bsl-id=bsl-1")

    run = await _run_flow(phase="Completed", bsl_id="bsl-1", bsl_lookup_error=error)

    assert run.raised is error
    run.velero_client.create_backup_from_dict.assert_not_awaited()
    run.variable.set.assert_not_awaited()
