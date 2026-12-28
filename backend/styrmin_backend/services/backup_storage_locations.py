"""Provides the backup storage location services."""

from __future__ import annotations

from typing import Sequence
from uuid import UUID

from loguru import logger

from styrmin_backend.db.models import BackupStorageLocation
from styrmin_backend.services.capabilities import compute_environment_capabilities
from styrmin_backend.services.exceptions import (
    BackupStorageLocationAlreadyExistsError,
    BackupStorageLocationCleanupError,
    BackupStorageLocationInUseError,
    BackupStorageLocationNotFoundError,
    EnvironmentNotFoundError,
)
from styrmin_backend.services.unit_of_work import UnitOfWork
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    SyncBslArguments,
)
from styrmin_backend.orchestration.dispatch import start_agent_operation

# Namespace of the Velero object and credentials Secret that Styrmin creates
# for a backup storage location.
BSL_CLUSTER_NAMESPACE = "styrmin"


async def create_backup_storage_location(
    name: str,
    endpoint: str,
    bucket: str,
    region: str,
    access_key_id: str,
    secret_access_key: str,
    uow: UnitOfWork,
) -> BackupStorageLocation:
    """Create a backup storage location with the given parameters."""
    async with uow:
        existing = await uow.backup_storage_locations.get_by_name(name)
        if existing:
            raise BackupStorageLocationAlreadyExistsError(
                f"A backup storage location with name '{name}' already exists."
            )

        bsl = await uow.backup_storage_locations.create(
            BackupStorageLocation(
                name=name,
                endpoint=endpoint,
                bucket=bucket,
                region=region,
                access_key_id=access_key_id,
                secret_access_key=secret_access_key,
            )
        )
        # Read back by id: the name can change once the location is committed (#510).
        backup_storage_location_id = bsl.id
        await uow.commit()
        created = await uow.backup_storage_locations.get(backup_storage_location_id)
        assert created is not None, "BSL should be created successfully"
        return created


async def get_backup_storage_locations(
    uow: UnitOfWork,
) -> Sequence[BackupStorageLocation]:
    """Get all backup storage locations."""
    async with uow:
        return await uow.backup_storage_locations.get_all()


async def get_backup_storage_location(
    backup_storage_location_id: UUID, uow: UnitOfWork
) -> BackupStorageLocation:
    """Get a backup storage location by its id."""
    async with uow:
        bsl = await uow.backup_storage_locations.get(backup_storage_location_id)
        if bsl is None:
            raise BackupStorageLocationNotFoundError(
                f"Backup storage location with id {backup_storage_location_id} not found."
            )
        return bsl


async def update_backup_storage_location(
    backup_storage_location_id: UUID,
    uow: UnitOfWork,
    name: str | None = None,
    endpoint: str | None = None,
    bucket: str | None = None,
    region: str | None = None,
    access_key_id: str | None = None,
    secret_access_key: str | None = None,
) -> BackupStorageLocation:
    """Update a backup storage location. Only provided fields are updated."""
    async with uow:
        bsl = await uow.backup_storage_locations.get(backup_storage_location_id)
        if bsl is None:
            raise BackupStorageLocationNotFoundError(
                f"Backup storage location with id {backup_storage_location_id} not found."
            )

        name_changed = name is not None and name != bsl.name

        if name_changed:
            existing = await uow.backup_storage_locations.get_by_name(name)
            if existing is not None:
                raise BackupStorageLocationAlreadyExistsError(
                    f"A backup storage location with name '{name}' already exists."
                )

        if name is not None:
            bsl.name = name
        if endpoint is not None:
            bsl.endpoint = endpoint
        if bucket is not None:
            bsl.bucket = bucket
        if region is not None:
            bsl.region = region
        if access_key_id is not None:
            bsl.access_key_id = access_key_id
        if secret_access_key is not None:
            bsl.secret_access_key = secret_access_key

        await uow.commit()
        updated = await uow.backup_storage_locations.get(backup_storage_location_id)
        assert updated is not None
        return updated


async def sync_bsl(arguments: SyncBslArguments, uow: UnitOfWork) -> None:
    """Start a ``sync_bsl`` agent operation when the caller commits ``uow``.

    A failure of the operation is recorded on its run and in the agent's log.
    Nothing on the storage location records it.
    """
    operation_id = await start_agent_operation(
        AgentOperationKind.SYNC_BSL, arguments, uow=uow
    )
    logger.info(
        f"Starting sync_bsl {arguments.action} for storage location "
        f"{arguments.bsl_id} as agent operation {operation_id}"
    )


async def request_bsl_cluster_cleanup(bsl_id: UUID, uow: UnitOfWork) -> None:
    """Start the removal of a location's objects from the cluster, when ``uow`` is committed.

    The agent deletes the Velero ``BackupStorageLocation`` and the credentials
    Secret that carry the location's id label.

    Raises:
        Exception: Whatever the database raises when the operation cannot be
            started. Callers decide whether that blocks their operation.
    """
    await sync_bsl(
        SyncBslArguments(
            action="delete", bsl_id=bsl_id, namespace=BSL_CLUSTER_NAMESPACE
        ),
        uow,
    )


async def get_bsl_assignment(
    environment_id: UUID, uow: UnitOfWork
) -> tuple[UUID, UUID] | None:
    """The ``(location id, cluster id)`` an environment uses, or ``None`` without a location.

    Call it *before* the environment's assignment or row changes, because it
    reads the current assignment.
    """
    async with uow:
        environment = await uow.environments.get(environment_id)
        if environment is None or environment.backup_storage_location_id is None:
            return None
        return environment.backup_storage_location_id, environment.cluster_id


async def request_bsl_cluster_cleanup_if_unused(
    bsl_id: UUID, cluster_id: UUID, uow: UnitOfWork
) -> bool:
    """Submit the cluster cleanup of a location that no environment of the cluster uses.

    Call it *after* the change that stopped an environment from using the
    location is committed. The check is a count query on the database, not
    the location's ``environments`` list, which a session keeps after a
    commit and which still holds the environment that was just deleted.

    Returns:
        ``True`` when the cleanup was submitted, ``False`` when another
        environment of the cluster still uses the location.

    Raises:
        Exception: Whatever ``request_bsl_cluster_cleanup`` raises.
    """
    async with uow:
        still_used = await uow.environments.count_using_backup_storage_location(
            bsl_id, cluster_id
        )
    if still_used:
        return False
    await request_bsl_cluster_cleanup(bsl_id, uow)
    await uow.commit()
    return True


async def delete_backup_storage_location(
    backup_storage_location_id: UUID, uow: UnitOfWork
) -> None:
    """Delete a backup storage location and remove it from the cluster.

    The cleanup is submitted every time, also for a location that never had
    objects in the cluster: the database does not record whether they exist.
    The removal finds nothing to delete and completes without an error.

    Raises:
        BackupStorageLocationNotFoundError: The location does not exist.
        BackupStorageLocationInUseError: Environments still use the location.
        BackupStorageLocationCleanupError: The cluster cleanup could not be
            submitted. The location is kept, because once its row is gone
            nothing records that the cluster objects exist.
    """
    async with uow:
        bsl = await uow.backup_storage_locations.get(backup_storage_location_id)
        if bsl is None:
            raise BackupStorageLocationNotFoundError(
                f"Backup storage location with id {backup_storage_location_id} not found."
            )

        if bsl.environments:
            env_names = [env.name for env in bsl.environments]
            raise BackupStorageLocationInUseError(environment_names=env_names)

        bsl_name = bsl.name
        # Delete the row before the submission, so a database refusal shows up
        # before anything is submitted. A refused submission rolls the delete back.
        await uow.backup_storage_locations.delete(bsl)
        await uow.session.flush()

        try:
            await request_bsl_cluster_cleanup(backup_storage_location_id, uow)
        except Exception as exc:
            logger.warning(
                "bsl_delete_cleanup_submission_failed bsl_id={} bsl_name={} error={}",
                backup_storage_location_id,
                bsl_name,
                exc,
            )
            raise BackupStorageLocationCleanupError(bsl_name) from exc

        await uow.commit()


async def assign_backup_storage_location(
    environment_id: UUID,
    backup_storage_location_id: UUID,
    uow: UnitOfWork,
) -> None:
    """Assign a backup storage location to an environment."""
    async with uow:
        bsl = await uow.backup_storage_locations.get(backup_storage_location_id)
        if bsl is None:
            raise BackupStorageLocationNotFoundError(
                f"Backup storage location with id {backup_storage_location_id} not found."
            )

        environment = await uow.environments.get(environment_id)
        if environment is None:
            raise EnvironmentNotFoundError(
                f"Environment with id {environment_id} not found."
            )

        environment.backup_storage_location_id = backup_storage_location_id
        environment.backup_storage_location = bsl
        environment.capabilities = compute_environment_capabilities(environment)
        await uow.commit()


async def unassign_backup_storage_location(
    environment_id: UUID, uow: UnitOfWork
) -> None:
    """Remove the backup storage location assignment from an environment."""
    async with uow:
        environment = await uow.environments.get(environment_id)
        if environment is None:
            raise EnvironmentNotFoundError(
                f"Environment with id {environment_id} not found."
            )

        environment.backup_storage_location_id = None
        environment.backup_storage_location = None
        environment.capabilities = compute_environment_capabilities(environment)
        await uow.commit()
