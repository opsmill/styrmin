"""Handler of ``velero_backup``: create a Velero Backup, follow it and return its result.

Replaces the Prefect flow ``execute_velero_backup``. The arguments hold the
backup's id and names only (critique E2); the handler fetches the Velero
Backup body with ``agentOperationInput`` under its lease. The body carries the
label ``styrmin.io/backup-id``, by which a resumed run finds the Backup
(ADR-073).

The handler runs three stages, ``create``, ``monitor`` and ``collect_result``.
It records each checkpoint before the work it names and the following one
after it confirms the result (contracts/operation-kinds.md):

1. ``backup_create_requested``, then the create call;
2. ``backup_created``, once the Backup exists;
3. ``backup_terminal``, once Velero reports a terminal phase.

A resumed run starts at the stage the server names. Its result is the
operation's result, which ``execute_backup`` reads; no Prefect Variable is
written.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import Any

from kubernetes_asyncio import client as k8s_client
from kubernetes_asyncio.client import ApiClient

from styrmin_backend import config
from styrmin_backend.agent.handlers import velero_common
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.loop import register_handler
from styrmin_backend.agent.service.kubernetes.velero.client import (
    VeleroClient,
    VeleroClientError,
    failure_message,
    pod_volume_bytes,
)
from styrmin_backend.agent.steps.backup_components import (
    BackupComponentSteps,
    PodComponents,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    VeleroBackupArguments,
    VeleroBackupCheckpoint,
    VeleroBackupResult,
)
from styrmin_backend.services.exceptions import VeleroInputMissingError

logger = logging.getLogger(__name__)

STAGE_CREATE = "create"
STAGE_MONITOR = "monitor"
STAGE_COLLECT_RESULT = "collect_result"
#: The stages of ``velero_backup``, in order.
STAGES = (STAGE_CREATE, STAGE_MONITOR, STAGE_COLLECT_RESULT)


def failure_reason(resource: str, status: dict[str, Any]) -> str | None:
    """Velero's failure reason, else the error of the failed step; None once Velero completed."""
    if status.get("phase") == "Completed":
        return None
    return status.get("failureReason") or failure_message(resource, status)


class VeleroBackupRun:
    """One run of a ``velero_backup`` operation, one method per stage."""

    def __init__(
        self,
        context: OperationContext,
        arguments: VeleroBackupArguments,
        api_client: ApiClient,
    ) -> None:
        self.context = context
        self.arguments = arguments
        self.api_client = api_client
        self.velero = VeleroClient(api_client=api_client)

    @property
    def _backup_id(self) -> str:
        return str(self.arguments.backup_id)

    async def observe(self) -> dict[str, Any]:
        """The facts a resumed run reports: whether the Backup exists, and its phase."""
        found = await self.velero.find_backup(
            self._backup_id,
            self.arguments.velero_namespace,
            name=self.arguments.velero_backup_name,
        )
        return {
            "backup_present": found is not None,
            "backup_phase": (
                None if found is None else (found.get("status") or {}).get("phase")
            ),
        }

    async def create(self) -> None:
        """Create the Velero Backup from the body the server built."""
        fetched = await self.context.operation_input()
        body = fetched.velero_body
        if body is None:
            raise VeleroInputMissingError(
                f"agentOperationInput returned no Velero Backup body for operation "
                f"{self.context.operation_id}"
            )
        if self.arguments.bsl_id is not None:
            # Looked up by the location's id, so a renamed location still resolves.
            storage_location = await self.velero.get_bsl_name(
                str(self.arguments.bsl_id), self.arguments.velero_namespace
            )
            body = {
                **body,
                "spec": {**body["spec"], "storageLocation": storage_location},
            }
        await self.context.checkpoint(
            VeleroBackupCheckpoint.BACKUP_CREATE_REQUESTED.value
        )
        await self.velero.create_backup_from_dict(body)
        await self.context.checkpoint(VeleroBackupCheckpoint.BACKUP_CREATED.value)
        logger.info(
            "Created Velero Backup %s in namespace %s",
            self.arguments.velero_backup_name,
            self.arguments.velero_namespace,
        )

    async def monitor(self) -> dict[str, Any]:
        """Follow the Backup to a terminal phase, recording one step per component."""
        arguments = self.arguments
        component_steps = BackupComponentSteps(
            self.context.reporter,
            arguments.components,
            list_items=partial(
                self.velero.list_pod_volume_backups,
                arguments.velero_namespace,
                arguments.velero_backup_name,
            ),
            component_of_pod=PodComponents(
                k8s_client.CoreV1Api(self.api_client)
            ).component_of,
        )
        backup = await self.velero.poll_backup_status(
            name=arguments.velero_backup_name,
            namespace=arguments.velero_namespace,
            timeout=arguments.timeout,
            interval=config.SETTINGS.agent.poll_retry_delay_seconds,
            on_poll=component_steps.on_poll,
        )
        await component_steps.finish(backup)
        await self.context.checkpoint(VeleroBackupCheckpoint.BACKUP_TERMINAL.value)
        return backup

    async def collect_result(
        self, backup: dict[str, Any] | None = None
    ) -> VeleroBackupResult:
        """The operation's result, read from the terminal Backup."""
        arguments = self.arguments
        if backup is None:
            backup = await self.velero.get_backup(
                arguments.velero_backup_name, arguments.velero_namespace
            )
        status = backup.get("status") or {}
        phase = status.get("phase", "")
        volume_bytes: int | None = None
        if phase == "Completed":
            # Velero's Backup status has no byte size, only on its PodVolumeBackups.
            # A size the agent cannot read must not fail a backup that Velero stored.
            try:
                volume_bytes = pod_volume_bytes(
                    await self.velero.list_pod_volume_backups(
                        arguments.velero_namespace, arguments.velero_backup_name
                    )
                )
            except VeleroClientError as exc:
                logger.warning(
                    "Could not read the size of %s: %s",
                    arguments.velero_backup_name,
                    self.context.redact(str(exc)),
                )
        return VeleroBackupResult(
            volume_bytes=volume_bytes,
            phase=phase,
            failure_reason=failure_reason("backup", status),
            # Velero's own expiration (creation + spec.ttl). Set for every backup
            # Velero stored, PartiallyFailed included; absent on a Failed one.
            expiration=status.get("expiration"),
        )

    async def run_from(self, stage: str) -> VeleroBackupResult:
        """Run the stages from ``stage`` to the end."""
        if stage not in STAGES:
            raise ValueError(f"velero_backup has no stage {stage!r}")
        backup: dict[str, Any] | None = None
        if stage == STAGE_CREATE:
            await self.create()
        if stage in (STAGE_CREATE, STAGE_MONITOR):
            backup = await self.monitor()
        return await self.collect_result(backup)


@register_handler(AgentOperationKind.VELERO_BACKUP)
async def velero_backup(context: OperationContext) -> VeleroBackupResult:
    """Create the Velero Backup, wait for a terminal phase and return the result."""
    arguments = context.arguments
    assert isinstance(arguments, VeleroBackupArguments)
    async with velero_common.kubernetes_api() as api_client:
        run = VeleroBackupRun(context, arguments, api_client)
        stage = await velero_common.start_stage(context, STAGE_CREATE, run.observe)
        return await run.run_from(stage)
