"""Bring the database to the revision the code needs before the server serves requests (spec 034)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path
from typing import TYPE_CHECKING

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from loguru import logger
from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from styrmin_backend.db.models import SQLModel
from styrmin_backend.db.utils import get_database_url, wait_for_engine

if TYPE_CHECKING:
    from alembic.runtime.migration import MigrationInfo
    from sqlalchemy import Connection, Inspector
    from sqlalchemy.engine.interfaces import DBAPIConnection
    from sqlalchemy.pool import ConnectionPoolEntry

#: Latest revision of v0.1.50 to v0.2.6. A database without a recorded revision but with
#: the v0.1.48 index is taken as built by ``create_all`` at this revision.
V0_2_6_REVISION = "859c9d31dc11"

#: Alembic script directory shipped with the package.
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

UPGRADE_DOCS_URL = (
    "https://docs.styrmin.app/docs/installation/upgrade#database-created-before-v0148"
)

#: Key of the PostgreSQL advisory lock that identifies Styrmin's migration lock. Advisory
#: locks share one key space per database; this is the ASCII of "styr-mig".
MIGRATION_LOCK_KEY = 0x737479722D6D6967

#: ``lock_timeout`` set once the migration lock is held, so that a revision waiting for a
#: table lock fails instead of stalling the queries of the running server behind it.
MIGRATION_LOCK_TIMEOUT = "10s"


@dataclass(frozen=True)
class IndexDefinition:
    table: str
    name: str
    columns: tuple[str, ...]


#: Created by revision ``9548830f81cd`` (v0.1.48) and by ``create_all`` from ``Backup.instance_id``.
V0_1_48_INDEX = IndexDefinition(
    table="backup", name="ix_backup_instance_id", columns=("instance_id",)
)


class DatabaseState(StrEnum):
    """State of the database, read before any change."""

    EMPTY = auto()
    V0_2_6 = auto()
    BEFORE_V0_1_48 = auto()
    UP_TO_DATE = auto()
    BEHIND = auto()
    UNKNOWN_REVISION = auto()


@dataclass(frozen=True)
class MigrationResult:
    state: DatabaseState
    recorded_before: tuple[str, ...]
    #: The revisions applied, in order, not counting the stamp.
    applied: tuple[str, ...]
    #: ``V0_2_6_REVISION`` when the migration recorded it, else None.
    stamped: str | None
    recorded_after: tuple[str, ...]


class DatabaseMigrationError(Exception):
    """The database cannot be brought to the revision the code needs."""


class DatabaseTooOldError(DatabaseMigrationError):
    def __init__(self) -> None:
        super().__init__(
            "The database has no recorded revision and was created before Styrmin v0.1.48. "
            "Nothing was changed. Either reinstall Styrmin with an empty database, or bring "
            f"the schema to revision {V0_2_6_REVISION} by hand and run "
            f"`styrmin db stamp {V0_2_6_REVISION}`. See {UPGRADE_DOCS_URL}"
        )


class RevisionFailedError(DatabaseMigrationError):
    #: The start of the message.
    failed = "Revision {revision} failed"

    def __init__(
        self, revision: str, cause: BaseException, recorded_before: tuple[str, ...]
    ) -> None:
        self.revision = revision
        left = (
            f"at {', '.join(recorded_before)}"
            if recorded_before
            else "with no recorded revision"
        )
        super().__init__(
            f"{self.failed.format(revision=revision)}: {type(cause).__name__}: {cause}; "
            f"the database was left {left}. Fix the cause of the error, then restart the "
            "server or run `styrmin db migrate`, or go back to the previous release with "
            "`helm rollback`. During a `helm upgrade`, the pod of the previous release keeps "
            "serving requests."
        )


class StampFailedError(RevisionFailedError):
    """Recording ``V0_2_6_REVISION`` failed, for example for a user that cannot create a table."""

    failed = "Recording revision {revision} (v0.2.6) failed"


class DatabaseBehindError(DatabaseMigrationError):
    def __init__(self, recorded: str | None, head: str) -> None:
        self.recorded = recorded
        self.head = head
        where = (
            "has no recorded revision"
            if recorded is None
            else f"is at revision {recorded}"
        )
        super().__init__(
            f"The database {where}, and this version of Styrmin needs revision {head}. "
            "Automatic migration is off (STYRMIN_DB_MIGRATE_ON_START=false): "
            "run `styrmin db migrate`, then start the server again."
        )


async def migrate_database(
    *, apply: bool, script_location: Path | None = None
) -> MigrationResult:
    """Bring the database to the heads of the script directory, in one transaction.

    ``apply=False`` is the server start with ``STYRMIN_DB_MIGRATE_ON_START=false``. The function
    uses its own engine, never the application's cached one, so ``styrmin server start`` can
    run it in ``asyncio.run()`` before uvicorn starts its own event loop in the same process.
    """
    # Without hide_parameters, the message of a failed statement lists its parameters, which a
    # data revision can take from a secret column.
    engine = create_async_engine(
        get_database_url(), poolclass=NullPool, hide_parameters=True
    )
    if engine.dialect.name == "sqlite":
        _use_transactional_ddl(engine)
    try:
        await wait_for_engine(engine)
        async with engine.connect() as connection, connection.begin():
            result = await connection.run_sync(
                _migrate, script_location or MIGRATIONS_DIR, apply=apply
            )
    finally:
        await engine.dispose()
    if result.stamped or result.applied:
        logger.info("The database is at revision {}", ", ".join(result.recorded_after))
    return result


def _use_transactional_ddl(engine: AsyncEngine) -> None:
    """Make a failed upgrade on SQLite roll back its DDL statements too (research R3).

    SQLAlchemy's recipe for aiosqlite: without it, the driver opens no transaction before a
    DDL statement, so the tables that a failed upgrade created would stay.
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _connect(
        dbapi_connection: DBAPIConnection, _record: ConnectionPoolEntry
    ) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(engine.sync_engine, "begin")
    def _begin(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN")


def _migrate(
    connection: Connection, script_location: Path, *, apply: bool
) -> MigrationResult:
    """Read the state of the database, then act on it, in the caller's transaction."""
    if connection.dialect.name == "postgresql":
        _take_migration_lock(connection)
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(script_location))
    alembic_config.attributes["connection"] = connection
    script = ScriptDirectory.from_config(alembic_config)
    recorded_before = _recorded(connection)
    state = _read_state(connection, script, recorded_before)
    if state == DatabaseState.BEFORE_V0_1_48:
        raise DatabaseTooOldError
    stamped: str | None = None
    applied: tuple[str, ...] = ()
    if state in {DatabaseState.EMPTY, DatabaseState.V0_2_6, DatabaseState.BEHIND}:
        if not apply:
            raise DatabaseBehindError(
                ", ".join(recorded_before) or None,
                ", ".join(sorted(script.get_heads())),
            )
        if state == DatabaseState.V0_2_6:
            _record_v0_2_6(alembic_config)
            stamped = V0_2_6_REVISION
        path = _upgrade_path(script, _recorded(connection))
        applied = _upgrade(alembic_config, path, recorded_before)
    return MigrationResult(
        state=state,
        recorded_before=recorded_before,
        applied=applied,
        stamped=stamped,
        recorded_after=_recorded(connection),
    )


def _record_v0_2_6(alembic_config: Config) -> None:
    """Record ``V0_2_6_REVISION`` on a database that ``create_all`` built, which has no recorded revision."""
    logger.info(
        "The database has no recorded revision and has the index {} of v0.1.48: "
        "recording revision {} (v0.2.6)",
        V0_1_48_INDEX.name,
        V0_2_6_REVISION,
    )
    try:
        command.stamp(alembic_config, V0_2_6_REVISION)
    except Exception as error:
        raise StampFailedError(V0_2_6_REVISION, error, ()) from error


def _take_migration_lock(connection: Connection) -> None:
    """Make the server processes that start together migrate one after the other (research R4).

    PostgreSQL releases the lock when the transaction ends. A process that waited reads the
    state after the first one committed, so it finds nothing to apply. The lock timeout is set
    only once the lock is held, so that it does not limit the wait for the other process.
    """
    key = {"key": MIGRATION_LOCK_KEY}
    if not connection.execute(
        text("SELECT pg_try_advisory_xact_lock(:key)"), key
    ).scalar_one():
        logger.info("another server process is applying database revisions; waiting")
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), key)
    connection.execute(text(f"SET LOCAL lock_timeout = '{MIGRATION_LOCK_TIMEOUT}'"))


def _recorded(connection: Connection) -> tuple[str, ...]:
    return tuple(sorted(MigrationContext.configure(connection).get_current_heads()))


def _read_state(
    connection: Connection, script: ScriptDirectory, recorded: tuple[str, ...]
) -> DatabaseState:
    if not recorded:
        return _read_state_without_recorded_revision(inspect(connection))
    # After a rollback to an older Styrmin, the database is at a revision this code lacks (FR-008).
    known = {revision.revision for revision in script.walk_revisions()}
    if unknown := [revision for revision in recorded if revision not in known]:
        logger.warning(
            "The database is at revision {}, unknown to this version of Styrmin; "
            "a rollback of one release is supported; nothing applied. To bring the schema "
            "back to this version, run `styrmin db downgrade {}` with the image of the "
            "newer release",
            ", ".join(unknown),
            ", ".join(sorted(script.get_heads())),
        )
        return DatabaseState.UNKNOWN_REVISION
    if set(recorded) == set(script.get_heads()):
        logger.info(
            "The database is at revision {}, the latest: nothing to apply",
            ", ".join(recorded),
        )
        return DatabaseState.UP_TO_DATE
    logger.info("The database is at revision {}", ", ".join(recorded))
    return DatabaseState.BEHIND


def _read_state_without_recorded_revision(inspector: Inspector) -> DatabaseState:
    """Tell an empty database from one that ``create_all`` built (research R5).

    Tables of other applications in the same database do not count.
    """
    tables = set(inspector.get_table_names())
    if SQLModel.metadata.tables.keys().isdisjoint(tables):
        logger.info("The database has no recorded revision and no Styrmin table")
        return DatabaseState.EMPTY
    if V0_1_48_INDEX.table in tables and any(
        index["name"] == V0_1_48_INDEX.name
        and tuple(index["column_names"]) == V0_1_48_INDEX.columns
        for index in inspector.get_indexes(V0_1_48_INDEX.table)
    ):
        return DatabaseState.V0_2_6
    return DatabaseState.BEFORE_V0_1_48


def _upgrade(
    alembic_config: Config, path: list[str], recorded_before: tuple[str, ...]
) -> tuple[str, ...]:
    """Apply every pending revision; return the applied revisions in order.

    ``path`` lists the pending revisions in the order they apply. Raises
    ``RevisionFailedError`` for the first revision of ``path`` that did not apply. The
    caller's transaction then rolls back the revisions applied before it, and the stamp.
    """
    applied: list[str] = []

    def record(*, step: MigrationInfo, **_: object) -> None:
        applied.extend(step.up_revision_ids)
        logger.info("Applied database revision {}", ", ".join(step.up_revision_ids))

    alembic_config.attributes["on_version_apply"] = record
    try:
        command.upgrade(alembic_config, "heads")
    except Exception as error:
        failed = next((revision for revision in path if revision not in applied), None)
        if failed is None:
            # Not raised by a revision: nothing to name.
            raise
        raise RevisionFailedError(failed, error, recorded_before) from error
    return tuple(applied)


def _upgrade_path(script: ScriptDirectory, recorded: tuple[str, ...]) -> list[str]:
    """The revisions that ``upgrade heads`` applies after ``recorded``, in the order it applies them.

    The same call to ``iterate_revisions()`` as in Alembic's private ``_upgrade_revs()``, which
    ``command.upgrade()`` uses.
    """
    revisions = script.iterate_revisions("heads", recorded, implicit_base=True)
    return [revision.revision for revision in reversed(list(revisions))]
