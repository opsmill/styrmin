from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from styrmin_backend.db.models import BackupStorageLocation, Cluster, Environment
from styrmin_backend.domain.agent_operations import AgentOperationKind, SyncBslArguments
from styrmin_backend.services.backup_storage_locations import (
    assign_backup_storage_location,
    create_backup_storage_location,
    delete_backup_storage_location,
    get_backup_storage_location,
    get_backup_storage_locations,
    get_bsl_assignment,
    request_bsl_cluster_cleanup_if_unused,
    unassign_backup_storage_location,
    update_backup_storage_location,
)
from styrmin_backend.services.exceptions import (
    BackupStorageLocationAlreadyExistsError,
    BackupStorageLocationCleanupError,
    BackupStorageLocationInUseError,
    BackupStorageLocationNotFoundError,
    EnvironmentNotFoundError,
)
from tests.unit.services.fakes import (
    FakeBackupStorageLocationRepository,
    FakeUnitOfWork,
)


@pytest.fixture
def start_operation(mocker) -> AsyncMock:
    """Replaces the start of the agent operation that changes the cluster."""
    return mocker.patch(
        "styrmin_backend.services.backup_storage_locations.start_agent_operation",
        new_callable=AsyncMock,
    )


# --- US1: Create ---


async def test_create_backup_storage_location(
    uow: FakeUnitOfWork,
    fake_backup_storage_location_repository: FakeBackupStorageLocationRepository,
):
    bsl = await create_backup_storage_location(
        name="my-bsl",
        endpoint="https://s3.example.com",
        bucket="my-bucket",
        region="us-east-1",
        access_key_id="AKID",
        secret_access_key="SECRET",
        uow=uow,
    )

    assert len(fake_backup_storage_location_repository.models) == 1
    assert fake_backup_storage_location_repository.models[0] == bsl
    assert bsl.name == "my-bsl"
    assert bsl.endpoint == "https://s3.example.com"
    assert bsl.bucket == "my-bucket"
    assert bsl.region == "us-east-1"
    assert uow.committed


async def test_create_backup_storage_location_renamed_after_commit(
    uow: FakeUnitOfWork,
    fake_backup_storage_location_repository: FakeBackupStorageLocationRepository,
    monkeypatch: pytest.MonkeyPatch,
):
    """#510: a rename right after the commit does not lose the new location."""
    commit = uow.commit

    async def _commit_then_rename() -> None:
        await commit()
        for bsl in fake_backup_storage_location_repository.models:
            if bsl.name == "a":
                bsl.name = "b"
        fake_backup_storage_location_repository.models.append(
            BackupStorageLocation(
                name="a",
                endpoint="https://other.example.com",
                bucket="other",
                region="us-east-1",
                access_key_id="AKID",
                secret_access_key="SECRET",
            )
        )

    monkeypatch.setattr(uow, "commit", _commit_then_rename)

    bsl = await create_backup_storage_location(
        name="a",
        endpoint="https://s3.example.com",
        bucket="my-bucket",
        region="us-east-1",
        access_key_id="AKID",
        secret_access_key="SECRET",
        uow=uow,
    )

    assert bsl is fake_backup_storage_location_repository.models[0]
    assert bsl.name == "b"
    assert bsl.endpoint == "https://s3.example.com"


async def test_create_backup_storage_location_duplicate_name(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
):
    with pytest.raises(BackupStorageLocationAlreadyExistsError):
        await create_backup_storage_location(
            name=fake_backup_storage_location.name,
            endpoint="https://s3.example.com",
            bucket="bucket",
            region="us-east-1",
            access_key_id="AKID",
            secret_access_key="SECRET",
            uow=uow,
        )
    assert not uow.committed


# --- US1: List ---


async def test_get_backup_storage_locations(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
):
    bsls = await get_backup_storage_locations(uow=uow)

    assert len(bsls) == 1
    assert bsls[0].id == fake_backup_storage_location.id
    assert bsls[0].name == fake_backup_storage_location.name


async def test_get_backup_storage_locations_empty(uow: FakeUnitOfWork):
    bsls = await get_backup_storage_locations(uow=uow)
    assert len(bsls) == 0


# --- US3: Get single ---


async def test_get_backup_storage_location(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
):
    bsl = await get_backup_storage_location(
        backup_storage_location_id=fake_backup_storage_location.id, uow=uow
    )
    assert bsl.id == fake_backup_storage_location.id
    assert bsl.name == fake_backup_storage_location.name


async def test_get_backup_storage_location_not_found(uow: FakeUnitOfWork):
    with pytest.raises(BackupStorageLocationNotFoundError):
        await get_backup_storage_location(backup_storage_location_id=uuid4(), uow=uow)


# --- US3: Update ---


async def test_update_backup_storage_location(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
):
    updated = await update_backup_storage_location(
        backup_storage_location_id=fake_backup_storage_location.id,
        uow=uow,
        endpoint="https://new-s3.example.com",
        bucket="new-bucket",
    )

    assert updated.endpoint == "https://new-s3.example.com"
    assert updated.bucket == "new-bucket"
    # Unchanged fields remain the same
    assert updated.name == fake_backup_storage_location.name
    assert updated.region == fake_backup_storage_location.region
    assert uow.committed


async def test_update_backup_storage_location_not_found(uow: FakeUnitOfWork):
    with pytest.raises(BackupStorageLocationNotFoundError):
        await update_backup_storage_location(
            backup_storage_location_id=uuid4(),
            uow=uow,
            name="new-name",
        )


# --- US3: Delete ---


async def test_delete_backup_storage_location(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    fake_backup_storage_location_repository: FakeBackupStorageLocationRepository,
    start_operation,
):
    bsl_id = fake_backup_storage_location.id

    await delete_backup_storage_location(
        backup_storage_location_id=fake_backup_storage_location.id, uow=uow
    )

    assert uow.committed
    assert len(fake_backup_storage_location_repository.models) == 0
    # Issue #475: the location is also removed from the cluster.
    start_operation.assert_awaited_once_with(
        AgentOperationKind.SYNC_BSL,
        SyncBslArguments(action="delete", bsl_id=bsl_id, namespace="styrmin"),
        uow=uow,
    )


async def test_delete_backup_storage_location_deletes_the_row_before_submitting(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    fake_backup_storage_location_repository: FakeBackupStorageLocationRepository,
    start_operation,
):
    """A refusal from the database shows before anything is submitted."""
    rows_at_submission: list[int] = []

    async def _start(*_args, **_kwargs):
        rows_at_submission.append(len(fake_backup_storage_location_repository.models))

    start_operation.side_effect = _start

    await delete_backup_storage_location(
        backup_storage_location_id=fake_backup_storage_location.id, uow=uow
    )

    assert rows_at_submission == [0]


async def test_delete_backup_storage_location_is_refused_when_cleanup_fails(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    start_operation,
):
    """Issue #475: a cleanup that cannot be submitted keeps the location.

    Once the row is gone nothing records that the Velero object and credentials
    Secret exist, so the delete is refused and can be retried. The fake unit of
    work does not roll back, so that the row stays is asserted on a real
    database in ``test_delete_bsl_is_refused_when_cleanup_cannot_be_submitted``.
    """
    start_operation.side_effect = RuntimeError("down")

    with pytest.raises(BackupStorageLocationCleanupError) as exc_info:
        await delete_backup_storage_location(
            backup_storage_location_id=fake_backup_storage_location.id, uow=uow
        )

    assert exc_info.value.error_metadata == {"backup_storage_location_name": "test-bsl"}
    assert isinstance(exc_info.value.__cause__, RuntimeError)
    assert "from the cluster" in str(exc_info.value)
    assert not uow.committed


async def test_delete_backup_storage_location_not_found(uow: FakeUnitOfWork):
    with pytest.raises(BackupStorageLocationNotFoundError):
        await delete_backup_storage_location(
            backup_storage_location_id=uuid4(), uow=uow
        )
    assert not uow.committed


async def test_delete_backup_storage_location_in_use(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    fake_backup_storage_location_repository: FakeBackupStorageLocationRepository,
):
    # Simulate an environment using this BSL
    env = Environment(
        name="env-using-bsl",
        cluster_id=uuid4(),
        backup_storage_location_id=fake_backup_storage_location.id,
    )
    fake_backup_storage_location.environments = [env]

    with pytest.raises(BackupStorageLocationInUseError):
        await delete_backup_storage_location(
            backup_storage_location_id=fake_backup_storage_location.id, uow=uow
        )
    assert not uow.committed
    # BSL should still exist
    assert len(fake_backup_storage_location_repository.models) == 1


# --- Cluster cleanup after an environment stops using a location (#475) ---


async def _environment_using(
    uow: FakeUnitOfWork, bsl: BackupStorageLocation, cluster_id
) -> Environment:
    return await uow.environments.create(
        Environment(
            name=f"env-{uuid4().hex[:8]}",
            cluster_id=cluster_id,
            backup_storage_location_id=bsl.id,
        )
    )


async def test_get_bsl_assignment_returns_location_and_cluster(
    uow: FakeUnitOfWork, fake_backup_storage_location: BackupStorageLocation
):
    environment = await _environment_using(uow, fake_backup_storage_location, uuid4())

    assert await get_bsl_assignment(environment.id, uow) == (
        fake_backup_storage_location.id,
        environment.cluster_id,
    )


async def test_get_bsl_assignment_is_none_without_a_location(uow: FakeUnitOfWork):
    environment = await uow.environments.create(
        Environment(name="no-bsl", cluster_id=uuid4())
    )

    assert await get_bsl_assignment(environment.id, uow) is None
    assert await get_bsl_assignment(uuid4(), uow) is None


async def test_cleanup_if_unused_submits_when_no_environment_uses_the_location(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    start_operation,
):

    submitted = await request_bsl_cluster_cleanup_if_unused(
        fake_backup_storage_location.id, uuid4(), uow
    )

    assert submitted is True
    start_operation.assert_awaited_once_with(
        AgentOperationKind.SYNC_BSL,
        SyncBslArguments(
            action="delete", bsl_id=fake_backup_storage_location.id, namespace="styrmin"
        ),
        uow=uow,
    )


async def test_cleanup_if_unused_counts_the_database_not_the_location_list(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    start_operation,
):
    """The location's ``environments`` list outlives a delete in the same session."""
    cluster_id = uuid4()
    deleted = await _environment_using(uow, fake_backup_storage_location, cluster_id)
    fake_backup_storage_location.environments = [deleted]
    await uow.environments.delete(deleted)

    submitted = await request_bsl_cluster_cleanup_if_unused(
        fake_backup_storage_location.id, cluster_id, uow
    )

    assert submitted is True
    start_operation.assert_awaited_once()


async def test_cleanup_if_unused_keeps_a_location_another_environment_uses(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    start_operation,
):
    cluster_id = uuid4()
    await _environment_using(uow, fake_backup_storage_location, cluster_id)

    submitted = await request_bsl_cluster_cleanup_if_unused(
        fake_backup_storage_location.id, cluster_id, uow
    )

    assert submitted is False
    start_operation.assert_not_awaited()


async def test_cleanup_if_unused_ignores_environments_of_other_clusters(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    start_operation,
):
    await _environment_using(uow, fake_backup_storage_location, uuid4())

    submitted = await request_bsl_cluster_cleanup_if_unused(
        fake_backup_storage_location.id, uuid4(), uow
    )

    assert submitted is True


async def test_cleanup_if_unused_raises_when_the_submission_fails(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    start_operation,
):
    start_operation.side_effect = RuntimeError("down")

    with pytest.raises(RuntimeError, match="down"):
        await request_bsl_cluster_cleanup_if_unused(
            fake_backup_storage_location.id, uuid4(), uow
        )


# --- US2: Assign/Unassign ---


async def test_assign_backup_storage_location(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    fake_cluster: Cluster,
    fake_environment: Environment,
):
    await assign_backup_storage_location(
        environment_id=fake_environment.id,
        backup_storage_location_id=fake_backup_storage_location.id,
        uow=uow,
    )
    assert (
        fake_environment.backup_storage_location_id == fake_backup_storage_location.id
    )
    assert uow.committed


async def test_assign_backup_storage_location_bsl_not_found(
    uow: FakeUnitOfWork,
    fake_environment: Environment,
    fake_cluster: Cluster,
):
    with pytest.raises(BackupStorageLocationNotFoundError):
        await assign_backup_storage_location(
            environment_id=fake_environment.id,
            backup_storage_location_id=uuid4(),
            uow=uow,
        )


async def test_assign_backup_storage_location_env_not_found(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
):
    with pytest.raises(EnvironmentNotFoundError):
        await assign_backup_storage_location(
            environment_id=uuid4(),
            backup_storage_location_id=fake_backup_storage_location.id,
            uow=uow,
        )


async def test_unassign_backup_storage_location(
    uow: FakeUnitOfWork,
    fake_backup_storage_location: BackupStorageLocation,
    fake_cluster: Cluster,
    fake_environment: Environment,
):
    # First assign
    fake_environment.backup_storage_location_id = fake_backup_storage_location.id

    await unassign_backup_storage_location(environment_id=fake_environment.id, uow=uow)
    assert fake_environment.backup_storage_location_id is None
    assert uow.committed


async def test_unassign_backup_storage_location_env_not_found(uow: FakeUnitOfWork):
    with pytest.raises(EnvironmentNotFoundError):
        await unassign_backup_storage_location(environment_id=uuid4(), uow=uow)
