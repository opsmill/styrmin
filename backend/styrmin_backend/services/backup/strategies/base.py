from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from styrmin_backend.agent.service.kubernetes.velero.resources import (
        VeleroBackupHook,
        VeleroRestoreHook,
    )


class BackupStrategy(ABC):
    """Abstract base class for backup strategies."""

    #: The pre-backup hook dumps the component's data into the backup volume, so a
    #: backup in which Velero copied no backup volume of a pod holds no dump (#560).
    writes_dump: ClassVar[bool] = False

    @abstractmethod
    def get_hooks(
        self,
        namespace: str,
        component_name: str,
        config: dict[str, Any],
    ) -> list[VeleroBackupHook]:
        """Return Velero backup hooks for this strategy."""

    @abstractmethod
    def get_restore_hooks(
        self,
        namespace: str,
        component_name: str,
        config: dict[str, Any],
    ) -> list[VeleroRestoreHook]:
        """Return Velero restore hooks for this strategy."""

    @abstractmethod
    def get_backup_volumes(
        self,
        component_name: str,
        config: dict[str, Any],
    ) -> list[str]:
        """Return the list of volume names to back up for this component."""


class DumpBackupStrategy(BackupStrategy):
    """Base class of the strategies whose pre-backup hook writes a dump to the backup volume."""

    writes_dump = True

    def get_backup_volumes(
        self,
        component_name: str,
        config: dict[str, Any],
    ) -> list[str]:
        return [config.get("backup_volume", "backup")]
