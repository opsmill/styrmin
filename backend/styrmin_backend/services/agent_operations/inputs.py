"""The material a running agent operation needs, built from existing records (critique E2).

An operation's ``arguments`` hold ids only (FR-017). The agent fetches the
instance contexts, the hook source and the Velero bodies with
``agentOperationInput`` while it holds the lease. This module builds that
material on each request and never stores it on the operation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from styrmin_backend.agent.service.kubernetes.resources.builders.backup import (
    build_velero_backup,
    build_velero_restore,
)
from styrmin_backend.agent.service.kubernetes.utils import get_kubernetes_reference
from styrmin_backend.agent.service.kubernetes.velero.resources import (
    VeleroBackupHook,
    VeleroRestoreHook,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    CreateInstanceArguments,
    UpdateInstanceArguments,
    UpgradeInstanceArguments,
    VeleroBackupArguments,
    VeleroRestoreArguments,
)
from styrmin_backend.services.agent_operations.leases import require_lease
from styrmin_backend.services.backup.metadata import (
    read_backup_metadata,
    velero_backup_name,
)
from styrmin_backend.services.backup.ttl import resolve_backup_ttl
from styrmin_backend.services.exceptions import (
    BackupNotFoundError,
    DeploymentScopeViolationError,
    InstanceNotFoundError,
    RestoreNotFoundError,
)

if TYPE_CHECKING:
    from styrmin_backend.db.models import ApplicationInstance, Backup
    from styrmin_backend.orchestration.operations import AgentOperation
    from styrmin_backend.services.unit_of_work import UnitOfWork

#: Velero runs in this namespace; the server-side flows use the same value.
VELERO_DRIVER_NAME = "styrmin"


@dataclass(frozen=True)
class OperationInput:
    """``AgentOperationInput``. Every field is ``None`` when the kind does not use it."""

    instance: dict[str, Any] | None = None
    instance_sequence: int | None = None
    previous_instance: dict[str, Any] | None = None
    actions_source: str | None = None
    velero_body: dict[str, Any] | None = None
    counterpart_crd_body: dict[str, Any] | None = None


async def _instance(
    operation: AgentOperation, instance_id: UUID, uow: UnitOfWork
) -> ApplicationInstance:
    """An instance of the operation's own deployment."""
    instance = await uow.application_instances.get(instance_id)
    if instance is None:
        raise InstanceNotFoundError(f"Instance with id {instance_id} not found.")
    if instance.deployment_id != operation.deployment_id:
        raise DeploymentScopeViolationError(
            f"Instance {instance_id} does not belong to the deployment of agent "
            f"operation {operation.id}"
        )
    return instance


async def _actions_source(instance: ApplicationInstance, uow: UnitOfWork) -> str | None:
    driver_version = await uow.application_driver_versions.get(
        instance.application_driver_version_id
    )
    return None if driver_version is None else driver_version.actions_source


async def _backup(backup_id: UUID, uow: UnitOfWork) -> Backup:
    backup = await uow.backups.get(backup_id)
    if backup is None:
        raise BackupNotFoundError(f"Backup with id {backup_id} not found.")
    return backup


async def _backup_ttl(backup: Backup, deployment_id: UUID, uow: UnitOfWork) -> str:
    """The retention ``execute_backup`` recorded, or the one it would resolve."""
    recorded = read_backup_metadata(backup.metadata_).get("ttl")
    if isinstance(recorded, str) and recorded:
        return recorded
    deployment = await uow.deployments.find(deployment_id)
    environment = (
        None
        if deployment is None
        else await uow.environments.get(deployment.environment_id)
    )
    cluster = (
        None if environment is None else await uow.clusters.get(environment.cluster_id)
    )
    ttl, _source = resolve_backup_ttl(
        deployment_config=None if deployment is None else deployment.config,
        environment_config=None if environment is None else environment.config,
        cluster_config=None if cluster is None else cluster.config,
    )
    return ttl


def _component_configs(backup: Backup) -> dict[str, dict[str, Any]]:
    return {
        name: data
        for name, data in (backup.component_statuses or {}).items()
        if isinstance(data, dict)
    }


async def _velero_backup_body(
    operation: AgentOperation, arguments: VeleroBackupArguments, uow: UnitOfWork
) -> dict[str, Any]:
    from styrmin_backend.workflows.templates.backup import build_component_hooks

    if operation.backup_id != arguments.backup_id:
        raise DeploymentScopeViolationError(
            f"Agent operation {operation.id} does not own backup {arguments.backup_id}"
        )
    backup = await _backup(arguments.backup_id, uow)
    instance = await _instance(operation, backup.instance_id, uow)
    target_namespace = get_kubernetes_reference(instance.deployment_id)
    hooks: list[VeleroBackupHook] = []
    for name, config in _component_configs(backup).items():
        hooks.extend(
            build_component_hooks(
                namespace=target_namespace, component_name=name, component_config=config
            )
        )
    return build_velero_backup(
        name=arguments.velero_backup_name,
        velero_namespace=arguments.velero_namespace,
        target_namespace=target_namespace,
        instance_id=str(backup.instance_id),
        driver_name=VELERO_DRIVER_NAME,
        ttl=await _backup_ttl(backup, instance.deployment_id, uow),
        hooks=hooks,
        backup_id=str(backup.id),
    ).render()


async def _velero_restore_bodies(
    operation: AgentOperation, arguments: VeleroRestoreArguments, uow: UnitOfWork
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The Velero Restore body and, for a cross-target restore, the counterpart's CR body."""
    from styrmin_backend.workflows.templates.backup import (
        _build_counterpart_crd_body,
        build_component_restore_hooks,
    )

    if operation.restore_id != arguments.restore_id or operation.deployment_id is None:
        raise DeploymentScopeViolationError(
            f"Agent operation {operation.id} does not own restore {arguments.restore_id}"
        )
    restore = await uow.restores.get(arguments.restore_id)
    if restore is None:
        raise RestoreNotFoundError(f"Restore with id {arguments.restore_id} not found.")
    # The restore always lands in the namespace of the operation's deployment (#532).
    target_namespace = get_kubernetes_reference(operation.deployment_id)
    if (
        arguments.target_namespace != target_namespace
        or restore.target_namespace != target_namespace
    ):
        raise DeploymentScopeViolationError(
            f"Restore {restore.id} does not restore into {target_namespace}, the "
            f"namespace of the deployment of agent operation {operation.id}"
        )
    backup = await _backup(restore.backup_id, uow)
    source_instance = await uow.application_instances.get(backup.instance_id)
    if source_instance is None:
        raise InstanceNotFoundError(f"Instance with id {backup.instance_id} not found.")
    is_cross_target = source_instance.deployment_id != operation.deployment_id

    hooks: list[VeleroRestoreHook] = []
    for name, config in _component_configs(backup).items():
        hooks.extend(
            build_component_restore_hooks(
                namespace=target_namespace, component_name=name, component_config=config
            )
        )
    body = build_velero_restore(
        name=arguments.velero_restore_name,
        velero_namespace=arguments.velero_namespace,
        backup_name=velero_backup_name(backup),
        source_namespace=get_kubernetes_reference(source_instance.deployment_id),
        target_namespace=target_namespace,
        instance_id=str(backup.instance_id),
        driver_name=VELERO_DRIVER_NAME,
        existing_resource_policy="update",
        hooks=hooks,
        target_instance_id=(
            str(restore.target_instance_id)
            if is_cross_target and restore.target_instance_id is not None
            else None
        ),
        restore_id=str(restore.id),
    ).render()
    counterpart = (
        await _build_counterpart_crd_body(operation.deployment_id, uow)
        if is_cross_target
        else None
    )
    return body, counterpart


async def build_operation_input(
    operation_id: UUID, attempt: int, uow: UnitOfWork
) -> OperationInput:
    """Build the input of a running operation under its lease. Nothing is stored."""
    async with uow:
        operation = await require_lease(operation_id, attempt, uow)
        match operation.kind:
            case AgentOperationKind.CREATE_INSTANCE:
                create = CreateInstanceArguments.model_validate(operation.arguments)
                instance = await _instance(operation, create.instance_id, uow)
                runs_hooks = create.prehook is not None or create.posthook is not None
                result = OperationInput(
                    instance=instance.context,
                    instance_sequence=instance.sequence,
                    actions_source=(
                        await _actions_source(instance, uow) if runs_hooks else None
                    ),
                )
            case AgentOperationKind.UPDATE_INSTANCE:
                update = UpdateInstanceArguments.model_validate(operation.arguments)
                instance = await _instance(operation, update.instance_id, uow)
                result = OperationInput(
                    instance=instance.context, instance_sequence=instance.sequence
                )
            case AgentOperationKind.UPGRADE_INSTANCE:
                upgrade = UpgradeInstanceArguments.model_validate(operation.arguments)
                target = await _instance(operation, upgrade.instance_id, uow)
                previous = await _instance(operation, upgrade.previous_instance_id, uow)
                runs_hooks = any(
                    hook is not None
                    for hook in (upgrade.prehook, upgrade.corehook, upgrade.posthook)
                )
                result = OperationInput(
                    instance=target.context,
                    instance_sequence=target.sequence,
                    previous_instance=previous.context,
                    actions_source=(
                        await _actions_source(target, uow) if runs_hooks else None
                    ),
                )
            case AgentOperationKind.VELERO_BACKUP:
                result = OperationInput(
                    velero_body=await _velero_backup_body(
                        operation,
                        VeleroBackupArguments.model_validate(operation.arguments),
                        uow,
                    )
                )
            case AgentOperationKind.VELERO_RESTORE:
                body, counterpart = await _velero_restore_bodies(
                    operation,
                    VeleroRestoreArguments.model_validate(operation.arguments),
                    uow,
                )
                result = OperationInput(
                    velero_body=body, counterpart_crd_body=counterpart
                )
            case _:
                # run_job_command and sync_bsl take everything from their
                # arguments and from agentOperationCredentials.
                result = OperationInput()
        await uow.commit()
        return result
