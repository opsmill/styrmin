from abc import ABC, abstractmethod
from typing import Sequence
from uuid import UUID

from sqlmodel import select

from styrmin_backend.db.models import (
    ApplicationInstance,
    Backup,
    BackupStatus,
    Deployment,
)
from styrmin_backend.repository.base import BaseRepository
from styrmin_backend.repository.sqlmodel import BaseSQLModelRepository


class BackupRepository(BaseRepository[Backup], ABC):
    """Repository specific to backups."""

    @abstractmethod
    async def get_by_instance_id(
        self, instance_id: UUID, status: BackupStatus | None = None
    ) -> Sequence[Backup]:
        raise NotImplementedError()

    @abstractmethod
    async def get_by_deployment_id(
        self, deployment_id: UUID, status: BackupStatus | None = None
    ) -> Sequence[Backup]:
        raise NotImplementedError()

    @abstractmethod
    async def get_by_deployment_and_name(
        self, deployment_id: UUID, name: str
    ) -> Backup | None:
        raise NotImplementedError()

    @abstractmethod
    async def has_in_progress_backup(self, instance_id: UUID) -> Backup | None:
        raise NotImplementedError()


class SQLModelBackupRepository(BaseSQLModelRepository[Backup], BackupRepository):
    """The async SQLModel backup repository."""

    model_class = Backup

    async def get_by_instance_id(
        self, instance_id: UUID, status: BackupStatus | None = None
    ) -> Sequence[Backup]:
        """Get backups for an instance, optionally filtered by status."""
        statement = select(self.model_class).where(
            self.model_class.instance_id == instance_id
        )
        if status is not None:
            statement = statement.where(self.model_class.status == status)
        statement = statement.order_by(
            self.model_class.created_on.desc(),  # type: ignore[union-attr]
            self.model_class.id.desc(),  # type: ignore[union-attr]
        )
        result = await self.session.exec(statement)
        return result.all()

    async def get_by_deployment_id(
        self, deployment_id: UUID, status: BackupStatus | None = None
    ) -> Sequence[Backup]:
        """Get the backups of every instance of a deployment, newest first.

        An internal deployment has no listed backups, as the API hides it.
        """
        statement = (
            select(self.model_class)
            .join(
                ApplicationInstance,
                self.model_class.instance_id == ApplicationInstance.id,  # type: ignore[arg-type]
            )
            .join(
                Deployment,
                ApplicationInstance.deployment_id == Deployment.id,  # type: ignore[arg-type]
            )
            .where(ApplicationInstance.deployment_id == deployment_id)
            .where(Deployment.internal.is_(False))  # type: ignore[attr-defined]
        )
        if status is not None:
            statement = statement.where(self.model_class.status == status)
        # The id breaks ties, so --last picks the same backup on every call.
        statement = statement.order_by(
            self.model_class.created_on.desc(),  # type: ignore[union-attr]
            self.model_class.id.desc(),  # type: ignore[union-attr]
        )
        result = await self.session.exec(statement)
        return result.all()

    async def get_by_deployment_and_name(
        self, deployment_id: UUID, name: str
    ) -> Backup | None:
        """Get the backup of any instance of a deployment that has this name, if any.

        Joins through the instance, because a backup that the previous release
        created during a rolling update has no ``deployment_id``.
        """
        statement = (
            select(self.model_class)
            .join(
                ApplicationInstance,
                self.model_class.instance_id == ApplicationInstance.id,  # type: ignore[arg-type]
            )
            .where(
                ApplicationInstance.deployment_id == deployment_id,
                self.model_class.name == name,
            )
        )
        result = await self.session.exec(statement)
        return result.first()

    async def has_in_progress_backup(self, instance_id: UUID) -> Backup | None:
        """Check if there is an in-progress backup for the given instance."""
        statement = select(self.model_class).where(
            self.model_class.instance_id == instance_id,
            self.model_class.status == BackupStatus.IN_PROGRESS,
        )
        result = await self.session.exec(statement)
        return result.first()
