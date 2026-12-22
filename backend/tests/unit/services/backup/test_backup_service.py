"""Unit tests for BackupService."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from styrmin_backend.db.models import (
    ApplicationInstance,
    Backup,
    BackupStatus,
    Restore,
    RestoreStatus,
)
from styrmin_backend.services.backup.metadata import velero_backup_name
from styrmin_backend.services.backup.service import (
    DEFAULT_BACKUP_TIMEOUT,
    create_backup,
    delete_backup,
    get_backup,
    get_backups,
    get_strategy,
    update_backup,
    update_backup_component_status,
    update_backup_status,
)
from styrmin_backend.services.backup.strategies.action import ActionBackupStrategy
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
    InstanceNotFoundError,
    ValidationError,
)
from tests.unit.services.fakes import FakeUnitOfWork, make_uow


def _instance(deployment_id: UUID | None = None) -> ApplicationInstance:
    """An instance of ``deployment_id``, or of a new deployment."""
    return ApplicationInstance(
        application_version="1.0.0", deployment_id=deployment_id or uuid4()
    )


def _backup_of(
    instance: ApplicationInstance,
    name: str = "nightly",
    status: BackupStatus = BackupStatus.COMPLETED,
    description: str | None = None,
) -> Backup:
    """A backup of ``instance``, with the deployment ``create_backup`` would store."""
    return Backup(
        name=name,
        status=status,
        instance_id=instance.id,
        deployment_id=instance.deployment_id,
        description=description,
    )


class TestGetStrategy:
    def test_disk_strategy(self) -> None:
        strategy = get_strategy("disk")
        assert isinstance(strategy, DiskSnapshotStrategy)

    def test_postgres_strategy(self) -> None:
        strategy = get_strategy("postgres")
        assert isinstance(strategy, PostgresBackupStrategy)

    def test_neo4j_strategy(self) -> None:
        strategy = get_strategy("neo4j")
        assert isinstance(strategy, Neo4jBackupStrategy)

    def test_mariadb_strategy(self) -> None:
        strategy = get_strategy("mariadb")
        assert isinstance(strategy, MariadbBackupStrategy)

    def test_mongodb_strategy(self) -> None:
        strategy = get_strategy("mongodb")
        assert isinstance(strategy, MongodbBackupStrategy)

    def test_action_strategy(self) -> None:
        strategy = get_strategy("action")
        assert isinstance(strategy, ActionBackupStrategy)

    def test_unknown_strategy_raises(self) -> None:
        with pytest.raises(ValueError, match="Unknown backup kind"):
            get_strategy("unknown")


class TestCreateBackup:
    @pytest.mark.anyio
    async def test_create_backup_success(self) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        backup = await create_backup(
            instance_id=instance.id,
            uow=uow,
            name="test-backup",
        )

        assert backup.name == "test-backup"
        assert backup.status == BackupStatus.PENDING
        assert backup.instance_id == instance.id
        assert uow.committed is True

    @pytest.mark.anyio
    async def test_create_backup_stores_the_deployment_of_the_instance(self) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        backup = await create_backup(instance_id=instance.id, uow=uow)

        assert backup.deployment_id == instance.deployment_id

    @pytest.mark.anyio
    async def test_create_backup_for_unknown_instance_raises_not_found(self) -> None:
        uow = make_uow()

        with pytest.raises(InstanceNotFoundError):
            await create_backup(instance_id=uuid4(), uow=uow, name="nightly")

        assert uow.backups.models == []

    @pytest.mark.anyio
    async def test_create_backup_generates_name(self) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        backup = await create_backup(
            instance_id=instance.id,
            uow=uow,
        )

        assert backup.name == f"styrmin-{backup.id}"
        assert backup.status == BackupStatus.PENDING

    @pytest.mark.anyio
    async def test_create_backup_concurrent_prevention(self) -> None:
        instance = _instance()
        existing = _backup_of(
            instance, name="existing-backup", status=BackupStatus.IN_PROGRESS
        )
        uow = make_uow(backups=[existing], instances=[instance])

        with pytest.raises(BackupAlreadyInProgressError):
            await create_backup(
                instance_id=instance.id,
                uow=uow,
                name="new-backup",
            )

    @pytest.mark.anyio
    async def test_create_backup_with_component_configs(self) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        backup = await create_backup(
            instance_id=instance.id,
            uow=uow,
            name="test-backup",
            target_namespace="test-ns",
            component_configs={
                "web": {"kind": "disk", "volume": "data"},
                "db": {"kind": "postgres"},
            },
        )

        assert backup.component_statuses is not None
        assert "web" in backup.component_statuses
        assert "db" in backup.component_statuses
        assert backup.component_statuses["web"]["status"] == "pending"
        assert backup.component_statuses["db"]["status"] == "pending"
        # Original config fields must be preserved for the workflow layer
        assert backup.component_statuses["web"]["kind"] == "disk"
        assert backup.component_statuses["web"]["volume"] == "data"
        assert backup.component_statuses["db"]["kind"] == "postgres"

    @pytest.mark.anyio
    async def test_create_backup_pending_does_not_block(self) -> None:
        """A PENDING backup should not block creation of a new backup."""
        instance = _instance()
        existing = _backup_of(
            instance, name="pending-backup", status=BackupStatus.PENDING
        )
        uow = make_uow(backups=[existing], instances=[instance])

        backup = await create_backup(
            instance_id=instance.id,
            uow=uow,
            name="new-backup",
        )

        assert backup.name == "new-backup"

    @pytest.mark.anyio
    async def test_create_backup_with_description(self) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        backup = await create_backup(
            instance_id=instance.id,
            uow=uow,
            name="  before-upgrade  ",
            description="  Taken before 2.0  ",
        )

        assert backup.name == "before-upgrade"
        assert backup.description == "Taken before 2.0"

    @pytest.mark.anyio
    @pytest.mark.parametrize("name", [None, "", "   "])
    async def test_create_backup_default_name_without_description(
        self, name: str | None
    ) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        backup = await create_backup(instance_id=instance.id, uow=uow, name=name)

        assert backup.name == f"styrmin-{backup.id}"
        assert backup.description is None

    @pytest.mark.anyio
    async def test_create_backup_rejects_too_long_description(self) -> None:
        with pytest.raises(ValidationError):
            await create_backup(
                instance_id=uuid4(), uow=make_uow(), description="x" * 2001
            )

    @pytest.mark.anyio
    async def test_create_backup_duplicate_name_in_instance_rejected(self) -> None:
        instance = _instance()
        existing = _backup_of(instance, name="nightly")
        uow = make_uow(backups=[existing], instances=[instance])

        with pytest.raises(BackupNameAlreadyExistsError):
            await create_backup(instance_id=instance.id, uow=uow, name=" nightly ")

    @pytest.mark.anyio
    async def test_create_backup_name_of_an_earlier_instance_rejected(self) -> None:
        """The backup history lists every instance, so names are unique per deployment."""
        earlier = _instance()
        current = _instance(deployment_id=earlier.deployment_id)
        existing = _backup_of(earlier, name="nightly")
        uow = make_uow(backups=[existing], instances=[earlier, current])

        with pytest.raises(BackupNameAlreadyExistsError) as exc_info:
            await create_backup(instance_id=current.id, uow=uow, name="nightly")

        assert exc_info.value.error_code == "ALREADY_EXISTS"
        assert exc_info.value.error_metadata == {"existing_backup_id": str(existing.id)}
        assert uow.backups.models == [existing]

    @pytest.mark.anyio
    async def test_create_backup_same_name_in_other_deployment_allowed(self) -> None:
        other = _instance()
        instance = _instance()
        existing = _backup_of(other, name="nightly")
        uow = make_uow(backups=[existing], instances=[other, instance])

        backup = await create_backup(instance_id=instance.id, uow=uow, name="nightly")

        assert backup.name == "nightly"
        assert backup.deployment_id == instance.deployment_id


class TestGetBackup:
    @pytest.mark.anyio
    async def test_get_backup_found(self) -> None:
        instance_id = uuid4()
        existing = Backup(
            name="test-backup",
            status=BackupStatus.COMPLETED,
            instance_id=instance_id,
        )
        uow = make_uow(backups=[existing])

        result = await get_backup(backup_id=existing.id, uow=uow)
        assert result.id == existing.id

    @pytest.mark.anyio
    async def test_get_backup_not_found(self) -> None:
        uow = make_uow()

        with pytest.raises(BackupNotFoundError):
            await get_backup(backup_id=uuid4(), uow=uow)


class TestUpdateBackup:
    @staticmethod
    def _backup(
        name: str = "nightly",
        instance: ApplicationInstance | None = None,
        status: BackupStatus = BackupStatus.COMPLETED,
        description: str | None = None,
    ) -> Backup:
        return _backup_of(
            instance or _instance(), name=name, status=status, description=description
        )

    @pytest.mark.anyio
    async def test_renames(self) -> None:
        backup = self._backup()
        uow = make_uow(backups=[backup])

        result = await update_backup(backup.id, uow, name="  before-upgrade  ")

        assert result.name == "before-upgrade"
        assert uow.committed

    @pytest.mark.anyio
    async def test_sets_then_clears_description(self) -> None:
        backup = self._backup()
        uow = make_uow(backups=[backup])

        result = await update_backup(backup.id, uow, description="Taken before 2.0")
        assert result.description == "Taken before 2.0"

        result = await update_backup(backup.id, uow, description="")
        assert result.description is None

    @pytest.mark.anyio
    async def test_only_one_field_sent_leaves_the_other(self) -> None:
        backup = self._backup(description="keep me")
        uow = make_uow(backups=[backup])

        result = await update_backup(backup.id, uow, name="renamed")
        assert result.name == "renamed"
        assert result.description == "keep me"

        result = await update_backup(backup.id, uow, description="new note")
        assert result.name == "renamed"
        assert result.description == "new note"

    @pytest.mark.anyio
    async def test_same_name_again_does_nothing(self) -> None:
        backup = self._backup(name="nightly")
        uow = make_uow(backups=[backup])

        result = await update_backup(backup.id, uow, name="nightly")
        assert result.name == "nightly"

    @pytest.mark.anyio
    @pytest.mark.parametrize("name", ["", "   "])
    async def test_empty_name_rejected(self, name: str) -> None:
        backup = self._backup()
        uow = make_uow(backups=[backup])

        with pytest.raises(ValidationError):
            await update_backup(backup.id, uow, name=name)
        assert backup.name == "nightly"

    @pytest.mark.anyio
    async def test_name_too_long_rejected(self) -> None:
        backup = self._backup()
        uow = make_uow(backups=[backup])

        with pytest.raises(ValidationError):
            await update_backup(backup.id, uow, name="a" * 256)

    @pytest.mark.anyio
    async def test_name_of_255_characters_accepted(self) -> None:
        backup = self._backup()
        uow = make_uow(backups=[backup])

        result = await update_backup(backup.id, uow, name="a" * 255)
        assert result.name == "a" * 255

    @pytest.mark.anyio
    async def test_description_too_long_rejected(self) -> None:
        backup = self._backup()
        uow = make_uow(backups=[backup])

        with pytest.raises(ValidationError):
            await update_backup(backup.id, uow, description="a" * 2001)

    @pytest.mark.anyio
    async def test_duplicate_name_in_same_instance_rejected(self) -> None:
        instance = _instance()
        taken = self._backup(name="before-upgrade", instance=instance)
        backup = self._backup(name="nightly", instance=instance)
        uow = make_uow(backups=[taken, backup])

        with pytest.raises(BackupNameAlreadyExistsError) as exc_info:
            await update_backup(backup.id, uow, name="before-upgrade")

        assert exc_info.value.error_metadata == {"existing_backup_id": str(taken.id)}
        assert backup.name == "nightly"

    @pytest.mark.anyio
    async def test_name_of_a_backup_of_an_earlier_instance_rejected(self) -> None:
        """The backup history lists every instance, so names are unique per deployment."""
        earlier = _instance()
        current = _instance(deployment_id=earlier.deployment_id)
        taken = self._backup(name="before-upgrade", instance=earlier)
        backup = self._backup(name="nightly", instance=current)
        uow = make_uow(backups=[taken, backup])

        with pytest.raises(BackupNameAlreadyExistsError) as exc_info:
            await update_backup(backup.id, uow, name="before-upgrade")

        assert exc_info.value.error_code == "ALREADY_EXISTS"
        assert exc_info.value.error_metadata == {"existing_backup_id": str(taken.id)}
        assert backup.name == "nightly"

    @pytest.mark.anyio
    async def test_same_name_in_other_deployment_allowed(self) -> None:
        other = self._backup(name="before-upgrade")
        backup = self._backup(name="nightly")
        assert other.deployment_id != backup.deployment_id
        uow = make_uow(backups=[other, backup])

        result = await update_backup(backup.id, uow, name="before-upgrade")
        assert result.name == "before-upgrade"

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "metadata",
        [
            pytest.param({"velero_backup_name": "pre-migration"}, id="legacy"),
            pytest.param({"timeout": 1800}, id="default"),
        ],
    )
    async def test_rename_never_writes_the_velero_backup_name(
        self, metadata: dict
    ) -> None:
        """A rename leaves the stored Velero name as it was, or absent (FR-009)."""
        backup = self._backup(name="pre-migration")
        backup.metadata_ = dict(metadata)
        uow = make_uow(backups=[backup])

        result = await update_backup(
            backup.id, uow, name="golden", description="renamed"
        )

        assert result.name == "golden"
        assert result.metadata_ == metadata

    @staticmethod
    def _previous_release_backup(instance: ApplicationInstance, name: str) -> Backup:
        """A backup as the previous release stores it during a rolling update."""
        return Backup(
            name=name,
            status=BackupStatus.COMPLETED,
            instance_id=instance.id,
            metadata_={"timeout": 1800},
        )

    @pytest.mark.anyio
    async def test_rename_keeps_the_velero_object_of_a_previous_release_backup(
        self,
    ) -> None:
        instance = _instance()
        backup = self._previous_release_backup(instance, "golden")
        uow = make_uow(backups=[backup], instances=[instance])

        result = await update_backup(backup.id, uow, name="renamed")

        assert result.name == "renamed"
        assert result.deployment_id == instance.deployment_id
        assert result.metadata_ == {"timeout": 1800, "velero_backup_name": "golden"}
        assert velero_backup_name(result) == "golden"

    @pytest.mark.anyio
    async def test_rename_of_a_default_named_previous_release_backup(self) -> None:
        instance = _instance()
        backup = self._previous_release_backup(instance, "placeholder")
        backup.name = f"styrmin-{backup.id}"
        uow = make_uow(backups=[backup], instances=[instance])

        result = await update_backup(backup.id, uow, name="renamed")

        assert result.deployment_id == instance.deployment_id
        assert result.metadata_ == {"timeout": 1800}
        assert velero_backup_name(result) == f"styrmin-{backup.id}"

    @pytest.mark.anyio
    async def test_describing_a_previous_release_backup_keeps_its_velero_object(
        self,
    ) -> None:
        instance = _instance()
        backup = self._previous_release_backup(instance, "golden")
        uow = make_uow(backups=[backup], instances=[instance])

        result = await update_backup(backup.id, uow, description="Known good")

        assert result.description == "Known good"
        assert velero_backup_name(result) == "golden"

    @pytest.mark.anyio
    async def test_rename_of_a_previous_release_backup_to_a_used_name_rejected(
        self,
    ) -> None:
        instance = _instance()
        backup = self._previous_release_backup(instance, "golden")
        other = _backup_of(instance, name="nightly")
        uow = make_uow(backups=[backup, other], instances=[instance])

        with pytest.raises(BackupNameAlreadyExistsError) as exc_info:
            await update_backup(backup.id, uow, name="nightly")

        assert exc_info.value.error_metadata == {"existing_backup_id": str(other.id)}
        assert (backup.name, backup.deployment_id) == ("golden", None)

    @pytest.mark.anyio
    async def test_in_progress_backup_can_be_renamed(self) -> None:
        backup = self._backup(status=BackupStatus.IN_PROGRESS)
        uow = make_uow(backups=[backup])

        result = await update_backup(backup.id, uow, name="renamed")
        assert result.name == "renamed"
        assert result.status == BackupStatus.IN_PROGRESS

    @pytest.mark.anyio
    async def test_unknown_backup_raises_not_found(self) -> None:
        uow = make_uow()

        with pytest.raises(BackupNotFoundError):
            await update_backup(uuid4(), uow, name="x")


class TestGetBackups:
    @pytest.mark.anyio
    async def test_get_backups_by_instance(self) -> None:
        instance_id = uuid4()
        other_instance_id = uuid4()
        b1 = Backup(
            name="b1",
            status=BackupStatus.COMPLETED,
            instance_id=instance_id,
        )
        b2 = Backup(
            name="b2",
            status=BackupStatus.PENDING,
            instance_id=instance_id,
        )
        b3 = Backup(
            name="b3",
            status=BackupStatus.COMPLETED,
            instance_id=other_instance_id,
        )
        uow = make_uow(backups=[b1, b2, b3])

        results = await get_backups(uow, instance_id=instance_id)
        assert len(results) == 2

    @pytest.mark.anyio
    async def test_get_backups_with_status_filter(self) -> None:
        instance_id = uuid4()
        b1 = Backup(
            name="b1",
            status=BackupStatus.COMPLETED,
            instance_id=instance_id,
        )
        b2 = Backup(
            name="b2",
            status=BackupStatus.PENDING,
            instance_id=instance_id,
        )
        uow = make_uow(backups=[b1, b2])

        results = await get_backups(
            uow, instance_id=instance_id, status=BackupStatus.COMPLETED
        )
        assert len(results) == 1
        assert results[0].name == "b1"

    @staticmethod
    def _deployment_history() -> tuple[FakeUnitOfWork, ApplicationInstance]:
        """One deployment with an old and a new instance, plus another deployment."""
        deployment_id = uuid4()
        old = ApplicationInstance(
            application_version="1.0.0", deployment_id=deployment_id
        )
        new = ApplicationInstance(
            application_version="2.0.0", deployment_id=deployment_id
        )
        other = ApplicationInstance(application_version="1.0.0", deployment_id=uuid4())
        base = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)
        backups = [
            Backup(
                name="before-upgrade",
                status=BackupStatus.COMPLETED,
                instance_id=old.id,
                created_on=base,
            ),
            Backup(
                name="after-upgrade",
                status=BackupStatus.FAILED,
                instance_id=new.id,
                created_on=base + timedelta(minutes=2),
            ),
            Backup(
                name="other-deployment",
                status=BackupStatus.COMPLETED,
                instance_id=other.id,
                created_on=base + timedelta(minutes=1),
            ),
        ]
        uow = make_uow(backups=backups, instances=[old, new, other])
        return uow, old

    @pytest.mark.anyio
    async def test_get_backups_by_deployment_returns_every_instance(self) -> None:
        uow, old = self._deployment_history()

        results = await get_backups(uow, deployment_id=old.deployment_id)

        assert [b.name for b in results] == ["after-upgrade", "before-upgrade"]

    @pytest.mark.anyio
    async def test_get_backups_by_deployment_with_status_filter(self) -> None:
        uow, old = self._deployment_history()

        results = await get_backups(
            uow, deployment_id=old.deployment_id, status=BackupStatus.COMPLETED
        )

        assert [b.name for b in results] == ["before-upgrade"]

    @pytest.mark.anyio
    async def test_get_backups_by_instance_returns_only_that_instance(self) -> None:
        uow, old = self._deployment_history()

        results = await get_backups(uow, instance_id=old.id)

        assert [b.name for b in results] == ["before-upgrade"]

    @pytest.mark.anyio
    async def test_get_backups_with_both_identifiers_raises(self) -> None:
        uow, old = self._deployment_history()

        with pytest.raises(AmbiguousIdentifierError, match="exactly one") as exc_info:
            await get_backups(uow, deployment_id=old.deployment_id, instance_id=old.id)

        assert exc_info.value.error_code == "VALIDATION_ERROR"

    @pytest.mark.anyio
    async def test_get_backups_with_no_identifier_raises(self) -> None:
        uow, _ = self._deployment_history()

        with pytest.raises(AmbiguousIdentifierError, match="exactly one") as exc_info:
            await get_backups(uow)

        assert exc_info.value.error_code == "VALIDATION_ERROR"

    @pytest.mark.anyio
    async def test_get_backups_breaks_a_created_on_tie_by_id(self) -> None:
        uow, old = self._deployment_history()
        twin = Backup(
            name="same-time",
            status=BackupStatus.COMPLETED,
            instance_id=old.id,
            created_on=uow.backups.models[0].created_on,
        )
        uow.backups.models.append(twin)

        results = await get_backups(
            uow, deployment_id=old.deployment_id, status=BackupStatus.COMPLETED
        )

        expected = sorted([twin.id, uow.backups.models[0].id], reverse=True)
        assert [b.id for b in results] == expected


class TestDeleteBackup:
    @pytest.mark.anyio
    async def test_delete_backup_success(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="to-delete",
            status=BackupStatus.COMPLETED,
            instance_id=instance_id,
        )
        uow = make_uow(backups=[backup])

        await delete_backup(backup_id=backup.id, uow=uow)

        assert uow.committed is True
        assert len(uow.backups.models) == 0

    @pytest.mark.anyio
    async def test_delete_backup_not_found(self) -> None:
        uow = make_uow()

        with pytest.raises(BackupNotFoundError):
            await delete_backup(backup_id=uuid4(), uow=uow)

    @pytest.mark.anyio
    async def test_delete_backup_cascades_restores(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="backup-with-restores",
            status=BackupStatus.COMPLETED,
            instance_id=instance_id,
        )
        restore = Restore(
            name="restore-1",
            status=RestoreStatus.COMPLETED,
            backup_id=backup.id,
            target_namespace="test-ns",
        )
        uow = make_uow(backups=[backup], restores=[restore])

        await delete_backup(backup_id=backup.id, uow=uow)

        assert len(uow.backups.models) == 0
        assert len(uow.restores.models) == 0


class TestUpdateBackupStatus:
    @pytest.mark.anyio
    async def test_update_to_in_progress(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="test-backup",
            status=BackupStatus.PENDING,
            instance_id=instance_id,
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_status(
            backup_id=backup.id,
            status=BackupStatus.IN_PROGRESS,
            uow=uow,
        )

        assert result.status == BackupStatus.IN_PROGRESS
        assert result.started_at is not None

    @pytest.mark.anyio
    async def test_update_to_completed(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="test-backup",
            status=BackupStatus.IN_PROGRESS,
            instance_id=instance_id,
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_status(
            backup_id=backup.id,
            status=BackupStatus.COMPLETED,
            uow=uow,
            size_bytes=1024,
        )

        assert result.status == BackupStatus.COMPLETED
        assert result.completed_at is not None
        assert result.size_bytes == 1024

    @pytest.mark.anyio
    async def test_update_to_failed(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="test-backup",
            status=BackupStatus.IN_PROGRESS,
            instance_id=instance_id,
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_status(
            backup_id=backup.id,
            status=BackupStatus.FAILED,
            uow=uow,
            error_message="Velero timeout",
        )

        assert result.status == BackupStatus.FAILED
        assert result.completed_at is not None
        assert result.error_message == "Velero timeout"

    @pytest.mark.anyio
    async def test_update_not_found(self) -> None:
        uow = make_uow()

        with pytest.raises(BackupNotFoundError):
            await update_backup_status(
                backup_id=uuid4(),
                status=BackupStatus.COMPLETED,
                uow=uow,
            )

    @pytest.mark.anyio
    async def test_update_component_statuses(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="test-backup",
            status=BackupStatus.IN_PROGRESS,
            instance_id=instance_id,
        )
        uow = make_uow(backups=[backup])

        component_statuses = {
            "web": {"status": "completed"},
            "db": {"status": "completed", "size_bytes": 512},
        }

        result = await update_backup_status(
            backup_id=backup.id,
            status=BackupStatus.COMPLETED,
            uow=uow,
            component_statuses=component_statuses,
        )

        assert result.component_statuses == component_statuses

    @pytest.mark.anyio
    async def test_metadata_updates_merge_and_preserve_existing_keys(self) -> None:
        """``metadata_updates`` merges — it must not overwrite the whole dict.

        ``create_backup`` stores the Velero poll ``timeout`` in ``metadata_``,
        and the backup workflow later writes the resolved retention through
        this parameter. A bare assignment (``backup.metadata_ =
        metadata_updates``) would drop ``timeout``, so the workflow's own
        ``metadata_.get("timeout", 3600)`` read would silently fall back to the
        default for every custom-timeout backup (016 / FR-006).
        """
        backup = Backup(
            name="test-backup",
            status=BackupStatus.PENDING,
            instance_id=uuid4(),
            metadata_={"timeout": 1800},
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_status(
            backup_id=backup.id,
            status=BackupStatus.IN_PROGRESS,
            uow=uow,
            metadata_updates={"ttl": "2160h", "ttl_source": "environment"},
        )

        assert result.metadata_ == {
            "timeout": 1800,
            "ttl": "2160h",
            "ttl_source": "environment",
        }

    @pytest.mark.anyio
    async def test_metadata_updates_reassign_the_attribute_not_mutate_it(
        self,
    ) -> None:
        """The merge must produce a NEW dict, not mutate the stored one.

        ``metadata`` is a plain JSON column with no ``MutableDict`` wrapper, so
        SQLAlchemy only marks it dirty on attribute *assignment*. An in-place
        ``backup.metadata_.update(...)`` would pass an equality assertion while
        never reaching the database — this asserts the object identity changed
        so that failure mode cannot hide (016 critique E4 / M2).
        """
        original: dict = {"timeout": 1800}
        backup = Backup(
            name="test-backup",
            status=BackupStatus.IN_PROGRESS,
            instance_id=uuid4(),
            metadata_=original,
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_status(
            backup_id=backup.id,
            status=BackupStatus.COMPLETED,
            uow=uow,
            metadata_updates={"expires_at": "2026-08-03T00:00:00+00:00"},
        )

        assert result.metadata_ is not original
        assert original == {"timeout": 1800}, (
            "the pre-existing metadata dict must not be mutated in place"
        )
        assert result.metadata_["expires_at"] == "2026-08-03T00:00:00+00:00"
        assert result.metadata_["timeout"] == 1800

    @pytest.mark.anyio
    async def test_metadata_updates_on_a_row_with_no_metadata(self) -> None:
        """``metadata_`` is None on pre-existing rows; the merge must cope."""
        backup = Backup(
            name="test-backup",
            status=BackupStatus.IN_PROGRESS,
            instance_id=uuid4(),
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_status(
            backup_id=backup.id,
            status=BackupStatus.COMPLETED,
            uow=uow,
            metadata_updates={"ttl": "720h", "ttl_source": "default"},
        )

        assert result.metadata_ == {"ttl": "720h", "ttl_source": "default"}


class TestCreateBackupTimeout:
    @pytest.mark.anyio
    async def test_default_timeout_stored_in_metadata(self) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        backup = await create_backup(
            instance_id=instance.id,
            uow=uow,
            name="test-backup",
        )

        assert backup.metadata_ is not None
        assert backup.metadata_["timeout"] == DEFAULT_BACKUP_TIMEOUT

    @pytest.mark.anyio
    async def test_custom_timeout_stored_in_metadata(self) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        backup = await create_backup(
            instance_id=instance.id,
            uow=uow,
            name="test-backup",
            timeout=1800,
        )

        assert backup.metadata_ is not None
        assert backup.metadata_["timeout"] == 1800


class TestUpdateBackupComponentStatus:
    @pytest.mark.anyio
    async def test_update_single_component(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="test-backup",
            status=BackupStatus.IN_PROGRESS,
            instance_id=instance_id,
            component_statuses={
                "web": {"status": "pending"},
                "db": {"status": "pending"},
            },
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_component_status(
            backup_id=backup.id,
            component_name="web",
            component_status="completed",
            uow=uow,
        )

        assert result.component_statuses["web"]["status"] == "completed"  # type: ignore[index]
        assert result.component_statuses["db"]["status"] == "pending"  # type: ignore[index]
        # Not all completed yet, should still be IN_PROGRESS
        assert result.status == BackupStatus.IN_PROGRESS

    @pytest.mark.anyio
    async def test_all_components_completed(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="test-backup",
            status=BackupStatus.IN_PROGRESS,
            instance_id=instance_id,
            component_statuses={
                "web": {"status": "completed"},
                "db": {"status": "pending"},
            },
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_component_status(
            backup_id=backup.id,
            component_name="db",
            component_status="completed",
            uow=uow,
        )

        assert result.status == BackupStatus.COMPLETED
        assert result.completed_at is not None

    @pytest.mark.anyio
    async def test_component_failure_marks_backup_failed(self) -> None:
        instance_id = uuid4()
        backup = Backup(
            name="test-backup",
            status=BackupStatus.IN_PROGRESS,
            instance_id=instance_id,
            component_statuses={
                "web": {"status": "completed"},
                "db": {"status": "pending"},
            },
        )
        uow = make_uow(backups=[backup])

        result = await update_backup_component_status(
            backup_id=backup.id,
            component_name="db",
            component_status="failed",
            uow=uow,
            error_message="Connection refused",
        )

        assert result.status == BackupStatus.FAILED
        assert result.completed_at is not None
        assert result.component_statuses["db"]["error"] == "Connection refused"  # type: ignore[index]
        assert result.error_message is not None
        assert "db" in result.error_message

    @pytest.mark.anyio
    async def test_component_status_not_found(self) -> None:
        uow = make_uow()

        with pytest.raises(BackupNotFoundError):
            await update_backup_component_status(
                backup_id=uuid4(),
                component_name="web",
                component_status="completed",
                uow=uow,
            )


def _unique_index_error() -> IntegrityError:
    return IntegrityError(
        "INSERT INTO backup ...",
        {},
        Exception("UNIQUE constraint failed: backup.deployment_id, backup.name"),
    )


class TestNameRace:
    """A write that loses a race on ``ix_backup_deployment_id_name`` gives ``ALREADY_EXISTS``."""

    @pytest.mark.anyio
    async def test_create_translates_lost_race(self) -> None:
        instance = _instance()
        rival = _backup_of(instance, name="nightly", status=BackupStatus.PENDING)
        uow = make_uow(instances=[instance])

        async def commit_after_rival_wrote() -> None:
            # The rival committed between the check and this write; the rollback drops ours.
            uow.backups.models[:] = [rival]
            raise _unique_index_error()

        uow.commit = commit_after_rival_wrote  # type: ignore[method-assign]

        with pytest.raises(BackupNameAlreadyExistsError) as exc_info:
            await create_backup(instance_id=instance.id, uow=uow, name="nightly")

        assert exc_info.value.error_metadata == {"existing_backup_id": str(rival.id)}
        assert str(exc_info.value) == (
            'A backup named "nightly" already exists for this deployment. '
            "Choose a different name."
        )

    @pytest.mark.anyio
    async def test_create_translates_lost_race_with_an_earlier_instance(
        self,
    ) -> None:
        earlier = _instance()
        current = _instance(deployment_id=earlier.deployment_id)
        rival = _backup_of(earlier, name="nightly", status=BackupStatus.PENDING)
        uow = make_uow(instances=[earlier, current])

        async def commit_after_rival_wrote() -> None:
            uow.backups.models[:] = [rival]
            raise _unique_index_error()

        uow.commit = commit_after_rival_wrote  # type: ignore[method-assign]

        with pytest.raises(BackupNameAlreadyExistsError) as exc_info:
            await create_backup(instance_id=current.id, uow=uow, name="nightly")

        assert exc_info.value.error_metadata == {"existing_backup_id": str(rival.id)}

    @pytest.mark.anyio
    async def test_update_translates_lost_race(self) -> None:
        earlier = _instance()
        current = _instance(deployment_id=earlier.deployment_id)
        backup = _backup_of(current, name="old")
        rival = _backup_of(earlier, name="nightly", status=BackupStatus.PENDING)
        uow = make_uow(backups=[backup])

        async def commit_after_rival_wrote() -> None:
            backup.name = "old"  # what the rollback restores
            uow.backups.models.append(rival)
            raise _unique_index_error()

        uow.commit = commit_after_rival_wrote  # type: ignore[method-assign]

        with pytest.raises(BackupNameAlreadyExistsError) as exc_info:
            await update_backup(backup.id, uow, name="nightly")

        assert exc_info.value.error_metadata == {"existing_backup_id": str(rival.id)}

    @pytest.mark.anyio
    async def test_other_integrity_error_is_not_masked(self) -> None:
        instance = _instance()
        uow = make_uow(instances=[instance])

        async def commit_fails() -> None:
            uow.backups.models.clear()
            raise _unique_index_error()

        uow.commit = commit_fails  # type: ignore[method-assign]

        with pytest.raises(IntegrityError):
            await create_backup(instance_id=instance.id, uow=uow, name="nightly")


class TestControlCharacters:
    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "name", ["two\nlines", "tab\there", "bell\x07", "del\x7f", "next\x85line"]
    )
    async def test_name_with_control_character_rejected(self, name: str) -> None:
        with pytest.raises(ValidationError, match="control characters"):
            await create_backup(instance_id=uuid4(), uow=make_uow(), name=name)

        backup = Backup(
            name="nightly", status=BackupStatus.COMPLETED, instance_id=uuid4()
        )
        with pytest.raises(ValidationError, match="control characters"):
            await update_backup(backup.id, make_uow(backups=[backup]), name=name)

    @pytest.mark.anyio
    async def test_description_keeps_line_breaks_and_tabs(self) -> None:
        instance = _instance()
        backup = await create_backup(
            instance_id=instance.id,
            uow=make_uow(instances=[instance]),
            description="line one\r\n\tline two",
        )
        assert backup.description == "line one\r\n\tline two"

    @pytest.mark.anyio
    @pytest.mark.parametrize("description", ["bell\x07", "null\x00", "esc\x1b[31m"])
    async def test_description_with_other_control_character_rejected(
        self, description: str
    ) -> None:
        with pytest.raises(ValidationError, match="control characters"):
            await create_backup(
                instance_id=uuid4(), uow=make_uow(), description=description
            )
