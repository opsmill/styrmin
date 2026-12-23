"""Round trip of the revision that lets backups be renamed and described (#39)."""

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from loguru import logger
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel

from styrmin_backend.cli.db import _get_alembic_config
from styrmin_backend.db import utils as db_utils
from styrmin_backend.db.models import Backup, BackupStatus
from styrmin_backend.services.backup.metadata import velero_backup_name
from tests.integration.db import migration_states

REVISION = "a2a102e37495"
PREVIOUS_REVISION = "859c9d31dc11"
INDEX = "ix_backup_deployment_id_name"
FOREIGN_KEY = "backup_deployment_id_fkey"

DEPLOYMENT = sa.table(
    "deployment",
    sa.column("id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("application_version", sa.String()),
    sa.column("internal", sa.Boolean()),
    sa.column("status", sa.String()),
    sa.column("application_driver_version_id", sa.Uuid()),
    sa.column("environment_id", sa.Uuid()),
    sa.column("created_by_user_id", sa.Uuid()),
)
INSTANCE = sa.table(
    "applicationinstance",
    sa.column("id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("application_version", sa.String()),
    sa.column("status", sa.String()),
    sa.column("deployment_id", sa.Uuid()),
    sa.column("application_driver_version_id", sa.Uuid()),
    sa.column("sequence", sa.Integer()),
)
BACKUP = sa.table(
    "backup",
    sa.column("id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("status", sa.String()),
    sa.column("instance_id", sa.Uuid()),
    sa.column("deployment_id", sa.Uuid()),
    sa.column("description", sa.Text()),
    sa.column("metadata", sa.JSON()),
)
METADATA = sa.select(BACKUP.c.id, BACKUP.c.metadata)

#: Deployment A has an instance from before an upgrade and one from after it.
DEPLOYMENT_A, DEPLOYMENT_B = uuid.uuid4(), uuid.uuid4()
INSTANCE_A, LATER_INSTANCE_A, INSTANCE_B = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
CUSTOM, DEFAULT = uuid.uuid4(), uuid.uuid4()


@pytest.fixture(params=["postgresql", "sqlite"])
def database_url(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> str:
    if request.param == "postgresql":
        url = request.getfixturevalue("postgres_url")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'backup_rename.db'}"
    # ``migrations/env.py`` resolves the URL through this function on each command.
    monkeypatch.setattr(db_utils, "get_database_url", lambda: url)
    return url


def _run(url: str, statements: list[sa.Executable]) -> list[list[sa.Row]]:
    # The deployments and instances reference rows this test does not create.
    if sa.make_url(url).get_backend_name() == "postgresql":
        statements = [sa.text("SET session_replication_role = replica"), *statements]

    async def run() -> list[list[sa.Row]]:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                results = []
                for statement in statements:
                    result = await connection.execute(statement)
                    results.append(list(result.all()) if result.returns_rows else [])
                return results
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _inspect(url: str) -> dict[str, Any]:
    def read(connection: sa.Connection) -> dict[str, Any]:
        inspector = sa.inspect(connection)
        return {
            "columns": {
                column["name"]: column["nullable"]
                for column in inspector.get_columns("backup")
            },
            "foreign_keys": {
                tuple(fk["constrained_columns"]): (
                    fk["name"],
                    fk["referred_table"],
                    fk["referred_columns"],
                )
                for fk in inspector.get_foreign_keys("backup")
            },
            "indexes": {
                str(index["name"]): (index["column_names"], bool(index["unique"]))
                for index in inspector.get_indexes("backup")
            },
        }

    async def run() -> dict[str, Any]:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(read)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _deployment(deployment_id: uuid.UUID) -> sa.Executable:
    return sa.insert(DEPLOYMENT).values(
        id=deployment_id,
        name=f"deployment-{deployment_id.hex[:8]}",
        application_version="1.0.0",
        internal=False,
        status=sa.literal_column("'RUNNING'"),
        application_driver_version_id=uuid.uuid4(),
        environment_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
    )


def _instance(
    instance_id: uuid.UUID, deployment_id: uuid.UUID, sequence: int
) -> sa.Executable:
    return sa.insert(INSTANCE).values(
        id=instance_id,
        name=f"instance-{instance_id.hex[:8]}",
        application_version="1.0.0",
        status=sa.literal_column("'RUNNING'"),
        deployment_id=deployment_id,
        application_driver_version_id=uuid.uuid4(),
        sequence=sequence,
    )


def _backup(
    backup_id: uuid.UUID,
    name: str,
    instance_id: uuid.UUID,
    metadata=None,
    deployment_id: uuid.UUID | None = None,
    description: str | None = None,
) -> sa.Executable:
    """Insert a backup; pass ``deployment_id`` and ``description`` once they exist.

    Without them, this is the insert of the previous release, which also runs
    on an upgraded database during a rolling update.
    """
    values = {
        "id": backup_id,
        "name": name,
        "status": sa.literal_column("'COMPLETED'"),
        "instance_id": instance_id,
        "metadata": metadata,
    }
    if deployment_id is not None:
        values["deployment_id"] = deployment_id
    if description is not None:
        values["description"] = description
    return sa.insert(BACKUP).values(**values)


PARENTS = [
    _deployment(DEPLOYMENT_A),
    _deployment(DEPLOYMENT_B),
    _instance(INSTANCE_A, DEPLOYMENT_A, 1),
    _instance(LATER_INSTANCE_A, DEPLOYMENT_A, 2),
    _instance(INSTANCE_B, DEPLOYMENT_B, 1),
]


def _metadata(url: str) -> dict[uuid.UUID, dict | None]:
    return dict(_run(url, [METADATA])[-1])


def _names(url: str) -> dict[uuid.UUID, str]:
    return dict(_run(url, [sa.select(BACKUP.c.id, BACKUP.c.name)])[-1])


def _sql_null_metadata(url: str) -> set[uuid.UUID]:
    """Ids of the rows whose metadata is SQL NULL, not the JSON value ``null``."""
    rows = _run(url, [sa.select(BACKUP.c.id).where(sa.text("metadata IS NULL"))])
    return {row.id for row in rows[-1]}


def _row(url: str, backup_id: uuid.UUID) -> sa.Row:
    """The columns of an upgraded row that the tests compare."""
    return _run(
        url,
        [
            sa.select(
                BACKUP.c.name,
                BACKUP.c.description,
                BACKUP.c.metadata,
                BACKUP.c.deployment_id,
            ).where(BACKUP.c.id == backup_id)
        ],
    )[-1][0]


def _velero_name(row: sa.Row, backup_id: uuid.UUID) -> str:
    """The Velero object name the backup and restore flows use for this row."""
    return velero_backup_name(
        Backup(
            id=backup_id,
            name=row.name,
            status=BackupStatus.COMPLETED,
            deployment_id=row.deployment_id,
            metadata_=row.metadata,
        )
    )


@pytest.fixture
def upgraded(database_url: str):
    alembic_config = _get_alembic_config()
    asyncio.run(migration_states.at_revision(database_url, PREVIOUS_REVISION))
    _run(
        database_url,
        [
            *PARENTS,
            _backup(CUSTOM, "before-upgrade", INSTANCE_A, {"velero_phase": "Done"}),
            _backup(DEFAULT, f"styrmin-{DEFAULT}", LATER_INSTANCE_A),
        ],
    )
    command.upgrade(alembic_config, REVISION)
    return database_url, alembic_config


def test_upgrade_stores_the_velero_name_only_for_custom_names(upgraded) -> None:
    url, _ = upgraded
    metadata = _metadata(url)
    assert metadata[CUSTOM] == {
        "velero_phase": "Done",
        "velero_backup_name": "before-upgrade",
    }
    assert metadata[DEFAULT] is None


def test_upgrade_copies_the_deployment_of_each_backup_instance(upgraded) -> None:
    url, _ = upgraded
    rows = _run(url, [sa.select(BACKUP.c.id, BACKUP.c.deployment_id)])[-1]
    assert dict(rows) == {CUSTOM: DEPLOYMENT_A, DEFAULT: DEPLOYMENT_A}


def test_upgrade_adds_an_optional_deployment_column_and_the_unique_index(
    upgraded,
) -> None:
    url, _ = upgraded
    schema = _inspect(url)

    assert schema["columns"]["deployment_id"] is True
    assert "description" in schema["columns"]
    assert schema["foreign_keys"][("deployment_id",)] == (
        FOREIGN_KEY,
        "deployment",
        ["id"],
    )
    assert schema["indexes"][INDEX] == (["deployment_id", "name"], True)
    # The new index no longer starts with ``instance_id``; the plain one stays.
    assert schema["indexes"]["ix_backup_instance_id"] == (["instance_id"], False)
    assert "ix_backup_instance_id_name" not in schema["indexes"]


def test_two_backups_of_one_deployment_cannot_share_a_name(upgraded) -> None:
    url, _ = upgraded
    with pytest.raises(IntegrityError):
        _run(
            url,
            [
                _backup(
                    uuid.uuid4(),
                    "before-upgrade",
                    LATER_INSTANCE_A,
                    deployment_id=DEPLOYMENT_A,
                )
            ],
        )


def test_two_backups_of_different_deployments_can_share_a_name(upgraded) -> None:
    url, _ = upgraded
    _run(
        url,
        [
            _backup(
                uuid.uuid4(), "before-upgrade", INSTANCE_B, deployment_id=DEPLOYMENT_B
            )
        ],
    )


def test_upgrade_refuses_a_backup_whose_instance_does_not_exist(
    database_url: str,
) -> None:
    alembic_config = _get_alembic_config()
    asyncio.run(migration_states.at_revision(database_url, PREVIOUS_REVISION))
    orphan = uuid.uuid4()
    _run(database_url, [*PARENTS, _backup(orphan, "orphan", uuid.uuid4())])

    with pytest.raises(RuntimeError, match=str(orphan)):
        command.upgrade(alembic_config, REVISION)


def test_downgrade_restores_global_uniqueness(upgraded) -> None:
    url, alembic_config = upgraded
    command.downgrade(alembic_config, PREVIOUS_REVISION)

    assert _metadata(url) == {CUSTOM: {"velero_phase": "Done"}, DEFAULT: None}
    with pytest.raises(IntegrityError):
        _run(url, [_backup(uuid.uuid4(), "before-upgrade", INSTANCE_B)])


def test_downgrade_removes_the_deployment_column_and_the_index(upgraded) -> None:
    url, alembic_config = upgraded
    command.downgrade(alembic_config, PREVIOUS_REVISION)

    schema = _inspect(url)
    assert "deployment_id" not in schema["columns"]
    assert "description" not in schema["columns"]
    assert ("deployment_id",) not in schema["foreign_keys"]
    assert INDEX not in schema["indexes"]
    assert schema["indexes"]["ix_backup_instance_id"] == (["instance_id"], False)


def test_downgrade_refuses_when_two_velero_object_names_are_the_same(
    database_url: str,
) -> None:
    """The older schema needs unique names; refuse before anything changes."""
    alembic_config = _get_alembic_config()
    asyncio.run(migration_states.at_revision(database_url, PREVIOUS_REVISION))
    # An older version created a backup whose custom name is the default name
    # of a backup created after the upgrade.
    later, legacy = uuid.uuid4(), uuid.uuid4()
    _run(database_url, [*PARENTS, _backup(legacy, f"styrmin-{later}", INSTANCE_A)])
    command.upgrade(alembic_config, REVISION)
    _run(
        database_url,
        [_backup(later, "nightly", INSTANCE_B, deployment_id=DEPLOYMENT_B)],
    )

    with pytest.raises(RuntimeError, match=f"styrmin-{later}"):
        command.downgrade(alembic_config, PREVIOUS_REVISION)
    assert _names(database_url)[later] == "nightly"
    assert _metadata(database_url)[later] is None


def test_downgrade_restores_the_velero_name_of_a_renamed_legacy_backup(
    upgraded,
) -> None:
    url, alembic_config = upgraded
    _run(url, [sa.update(BACKUP).where(BACKUP.c.id == CUSTOM).values(name="renamed")])

    command.downgrade(alembic_config, PREVIOUS_REVISION)

    assert _names(url)[CUSTOM] == "before-upgrade"
    assert _metadata(url)[CUSTOM] == {
        "velero_phase": "Done",
        "name_before_downgrade": "renamed",
    }


def test_a_name_of_a_legacy_backup_used_in_another_deployment_survives_the_cycle(
    upgraded,
) -> None:
    """The downgrade names the new backup ``styrmin-<id>``, so the names do not clash."""
    url, alembic_config = upgraded
    elsewhere = uuid.uuid4()
    _run(
        url,
        [
            sa.update(BACKUP).where(BACKUP.c.id == CUSTOM).values(name="renamed"),
            _backup(
                elsewhere, "before-upgrade", INSTANCE_B, deployment_id=DEPLOYMENT_B
            ),
        ],
    )

    command.downgrade(alembic_config, PREVIOUS_REVISION)
    names = _names(url)
    assert (names[CUSTOM], names[elsewhere]) == (
        "before-upgrade",
        f"styrmin-{elsewhere}",
    )

    command.upgrade(alembic_config, REVISION)
    names = _names(url)
    assert (names[CUSTOM], names[elsewhere]) == ("renamed", "before-upgrade")


NEW = uuid.uuid4()


def test_downgrade_names_a_new_custom_named_backup_after_its_velero_object(
    upgraded,
) -> None:
    url, alembic_config = upgraded
    _run(
        url,
        [
            _backup(
                NEW,
                "golden",
                LATER_INSTANCE_A,
                deployment_id=DEPLOYMENT_A,
                description="Taken before 2.0",
            )
        ],
    )

    command.downgrade(alembic_config, PREVIOUS_REVISION)

    # The older code uses the name as the Velero object name.
    assert _names(url)[NEW] == f"styrmin-{NEW}"
    assert _metadata(url)[NEW] == {
        "name_before_downgrade": "golden",
        "description_before_downgrade": "Taken before 2.0",
    }


def test_new_upgrade_gives_back_the_name_and_description_of_a_new_backup(
    upgraded,
) -> None:
    url, alembic_config = upgraded
    _run(
        url,
        [
            _backup(
                NEW,
                "golden",
                LATER_INSTANCE_A,
                deployment_id=DEPLOYMENT_A,
                description="Taken before 2.0",
            )
        ],
    )
    command.downgrade(alembic_config, PREVIOUS_REVISION)

    command.upgrade(alembic_config, REVISION)

    row = _row(url, NEW)
    assert (row.name, row.description, row.metadata) == (
        "golden",
        "Taken before 2.0",
        None,
    )
    assert NEW in _sql_null_metadata(url)
    assert _velero_name(row, NEW) == f"styrmin-{NEW}"


def test_metadata_left_empty_is_sql_null(database_url: str) -> None:
    alembic_config = _get_alembic_config()
    asyncio.run(migration_states.at_revision(database_url, PREVIOUS_REVISION))
    legacy = uuid.uuid4()
    _run(database_url, [*PARENTS, _backup(legacy, "legacy", INSTANCE_A)])
    command.upgrade(alembic_config, REVISION)
    assert _metadata(database_url)[legacy] == {"velero_backup_name": "legacy"}
    _run(
        database_url,
        [_backup(NEW, "golden", LATER_INSTANCE_A, deployment_id=DEPLOYMENT_A)],
    )

    # The downgrade removes the only key of the legacy backup.
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    assert legacy in _sql_null_metadata(database_url)
    assert _metadata(database_url)[NEW] == {"name_before_downgrade": "golden"}

    # The upgrade removes the only key of the new backup.
    command.upgrade(alembic_config, REVISION)
    assert NEW in _sql_null_metadata(database_url)


def test_new_upgrade_keeps_the_velero_name_of_a_legacy_backup(upgraded) -> None:
    url, alembic_config = upgraded
    _run(
        url,
        [
            sa.update(BACKUP)
            .where(BACKUP.c.id == CUSTOM)
            .values(description="From the first install")
        ],
    )
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    assert _names(url)[CUSTOM] == "before-upgrade"

    command.upgrade(alembic_config, REVISION)

    row = _row(url, CUSTOM)
    assert (row.name, row.description) == ("before-upgrade", "From the first install")
    assert row.metadata == {
        "velero_phase": "Done",
        "velero_backup_name": "before-upgrade",
    }
    assert _velero_name(row, CUSTOM) == "before-upgrade"


def test_new_upgrade_keeps_the_new_name_of_a_renamed_legacy_backup(upgraded) -> None:
    url, alembic_config = upgraded
    _run(url, [sa.update(BACKUP).where(BACKUP.c.id == CUSTOM).values(name="renamed")])
    command.downgrade(alembic_config, PREVIOUS_REVISION)

    command.upgrade(alembic_config, REVISION)

    row = _row(url, CUSTOM)
    assert row.name == "renamed"
    assert row.metadata == {
        "velero_phase": "Done",
        "velero_backup_name": "before-upgrade",
    }
    assert _velero_name(row, CUSTOM) == "before-upgrade"


def test_new_upgrade_keeps_the_id_name_when_the_kept_name_was_taken(
    upgraded,
) -> None:
    url, alembic_config = upgraded
    _run(
        url,
        [
            _backup(
                NEW,
                "golden",
                LATER_INSTANCE_A,
                deployment_id=DEPLOYMENT_A,
                description="Taken before 2.0",
            )
        ],
    )
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    # While downgraded, the older code creates another backup named "golden"
    # in the same deployment; it names its Velero object "golden".
    rival = uuid.uuid4()
    _run(url, [_backup(rival, "golden", LATER_INSTANCE_A)])

    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING", format="{message}")
    try:
        command.upgrade(alembic_config, REVISION)
    finally:
        logger.remove(sink)

    assert any(str(NEW) in warning and "golden" in warning for warning in warnings)
    row = _row(url, NEW)
    assert (row.name, row.description, row.metadata) == (
        f"styrmin-{NEW}",
        "Taken before 2.0",
        None,
    )
    assert _velero_name(row, NEW) == f"styrmin-{NEW}"
    rival_row = _row(url, rival)
    assert rival_row.name == "golden"
    assert _velero_name(rival_row, rival) == "golden"


def test_new_upgrade_gives_back_a_name_used_in_another_deployment(
    upgraded,
) -> None:
    url, alembic_config = upgraded
    _run(
        url,
        [_backup(NEW, "golden", LATER_INSTANCE_A, deployment_id=DEPLOYMENT_A)],
    )
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    other = uuid.uuid4()
    _run(url, [_backup(other, "golden", INSTANCE_B)])

    command.upgrade(alembic_config, REVISION)

    assert _names(url)[NEW] == "golden"
    assert _names(url)[other] == "golden"


def test_previous_release_can_create_a_backup_on_the_upgraded_database(
    upgraded,
) -> None:
    """Its pod keeps serving during a rolling update and sets no deployment."""
    url, _ = upgraded
    _run(url, [_backup(NEW, "golden", LATER_INSTANCE_A)])

    row = _row(url, NEW)
    assert row.deployment_id is None
    # That release names the Velero object after the backup's name.
    assert _velero_name(row, NEW) == "golden"


def test_backup_of_the_previous_release_keeps_its_velero_name_over_the_cycle(
    upgraded,
) -> None:
    url, alembic_config = upgraded
    _run(url, [_backup(NEW, "golden", LATER_INSTANCE_A)])

    command.downgrade(alembic_config, PREVIOUS_REVISION)
    assert _names(url)[NEW] == "golden"
    assert _metadata(url)[NEW] is None

    command.upgrade(alembic_config, REVISION)
    row = _row(url, NEW)
    assert (row.name, row.deployment_id) == ("golden", DEPLOYMENT_A)
    assert row.metadata == {"velero_backup_name": "golden"}
    assert _velero_name(row, NEW) == "golden"


def test_the_model_declares_what_the_revision_creates() -> None:
    table = SQLModel.metadata.tables["backup"]
    index = next(index for index in table.indexes if index.name == INDEX)
    assert index.unique
    assert [column.name for column in index.columns] == ["deployment_id", "name"]

    column = table.columns["deployment_id"]
    assert column.nullable is True
    assert [fk.target_fullname for fk in column.foreign_keys] == ["deployment.id"]
    assert table.columns["instance_id"].index is True
