from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn, Sequence
from uuid import UUID, uuid4

from loguru import logger
from sqlalchemy.exc import IntegrityError

from styrmin_backend.agent.service.kubernetes.utils import get_kubernetes_reference
from styrmin_backend.agent.service.kubernetes.velero.resources import VeleroBackupHook
from styrmin_backend.db.models import (
    Backup,
    BackupStatus,
    DeploymentReservationHolderKind,
    DeploymentState,
    Restore,
    RestoreStatus,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.repository.environment_backup import (
    NON_TERMINAL_RESTORE_STATUSES,
)
from styrmin_backend.services.backup.metadata import BackupMetadata, velero_backup_name
from styrmin_backend.services.backup.strategies.action import ActionBackupStrategy
from styrmin_backend.services.backup.strategies.base import BackupStrategy
from styrmin_backend.services.backup.strategies.disk import DiskSnapshotStrategy
from styrmin_backend.services.backup.strategies.mariadb import MariadbBackupStrategy
from styrmin_backend.services.backup.strategies.mongodb import MongodbBackupStrategy
from styrmin_backend.services.backup.strategies.neo4j import Neo4jBackupStrategy
from styrmin_backend.services.backup.strategies.postgres import PostgresBackupStrategy
from styrmin_backend.services.exceptions import (
    AmbiguousIdentifierError,
    BackupAlreadyInProgressError,
    BackupNameAlreadyExistsError,
    BackupNotFoundError,
    DeletedDeploymentRestoreError,
    DeploymentNotFoundError,
    InstanceNotFoundError,
    InternalDeploymentError,
    RestoreAlreadyInProgressError,
    RestoreNotFoundError,
    ValidationError,
)
from styrmin_backend.services.reservations import acquire_for, end_holder

if TYPE_CHECKING:
    from styrmin_backend.domain.models import Deployment as DeploymentEntity
    from styrmin_backend.services.unit_of_work import UnitOfWork

MAX_BACKUP_NAME_LENGTH = 255
MAX_BACKUP_DESCRIPTION_LENGTH = 2000
#: Backup and restore statuses after which the holder changes nothing more.
TERMINAL_BACKUP_STATUSES = frozenset({BackupStatus.COMPLETED, BackupStatus.FAILED})
TERMINAL_RESTORE_STATUSES = frozenset({RestoreStatus.COMPLETED, RestoreStatus.FAILED})

# Default timeout values (seconds)
DEFAULT_BACKUP_TIMEOUT: int = 3600  # 1 hour
DEFAULT_RESTORE_TIMEOUT: int = 7200  # 2 hours

# Every deployment runs in its own ``styrmin-<deployment id>`` namespace, which
# ``get_kubernetes_reference`` builds. The prefix only reads the deployment id
# back from a namespace that a restore recorded.
_DEPLOYMENT_NAMESPACE_PREFIX = "styrmin-"

STRATEGY_MAP: dict[str, type[BackupStrategy]] = {
    "disk": DiskSnapshotStrategy,
    "mariadb": MariadbBackupStrategy,
    "mongodb": MongodbBackupStrategy,
    "postgres": PostgresBackupStrategy,
    "neo4j": Neo4jBackupStrategy,
    "action": ActionBackupStrategy,
}


def get_strategy(kind: str) -> BackupStrategy:
    """Get the backup strategy for a given backup kind."""
    strategy_cls = STRATEGY_MAP.get(kind)
    if strategy_cls is None:
        raise ValueError(f"Unknown backup kind: {kind}")
    return strategy_cls()


class BackupTarget(NamedTuple):
    """The ``create_backup`` arguments derived from an application instance.

    ``deployment_id`` is what the caller needs to dispatch ``EXECUTE_BACKUP``;
    it is ``None`` when the instance could not be resolved at all.
    """

    deployment_id: UUID | None
    target_namespace: str
    component_configs: dict[str, dict[str, Any]] | None


async def resolve_backup_target(instance_id: UUID, uow: UnitOfWork) -> BackupTarget:
    """Resolve an instance's namespace and backup-enabled component configs.

    Walks instance → deployment (for the namespace) and instance → driver
    version → component configs, keeping only the components whose driver
    config declares ``backup.enabled``. Those become the Velero hooks
    ``create_backup`` installs.

    Resolution is best-effort by design: any failure degrades to a hookless
    backup rather than failing the request, because a backup without
    application-aware hooks is still a useful disk-level backup. The failure
    is logged at ``warning``.

    Shared by the ``createBackup`` mutation and the environment-level backup
    fan-out so both produce identical constituent backups (spec FR-014 —
    constituents behave as ordinary backups).
    """
    try:
        async with uow:
            instance = await uow.application_instances.get(instance_id)
            if instance is None:
                return BackupTarget(None, "", None)

            deployment_id = instance.deployment_id
            target_namespace = f"styrmin-{deployment_id}" if deployment_id else ""

            driver_version = await uow.application_driver_versions.get(
                instance.application_driver_version_id
            )
            component_configs: dict[str, dict[str, Any]] | None = None
            if driver_version and driver_version.component_configs:
                resolved: dict[str, dict[str, Any]] = {}
                for component_config in driver_version.component_configs:
                    backup_raw = component_config.config.get("backup")
                    if isinstance(backup_raw, dict) and backup_raw.get("enabled"):
                        resolved[component_config.name] = backup_raw
                if resolved:
                    component_configs = resolved

            return BackupTarget(deployment_id, target_namespace, component_configs)
    except Exception as exc:  # noqa: BLE001 — degrade to a hookless backup
        logger.warning(
            f"Failed to resolve component configs for instance {instance_id}, "
            "backup will be created without hooks",
            exc_info=exc,
        )
        return BackupTarget(None, "", None)


async def create_backup(
    instance_id: UUID,
    uow: UnitOfWork,
    name: str | None = None,
    velero_namespace: str = "styrmin",
    target_namespace: str = "",
    component_configs: dict[str, dict[str, Any]] | None = None,
    timeout: int = DEFAULT_BACKUP_TIMEOUT,
    environment_backup_id: UUID | None = None,
    description: str | None = None,
) -> Backup:
    """Create a new on-demand backup for an application instance.

    Args:
        name: The backup name, unique among all backups of the instance's
            deployment, including the backups of its earlier instances.
            ``None`` or a whitespace-only name gives the default
            ``styrmin-<id>``.
        description: Free-text notes. Empty or whitespace-only stores none.
        environment_backup_id: Links the backup to an environment backup as
            one of its constituents. ``None`` (the default) for a standalone
            per-instance backup; the constituent's own lifecycle is otherwise
            identical (spec FR-014).
    """
    cleaned_name = _clean_backup_name(name) if name and name.strip() else None
    cleaned_description = (
        _clean_backup_description(description) if description is not None else None
    )

    async with uow:
        instance = await uow.application_instances.get(instance_id)
        if instance is None:
            raise InstanceNotFoundError(f"Application instance {instance_id} not found")
        # Stored on the backup so the unique index can cover the deployment's
        # whole backup history; an instance never changes deployment.
        deployment_id = instance.deployment_id

        existing = await uow.backups.has_in_progress_backup(instance_id)
        if existing:
            raise BackupAlreadyInProgressError(
                existing_backup_id=str(existing.id),
            )

        if cleaned_name is not None:
            same_name = await uow.backups.get_by_deployment_and_name(
                deployment_id, cleaned_name
            )
            if same_name is not None:
                raise BackupNameAlreadyExistsError(
                    name=cleaned_name, existing_backup_id=str(same_name.id)
                )

        hooks: list[VeleroBackupHook] = []
        component_statuses: dict[str, dict[str, str]] = {}

        if component_configs:
            for comp_name, comp_config in component_configs.items():
                kind = comp_config.get("kind", "disk")
                strategy = get_strategy(kind)
                comp_hooks = strategy.get_hooks(
                    namespace=target_namespace,
                    component_name=comp_name,
                    config=comp_config,
                )
                hooks.extend(comp_hooks)
                component_statuses[comp_name] = {"status": "pending", **comp_config}

        metadata: BackupMetadata = {"timeout": timeout}

        # The id is generated up front so the default name ``styrmin-<id>`` is
        # final *before* the INSERT: ``Backup.name`` is unique per deployment, and
        # writing a shared sentinel and renaming afterwards would collide on that
        # index. The Velero object is named after the id, not this name (#39).
        backup_id = uuid4()
        # Before the INSERT: a busy deployment refuses the backup and nothing
        # is written (research R4, FR-024).
        instance = await uow.application_instances.get(instance_id)
        if instance is not None and instance.deployment_id is not None:
            await acquire_for(
                DeploymentReservationHolderKind.BACKUP,
                backup_id,
                instance.deployment_id,
                uow,
            )
        backup = Backup(
            id=backup_id,
            name=cleaned_name or f"styrmin-{backup_id}",
            description=cleaned_description,
            status=BackupStatus.PENDING,
            instance_id=instance_id,
            deployment_id=deployment_id,
            component_statuses=component_statuses or None,
            metadata_=metadata,
            environment_backup_id=environment_backup_id,
        )

        # ``create`` flushes, so the unique index can fire there or at the commit.
        try:
            backup = await uow.backups.create(backup)
            await uow.commit()
        except IntegrityError as exc:
            await _raise_name_conflict(uow, exc, deployment_id, cleaned_name, backup_id)
        await uow.session.refresh(backup)  # Load server-generated fields

        logger.info(
            f"Created backup {backup.id} ({backup.name}) for instance {instance_id}"
        )
        return backup


async def _raise_name_conflict(
    uow: UnitOfWork,
    exc: IntegrityError,
    deployment_id: UUID | None,
    name: str | None,
    backup_id: UUID,
) -> NoReturn:
    """Turn a lost race on ``ix_backup_deployment_id_name`` into ``ALREADY_EXISTS``.

    Two writes of one name for one deployment can both pass the check before
    the write; the unique index rejects the second. After the rollback, the
    name is looked up again: only when another backup holds it is the error
    translated, so any other integrity error is raised unchanged.
    """
    await uow.rollback()
    if deployment_id is not None and name is not None:
        existing = await uow.backups.get_by_deployment_and_name(deployment_id, name)
        if existing is not None and existing.id != backup_id:
            raise BackupNameAlreadyExistsError(
                name=name, existing_backup_id=str(existing.id)
            ) from exc
    raise exc


def _has_control_character(text: str, allowed: str = "") -> bool:
    return any(
        unicodedata.category(char) == "Cc" and char not in allowed for char in text
    )


def _clean_backup_name(name: str) -> str:
    """Strip whitespace from a backup name and check its length and characters."""
    cleaned = name.strip()
    if not 1 <= len(cleaned) <= MAX_BACKUP_NAME_LENGTH:
        raise ValidationError(
            f"A backup name must be 1 to {MAX_BACKUP_NAME_LENGTH} characters after "
            "leading and trailing whitespace is removed"
        )
    if _has_control_character(cleaned):
        raise ValidationError(
            "A backup name cannot contain line breaks, tabs or other control characters"
        )
    return cleaned


def _clean_backup_description(description: str) -> str | None:
    """Check a description's length and characters; empty or whitespace-only clears it."""
    cleaned = description.strip()
    if len(cleaned) > MAX_BACKUP_DESCRIPTION_LENGTH:
        raise ValidationError(
            f"A backup description must be at most {MAX_BACKUP_DESCRIPTION_LENGTH:,} "
            "characters"
        )
    if _has_control_character(cleaned, allowed="\n\r\t"):
        raise ValidationError(
            "A backup description cannot contain control characters other than "
            "line breaks and tabs"
        )
    return cleaned or None


async def _deployment_of(backup: Backup, uow: UnitOfWork) -> UUID:
    """Return the backup's deployment, from its instance when the row has none."""
    if backup.deployment_id is not None:
        return backup.deployment_id
    instance = await uow.application_instances.get(backup.instance_id)
    if instance is None:
        raise InstanceNotFoundError(
            f"Application instance {backup.instance_id} not found"
        )
    return instance.deployment_id


def _store_deployment(backup: Backup, deployment_id: UUID) -> None:
    """Set the backup's deployment without changing the name of its Velero object.

    A backup without a deployment has a Velero object with the backup's name, so
    that name is stored before a rename loses it.
    """
    object_name = velero_backup_name(backup)
    backup.deployment_id = deployment_id
    if velero_backup_name(backup) != object_name:
        backup.metadata_ = {
            **(backup.metadata_ or {}),
            "velero_backup_name": object_name,
        }


async def update_backup(
    backup_id: UUID,
    uow: UnitOfWork,
    name: str | None = None,
    description: str | None = None,
) -> Backup:
    """Rename a backup or change its description.

    An argument that is ``None`` leaves its field unchanged; an empty
    description clears it. The name must be unique among all backups of the
    backup's deployment, including the backups of its earlier instances.
    Allowed in every status, and never touches a Kubernetes object, because no
    Velero object name follows a rename (see ``velero_backup_name``).
    """
    async with uow:
        backup = await uow.backups.get(backup_id)
        if backup is None:
            raise BackupNotFoundError(f"Backup {backup_id} not found")

        if name is not None:
            cleaned_name = _clean_backup_name(name)
            if cleaned_name != backup.name:
                deployment_id = await _deployment_of(backup, uow)
                existing = await uow.backups.get_by_deployment_and_name(
                    deployment_id, cleaned_name
                )
                if existing is not None and existing.id != backup.id:
                    raise BackupNameAlreadyExistsError(
                        name=cleaned_name, existing_backup_id=str(existing.id)
                    )
                _store_deployment(backup, deployment_id)
                backup.name = cleaned_name
        if description is not None:
            backup.description = _clean_backup_description(description)

        # Read before the commit: a rollback expires ``backup``.
        stored_deployment_id, new_name = backup.deployment_id, backup.name
        try:
            await uow.commit()
        except IntegrityError as exc:
            await _raise_name_conflict(
                uow, exc, stored_deployment_id, new_name, backup_id
            )
        await uow.session.refresh(backup)  # Load server-generated fields

        logger.info(f"Updated backup {backup_id} ({backup.name})")
        return backup


async def get_backup(backup_id: UUID, uow: UnitOfWork) -> Backup:
    """Get a backup by ID."""
    async with uow:
        backup = await uow.backups.get(backup_id)
        if backup is None:
            raise BackupNotFoundError(f"Backup {backup_id} not found")
        return backup


async def get_backups(
    uow: UnitOfWork,
    *,
    deployment_id: UUID | None = None,
    instance_id: UUID | None = None,
    status: BackupStatus | None = None,
) -> Sequence[Backup]:
    """List backups, newest first, for a deployment or for one instance.

    With ``deployment_id``, return the deployment's backup history: the backups
    of every instance the deployment has had, so earlier backups stay listed
    after the deployment gets a new instance. The history of an internal
    deployment is empty, as ``deployment(deploymentId:)`` hides the deployment.
    With ``instance_id``, return only that instance's backups. Exactly one of
    the two is required.
    """
    if (deployment_id is None) == (instance_id is None):
        raise AmbiguousIdentifierError(
            "Provide exactly one of deployment_id or instance_id"
        )
    async with uow:
        if deployment_id is not None:
            return await uow.backups.get_by_deployment_id(deployment_id, status=status)
        return await uow.backups.get_by_instance_id(instance_id, status=status)


async def delete_backup(backup_id: UUID, uow: UnitOfWork) -> None:
    """Delete a backup and associated data."""
    async with uow:
        backup = await uow.backups.get(backup_id)
        if backup is None:
            raise BackupNotFoundError(f"Backup {backup_id} not found")

        restores = await uow.restores.get_by_backup_id(backup_id)
        for restore in restores:
            await uow.restores.delete(restore)

        await uow.backups.delete(backup)
        await uow.commit()

        logger.info(f"Deleted backup {backup_id} ({backup.name})")


async def update_backup_status(
    backup_id: UUID,
    status: BackupStatus,
    uow: UnitOfWork,
    error_message: str | None = None,
    size_bytes: int | None = None,
    component_statuses: dict | None = None,
    metadata_updates: BackupMetadata | None = None,
) -> Backup:
    """Update backup status after Velero operation completes.

    Args:
        backup_id: The backup record to update.
        status: The status to move the backup to.
        uow: Unit of work supplying the session.
        error_message: Failure detail, when the backup failed.
        size_bytes: Reported backup size, when known.
        component_statuses: Replacement per-component status map.
        metadata_updates: Keys to merge into ``Backup.metadata_`` (e.g. the
            resolved retention ``ttl`` / ``ttl_source``, or ``expires_at``).
            Merged, so pre-existing keys such as ``timeout`` survive. Typed as
            :class:`~styrmin_backend.services.backup.metadata.BackupMetadata`
            rather than a bare ``dict`` so a key the readers do not look up —
            Velero's own ``expiration`` spelling being the live hazard — fails
            type checking here instead of persisting into a blob nothing reads.
    """
    async with uow:
        backup = await uow.backups.get(backup_id)
        if backup is None:
            raise BackupNotFoundError(f"Backup {backup_id} not found")

        backup.status = status

        if status == BackupStatus.IN_PROGRESS and backup.started_at is None:
            backup.started_at = datetime.now(timezone.utc)

        if status in (BackupStatus.COMPLETED, BackupStatus.FAILED):
            backup.completed_at = datetime.now(timezone.utc)

        if error_message is not None:
            backup.error_message = error_message
        if size_bytes is not None:
            backup.size_bytes = size_bytes
        if component_statuses is not None:
            backup.component_statuses = component_statuses
        if metadata_updates:
            # ``metadata`` is a plain JSON column with no ``MutableDict``
            # wrapper, so SQLAlchemy does not track in-place mutation of the
            # dict. Reassigning the attribute is what marks it dirty — an
            # ``update()``/``[k] = v`` here would be silently dropped on
            # commit. ``metadata_`` is None on pre-existing rows.
            backup.metadata_ = {**(backup.metadata_ or {}), **metadata_updates}

        if status in TERMINAL_BACKUP_STATUSES:
            await end_holder(
                StepParent.of_backup(backup.id), uow, message=backup.error_message
            )
        await uow.commit()
        await uow.session.refresh(backup)  # Load server-generated fields
        return backup


async def update_backup_component_status(
    backup_id: UUID,
    component_name: str,
    component_status: str,
    uow: UnitOfWork,
    error_message: str | None = None,
) -> Backup:
    """Update the status of a single component within a backup.

    If any component has failed, the overall backup is marked as FAILED.
    If all components are completed, the overall backup is marked as COMPLETED.
    """
    async with uow:
        backup = await uow.backups.get(backup_id)
        if backup is None:
            raise BackupNotFoundError(f"Backup {backup_id} not found")

        statuses = dict(backup.component_statuses or {})
        entry: dict[str, str] = {"status": component_status}
        if error_message is not None:
            entry["error"] = error_message
        statuses[component_name] = entry
        backup.component_statuses = statuses

        # Derive overall status from component statuses
        all_statuses = [
            s.get("status", "pending") if isinstance(s, dict) else "pending"
            for s in statuses.values()
        ]
        if any(s == "failed" for s in all_statuses):
            backup.status = BackupStatus.FAILED
            backup.completed_at = datetime.now(timezone.utc)
            failed_components = [
                name
                for name, s in statuses.items()
                if isinstance(s, dict) and s.get("status") == "failed"
            ]
            backup.error_message = (
                f"Partial failure: components {failed_components} failed"
            )
            logger.warning(
                f"Backup {backup_id} marked FAILED due to component failures: "
                f"{failed_components}"
            )
        elif all(s == "completed" for s in all_statuses):
            backup.status = BackupStatus.COMPLETED
            backup.completed_at = datetime.now(timezone.utc)

        if backup.status in TERMINAL_BACKUP_STATUSES:
            await end_holder(
                StepParent.of_backup(backup.id), uow, message=backup.error_message
            )
        await uow.commit()
        await uow.session.refresh(backup)  # Load server-generated fields
        return backup


async def settle_undispatched_backup(
    backup_id: UUID,
    uow: UnitOfWork,
    error: str,
    *,
    only_if: frozenset[BackupStatus] = frozenset({BackupStatus.PENDING}),
) -> Backup | None:
    """Fail a backup whose workflow was never dispatched.

    ``create_backup`` commits a ``PENDING`` row, which reserves the deployment
    (research R4), before the caller dispatches ``execute_backup_workflow``.
    If that dispatch fails, no process ever moves the row on, so the
    deployment would stay reserved. The backup fails with ``error``, which
    releases the reservation. A backup that is no longer ``PENDING`` was
    picked up after all and is left alone.

    The sweeper also calls it with ``only_if`` set to ``PENDING`` and
    ``IN_PROGRESS``, for a backup whose workflow stopped without recording a
    result (its task-worker pod died).

    Never raises: the caller is already handling the dispatch error.

    Returns:
        The backup as it now stands, or ``None`` when its row no longer exists
        or the write failed.
    """
    try:
        async with uow:
            backup = await uow.backups.get(backup_id)
            if backup is None or backup.status not in only_if:
                return backup
        return await update_backup_status(
            backup_id=backup_id,
            status=BackupStatus.FAILED,
            uow=uow,
            error_message=error,
        )
    except Exception:  # noqa: BLE001 — must not replace the dispatch error
        logger.exception(
            f"Backup {backup_id} could not be marked FAILED after its dispatch failed"
        )
        return None


# ---------------------------------------------------------------------------
# Restore operations
# ---------------------------------------------------------------------------


async def find_in_flight_restore(
    uow: UnitOfWork, deployment_id: UUID
) -> Restore | None:
    """Return a non-terminal restore already landing in *deployment_id*, if any.

    A restore records its target as a namespace rather than a deployment FK.
    The first lookup finds the restores that record the deployment's own
    namespace, ``styrmin-<deployment_id>``, which every restore since #532
    records. A restore created by an earlier release may record another
    namespace, and a restore already in flight for the deployment must be
    found whichever namespace it was created with: the second lookup, by the
    deployment the restored backup was taken of, finds it whatever namespace it
    targets, unless that namespace belongs to another deployment. An
    environment clone restoring one of these backups into its counterpart
    lands elsewhere and is not a conflict.

    ``PENDING`` counts as in flight: ``create_restore`` writes rows ``PENDING``
    and only ``execute_restore_workflow`` promotes them to ``IN_PROGRESS``, so a
    guard reading ``IN_PROGRESS`` alone would be blind for the whole dispatch
    window.
    """
    # Ordered newest-first by the repository, so the most recent non-terminal
    # restore is the one named in the refusal.
    in_flight = await uow.restores.get_non_terminal_by_target_namespace(
        get_kubernetes_reference(deployment_id)
    )
    if in_flight:
        return in_flight[0]

    for restore in await uow.restores.get_non_terminal_by_source_deployment_id(
        deployment_id
    ):
        if not _is_other_deployment_namespace(restore.target_namespace, deployment_id):
            return restore
    return None


def _is_other_deployment_namespace(namespace: str, deployment_id: UUID) -> bool:
    """Return whether *namespace* is the ``styrmin-<id>`` of another deployment."""
    if not namespace.startswith(_DEPLOYMENT_NAMESPACE_PREFIX):
        return False
    try:
        owner = UUID(namespace.removeprefix(_DEPLOYMENT_NAMESPACE_PREFIX))
    except ValueError:
        return False
    return owner != deployment_id


async def has_in_flight_restore(uow: UnitOfWork, deployment_id: UUID) -> bool:
    """Return whether a non-terminal restore is landing in *deployment_id*.

    Uses the same lookup as the concurrent-restore guard in ``create_restore``
    (``find_in_flight_restore``), so both agree on what is in flight.
    """
    return await find_in_flight_restore(uow, deployment_id) is not None


@dataclass(frozen=True)
class RestoreTarget:
    """Where a restore lands, as :func:`resolve_restore_target` decides it.

    Never stored: ``create_restore`` records ``namespace`` and ``instance_id``
    on the ``Restore`` row.
    """

    deployment: DeploymentEntity
    #: The active instance of ``deployment``, or ``None`` when it has none.
    instance_id: UUID | None

    @property
    def namespace(self) -> str:
        """``styrmin-<deployment id>`` of ``deployment``."""
        return get_kubernetes_reference(self.deployment.id)


async def resolve_restore_target(
    backup: Backup,
    uow: UnitOfWork,
    *,
    target_deployment_id: UUID | None = None,
) -> RestoreTarget:
    """Return the deployment that receives a restore of *backup*, its namespace and its active instance.

    The one place that decides where a restore lands: no caller names a
    namespace or an instance (#532). Must be called inside an open ``uow``
    transaction.

    In-place (``target_deployment_id`` is ``None``): the deployment of the
    backup's instance. The data lands in that deployment's active instance,
    which is a later instance than the backup's when the deployment was
    upgraded since (ADR-063).

    Cross-target (environment clone): the deployment ``target_deployment_id``.
    The backup's own deployment is deliberately never resolved here — the
    source must not be guarded, flipped, or required to still exist (SC-002).

    Raises:
        BackupNotFoundError: In-place, when the backup's instance, the
            instance's deployment link, or that deployment is missing.
        DeploymentNotFoundError: Cross-target, when the deployment
            ``target_deployment_id`` is missing.
    """
    if target_deployment_id is None:
        instance = await uow.application_instances.get(backup.instance_id)
        if instance is None or instance.deployment_id is None:
            raise BackupNotFoundError(
                f"Backup {backup.id} has no associated deployment"
            )
        deployment = await uow.deployments.find(instance.deployment_id)
        if deployment is None:
            raise BackupNotFoundError(
                f"Backup {backup.id}: deployment {instance.deployment_id} not found"
            )
    else:
        deployment = await uow.deployments.find(target_deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Target deployment {target_deployment_id} not found"
            )

    active_instance = deployment.active_instance
    return RestoreTarget(
        deployment=deployment,
        instance_id=active_instance.id if active_instance is not None else None,
    )


async def create_restore(
    backup_id: UUID,
    uow: UnitOfWork,
    name: str | None = None,
    timeout: int = DEFAULT_RESTORE_TIMEOUT,
    environment_restore_id: UUID | None = None,
    target_deployment_id: UUID | None = None,
) -> tuple[Restore, UUID]:
    """Create a new restore operation from a backup.

    Resolves where the restore lands with :func:`resolve_restore_target` (the
    backup's deployment for an in-place restore, ``target_deployment_id`` for
    a cross-target one), blocks restoring an internal or a deleted deployment,
    blocks a second restore while one is still non-terminal for that
    deployment or for the same backup, and flips that deployment to RESTORING
    in the same transaction so the UI reflects the lifecycle immediately.

    The caller names neither a namespace nor an instance (#532): the row
    records the target deployment's ``styrmin-<deployment id>`` namespace and
    its active instance. Callers read ``restore.target_namespace`` to dispatch
    ``execute_restore_workflow``.

    Args:
        environment_restore_id: Links the restore to an environment restore
            as one of its constituents. ``None`` (the default) for a
            standalone per-deployment restore; the constituent's own
            lifecycle is otherwise identical (spec FR-014).
        target_deployment_id: Restore into a **different** deployment than
            the one the backup was taken from (environment clone — research
            D2.1). When given, every guard (``internal``, concurrent-restore)
            and the ``RESTORING`` flip apply to that deployment, never to the
            backup's source deployment. A counterpart already sitting in
            ``RESTORING`` because the clone put it there is *not* a conflict —
            see ``find_in_flight_restore``. ``None`` (the default) restores
            into the deployment the backup was taken of.

    Returns:
        Tuple of ``(restore_record, deployment_id)``. The deployment id is
        the **status-write target** — the deployment flipped to
        ``RESTORING`` — so the caller can dispatch the restore workflow
        without re-resolving it. For a cross-target restore that is the
        counterpart, and the caller is responsible for also passing the
        source deployment id to ``execute_restore_workflow`` (research
        D2.2).
    """
    async with uow:
        backup = await uow.backups.get(backup_id)
        if backup is None:
            raise BackupNotFoundError(f"Backup {backup_id} not found")

        target = await resolve_restore_target(
            backup, uow, target_deployment_id=target_deployment_id
        )
        deployment = target.deployment
        deployment_id = deployment.id

        if deployment.internal:
            raise InternalDeploymentError(
                f"Cannot restore internal deployment {deployment_id}"
            )
        # A restore would recreate the deleted deployment's resources in the
        # cluster and move it out of DELETED while deleted_at stays set.
        if deployment.deleted_at is not None:
            raise DeletedDeploymentRestoreError(
                f"Cannot restore into deployment {deployment_id}: the deployment "
                "was deleted. A deleted deployment's backups can be listed but "
                "not restored."
            )

        # Concurrency guard: refuse a second restore into the same deployment,
        # gated on an actual non-terminal ``Restore`` row rather than on
        # ``deployment.status == RESTORING``.
        #
        # The state alone cannot express the difference between "a restore is
        # running here" and "this deployment is *waiting* for its first
        # restore": an environment clone creates each counterpart already in
        # ``RESTORING`` so nothing reconciles it before its data arrives
        # (research D5), and gating on state therefore refused the very restore
        # that populates it — naming no restore, because there was none. A
        # refusal always names the row it collided with; when no row can be
        # named there is nothing to collide with.
        in_flight = await find_in_flight_restore(uow, deployment_id=deployment_id)
        if in_flight is not None:
            raise RestoreAlreadyInProgressError(existing_restore_id=str(in_flight.id))

        # Same-backup guard: one backup cannot be replayed twice concurrently,
        # wherever the two restores are aimed. Non-terminal (not merely
        # ``IN_PROGRESS``) for the reason above — the dispatch window is real.
        existing_restores = [
            restore
            for restore in await uow.restores.get_by_backup_id(backup_id)
            if restore.status in NON_TERMINAL_RESTORE_STATUSES
        ]
        if existing_restores:
            raise RestoreAlreadyInProgressError(
                existing_restore_id=str(existing_restores[0].id),
            )

        # Same reasoning as ``create_backup``: the id is generated up front so
        # the auto-generated name is final before the INSERT rather than being
        # patched after it (``Restore.name`` is unique).
        restore_id = uuid4()
        # Before the INSERT and the RESTORING flip: a busy deployment refuses
        # the restore and nothing is written (research R4, FR-024).
        await acquire_for(
            DeploymentReservationHolderKind.RESTORE, restore_id, deployment_id, uow
        )
        restore = Restore(
            id=restore_id,
            name=name or f"styrmin-{restore_id}",
            status=RestoreStatus.PENDING,
            target_namespace=target.namespace,
            backup_id=backup_id,
            target_instance_id=target.instance_id,
            metadata_={"timeout": timeout},
            environment_restore_id=environment_restore_id,
        )

        restore = await uow.restores.create(restore)

        # Flip the deployment into RESTORING so the UI/API reflect it
        # immediately. The CRD status patch happens in the restore workflow
        # (which has K8s access).
        deployment.status = DeploymentState.RESTORING
        await uow.deployments.save(deployment)

        await uow.commit()
        await uow.session.refresh(restore)  # Load server-generated fields

        logger.info(
            f"Created restore {restore.id} ({restore.name}) "
            f"from backup {backup_id} to namespace {target.namespace}"
        )
        if target_deployment_id is not None:
            logger.info(
                f"Restore {restore.id} is cross-target: source instance "
                f"{backup.instance_id} -> deployment {target_deployment_id} "
                f"(instance {target.instance_id})"
            )
        return restore, deployment_id


async def get_restore(restore_id: UUID, uow: UnitOfWork) -> Restore:
    """Get a restore by ID."""
    async with uow:
        restore = await uow.restores.get(restore_id)
        if restore is None:
            raise RestoreNotFoundError(f"Restore {restore_id} not found")
        return restore


async def get_restores(
    backup_id: UUID,
    uow: UnitOfWork,
    status: RestoreStatus | None = None,
) -> Sequence[Restore]:
    """Get all restores for a backup."""
    async with uow:
        return await uow.restores.get_by_backup_id(backup_id, status=status)


async def update_restore_status(
    restore_id: UUID,
    status: RestoreStatus,
    uow: UnitOfWork,
    error_message: str | None = None,
    component_statuses: dict | None = None,
) -> Restore:
    """Update restore status after Velero operation completes."""
    async with uow:
        restore = await uow.restores.get(restore_id)
        if restore is None:
            raise RestoreNotFoundError(f"Restore {restore_id} not found")

        restore.status = status

        if status == RestoreStatus.IN_PROGRESS and restore.started_at is None:
            restore.started_at = datetime.now(timezone.utc)

        if status in (RestoreStatus.COMPLETED, RestoreStatus.FAILED):
            restore.completed_at = datetime.now(timezone.utc)

        if error_message is not None:
            restore.error_message = error_message
        if component_statuses is not None:
            restore.component_statuses = component_statuses

        if status in TERMINAL_RESTORE_STATUSES:
            await end_holder(
                StepParent.of_restore(restore.id), uow, message=restore.error_message
            )
        await uow.commit()
        await uow.session.refresh(restore)  # Load server-generated fields
        return restore


async def settle_undispatched_restore(
    restore_id: UUID,
    deployment_id: UUID,
    uow: UnitOfWork,
    error: str,
    *,
    only_if: frozenset[RestoreStatus] = frozenset({RestoreStatus.PENDING}),
) -> Restore | None:
    """Fail a restore whose workflow was never dispatched, and its deployment.

    ``create_restore`` commits a ``PENDING`` row and moves the deployment to
    ``RESTORING`` before the caller dispatches ``execute_restore_workflow``. If
    that dispatch fails, nothing else settles either row: no process picks up a
    ``PENDING`` restore, and while ``find_in_flight_restore`` returns it, agent
    status reports cannot move the deployment out of ``RESTORING``. Both are
    failed in one transaction, the way the workflow fails a restore it could not
    finish. A restore that is no longer ``PENDING`` was picked up by the
    workflow after all, so it and the deployment are left alone.

    The sweeper also calls it with ``only_if`` set to ``PENDING`` and
    ``IN_PROGRESS``, for a restore whose workflow stopped without recording a
    result (its task-worker pod died).

    Never raises: the caller is already handling the dispatch error, and a
    second error here must not replace it.

    Returns:
        The restore as it now stands, or ``None`` when its row no longer exists
        or the write failed.
    """
    try:
        async with uow:
            restore = await uow.restores.get(restore_id)
            if restore is None:
                logger.warning(
                    f"Restore {restore_id} could not be marked FAILED after its "
                    "dispatch failed: the record no longer exists"
                )
            elif restore.status not in only_if:
                return restore
            else:
                restore.status = RestoreStatus.FAILED
                restore.completed_at = datetime.now(timezone.utc)
                restore.error_message = error
                await end_holder(StepParent.of_restore(restore.id), uow, message=error)

            deployment = await uow.deployments.find(deployment_id)
            if deployment is None:
                logger.warning(
                    f"Deployment {deployment_id} could not be marked FAILED after "
                    f"the dispatch of restore {restore_id} failed: it no longer exists"
                )
            elif deployment.status == DeploymentState.RESTORING:
                deployment.status = DeploymentState.FAILED
                await uow.deployments.save(deployment)

            await uow.commit()
            if restore is not None:
                await uow.session.refresh(restore)  # Load server-generated fields
            return restore
    except Exception:  # noqa: BLE001 — must not replace the dispatch error
        logger.exception(
            f"Restore {restore_id} could not be marked FAILED after its dispatch failed"
        )
        return None


async def update_restore_component_status(
    restore_id: UUID,
    component_name: str,
    component_status: str,
    uow: UnitOfWork,
    error_message: str | None = None,
) -> Restore:
    """Update the status of a single component within a restore.

    If any component has failed, the overall restore is marked as FAILED.
    If all components are completed, the overall restore is marked as COMPLETED.
    """
    async with uow:
        restore = await uow.restores.get(restore_id)
        if restore is None:
            raise RestoreNotFoundError(f"Restore {restore_id} not found")

        statuses = dict(restore.component_statuses or {})
        entry: dict[str, str] = {"status": component_status}
        if error_message is not None:
            entry["error"] = error_message
        statuses[component_name] = entry
        restore.component_statuses = statuses

        # Derive overall status from component statuses
        all_statuses = [
            s.get("status", "pending") if isinstance(s, dict) else "pending"
            for s in statuses.values()
        ]
        if any(s == "failed" for s in all_statuses):
            restore.status = RestoreStatus.FAILED
            restore.completed_at = datetime.now(timezone.utc)
            failed_components = [
                name
                for name, s in statuses.items()
                if isinstance(s, dict) and s.get("status") == "failed"
            ]
            restore.error_message = (
                f"Partial failure: components {failed_components} failed"
            )
            logger.warning(
                f"Restore {restore_id} marked FAILED due to component failures: "
                f"{failed_components}"
            )
        elif all(s == "completed" for s in all_statuses):
            restore.status = RestoreStatus.COMPLETED
            restore.completed_at = datetime.now(timezone.utc)

        if restore.status in TERMINAL_RESTORE_STATUSES:
            await end_holder(
                StepParent.of_restore(restore.id), uow, message=restore.error_message
            )
        await uow.commit()
        await uow.session.refresh(restore)  # Load server-generated fields
        return restore
