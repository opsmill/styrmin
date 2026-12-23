"""Build each database state that ``migrate_database()`` reads (spec 034, research R11).

Every builder takes the URL of a new, empty database and builds the state with the real
revisions, not with ``create_all``, so a state keeps its meaning when later revisions change
the models. The revisions run once per state and database server; later calls copy the result. Only ``V0_2_6_REVISION`` is fixed; the head and its parent are read from the
script directory at run time.
"""

from __future__ import annotations

import shutil
import textwrap
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import to_tuple
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from styrmin_backend.db.migrate import MIGRATIONS_DIR, V0_1_48_INDEX, V0_2_6_REVISION
from styrmin_backend.db.models import SQLModel
from tests.helpers.databases import prepare

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

#: Written into ``alembic_version`` by ``unknown_revision()``; no script has it.
UNKNOWN_REVISION = "ffffffffffff"
#: The revision that ``script_copy()`` adds after the head.
EXTRA_REVISION = "eeeeeeeeeeee"
#: Created by ``other_application_only()``; not a table of Styrmin's models.
OTHER_APPLICATION_TABLE = "other_application"
#: The foreign key from ``deployment`` to ``applicationinstance``, named by revision ``4586e6747b1d``.
ACTIVE_INSTANCE_FOREIGN_KEY = "deployment_active_application_instance_id_fkey"
#: For ``script_copy()``: a revision that adds the column ``probe`` to ``backup``.
ADD_PROBE_COLUMN_SOURCE = """
def upgrade() -> None:
    op.add_column("backup", sa.Column("probe", sa.Integer(), nullable=True))
"""
#: Text of the exception that ``FAILING_REVISION_SOURCE`` raises.
FAILURE_TEXT = "the revision stops on purpose"
#: For ``script_copy()``: a revision that changes ``backup``, then raises.
FAILING_REVISION_SOURCE = (
    f'{ADD_PROBE_COLUMN_SOURCE}    raise RuntimeError("{FAILURE_TEXT}")\n'
)


@dataclass(frozen=True)
class SchemaSnapshot:
    #: Table name → its ``columns``, ``indexes`` and ``unique_constraints``, as reflected.
    tables: dict[str, dict[str, Any]]
    #: The rows of ``alembic_version``, sorted; None when the table does not exist.
    recorded: tuple[str, ...] | None


def script_directory(script_location: Path = MIGRATIONS_DIR) -> ScriptDirectory:
    return ScriptDirectory(str(script_location))


def head(script_location: Path = MIGRATIONS_DIR) -> str:
    head_revision = script_directory(script_location).get_current_head()
    assert head_revision is not None
    return head_revision


def head_parents(script_location: Path = MIGRATIONS_DIR) -> tuple[str, ...]:
    revision = script_directory(script_location).get_revision(head(script_location))
    assert revision is not None
    return to_tuple(revision.down_revision, default=())


async def _run[T](url: str, work: Callable[[sa.Connection], T]) -> T:
    """Run ``work`` on a connection to ``url``, in one transaction."""
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            return await connection.run_sync(work)
    finally:
        await engine.dispose()


def _alembic_config(connection: sa.Connection, script_location: Path) -> Config:
    config = Config()
    config.set_main_option("script_location", str(script_location))
    config.attributes["connection"] = connection
    return config


def _upgrade(
    connection: sa.Connection, target: str, script_location: Path = MIGRATIONS_DIR
) -> None:
    command.upgrade(_alembic_config(connection, script_location), target)


async def upgrade(
    url: str, target: str, script_location: Path = MIGRATIONS_DIR
) -> None:
    """Upgrade the database at ``url``, whatever its state."""
    await _run(url, lambda connection: _upgrade(connection, target, script_location))


async def empty(url: str) -> None:
    """Connect once: this creates the SQLite file. A new PostgreSQL database is already empty."""
    await _run(url, lambda _connection: None)


async def at_revision(url: str, revision: str) -> None:
    """Apply the revisions up to ``revision``."""
    await prepare(url, f"at_{revision}", lambda template: upgrade(template, revision))


async def up_to_date(url: str) -> None:
    await at_revision(url, "heads")


async def behind(url: str) -> None:
    """Apply the revisions up to the head's parent (each parent when the head is a merge)."""

    def build(connection: sa.Connection) -> None:
        for parent in head_parents():
            _upgrade(connection, parent)

    await prepare(url, "behind", lambda template: _run(template, build))


async def v0_2_6(url: str) -> None:
    """The schema of v0.2.6 as ``create_all`` built it: no recorded revision."""

    await at_revision(url, V0_2_6_REVISION)
    await _run(
        url,
        lambda connection: Operations(
            MigrationContext.configure(connection)
        ).drop_table("alembic_version"),
    )


async def before_v0_1_48(url: str) -> None:
    """``v0_2_6()`` without the index that revision ``9548830f81cd`` (v0.1.48) creates."""
    await v0_2_6(url)
    await _run(
        url,
        lambda connection: Operations(
            MigrationContext.configure(connection)
        ).drop_index(V0_1_48_INDEX.name, table_name=V0_1_48_INDEX.table),
    )


async def up_to_date_without_active_instance_foreign_key(url: str) -> None:
    """The head without ``ACTIVE_INSTANCE_FOREIGN_KEY``, as if a revision had left it out."""

    def drop_foreign_key(connection: sa.Connection) -> None:
        operations = Operations(MigrationContext.configure(connection))
        # SQLite cannot drop a constraint in place: batch mode rebuilds the table there.
        with operations.batch_alter_table("deployment") as batch:
            batch.drop_constraint(ACTIVE_INSTANCE_FOREIGN_KEY, type_="foreignkey")

    await up_to_date(url)
    await _run(url, drop_foreign_key)


async def without_backup_table(url: str) -> None:
    """Some Styrmin tables but no ``backup`` table, as in an install older than backups.

    No revision builds this state, because the first one already creates ``backup``: the one
    table comes from the models.
    """
    await _run(url, SQLModel.metadata.tables["cluster"].create)


async def other_application_only(url: str) -> None:
    """Only a table of another application that shares the database."""
    table = sa.Table(
        OTHER_APPLICATION_TABLE,
        sa.MetaData(),
        sa.Column("id", sa.Integer, primary_key=True),
    )
    await _run(url, table.create)


async def add_empty_version_table(url: str) -> None:
    """Add an ``alembic_version`` table without a row to a database that has none."""
    table = sa.Table(
        "alembic_version",
        sa.MetaData(),
        sa.Column("version_num", sa.String(32), primary_key=True),
    )
    await _run(url, table.create)


async def unknown_revision(url: str) -> None:
    """The head, recorded as a revision that no script has, as after a rollback to an older Styrmin."""

    await up_to_date(url)
    await _run(
        url,
        lambda connection: connection.execute(
            sa.text("UPDATE alembic_version SET version_num = :revision"),
            {"revision": UNKNOWN_REVISION},
        ),
    )


async def unknown_revision_beside_the_head(url: str) -> None:
    """Two recorded revisions: the head, and one that no script has."""

    await up_to_date(url)
    await _run(
        url,
        lambda connection: connection.execute(
            sa.text("INSERT INTO alembic_version (version_num) VALUES (:revision)"),
            {"revision": UNKNOWN_REVISION},
        ),
    )


def script_copy(tmp_path: Path, extra_revision_source: str) -> Path:
    """Copy the real script directory into ``tmp_path`` and add ``EXTRA_REVISION`` after its head.

    ``extra_revision_source`` defines ``upgrade()``; ``op`` and ``sa`` are already imported.
    """
    copy = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, copy, ignore=shutil.ignore_patterns("__pycache__"))
    header = f'''"""Revision added by a test after the head."""

import sqlalchemy as sa
from alembic import op

revision = "{EXTRA_REVISION}"
down_revision = "{head()}"
branch_labels = None
depends_on = None

'''
    revision_file = copy / "versions" / f"{EXTRA_REVISION}_test_extra_revision.py"
    revision_file.write_text(header + textwrap.dedent(extra_revision_source))
    return copy


def _snapshot(connection: sa.Connection) -> SchemaSnapshot:
    inspector = sa.inspect(connection)
    tables = {
        table: {
            "columns": {
                column["name"]: (str(column["type"]), column["nullable"])
                for column in inspector.get_columns(table)
            },
            "indexes": {
                index["name"]: (tuple(index["column_names"]), bool(index["unique"]))
                for index in inspector.get_indexes(table)
            },
            "unique_constraints": sorted(
                (constraint["name"] or "", tuple(constraint["column_names"]))
                for constraint in inspector.get_unique_constraints(table)
            ),
        }
        for table in inspector.get_table_names()
    }
    recorded = None
    if "alembic_version" in tables:
        rows = connection.execute(sa.text("SELECT version_num FROM alembic_version"))
        recorded = tuple(sorted(rows.scalars()))
    return SchemaSnapshot(tables=tables, recorded=recorded)


async def schema_snapshot(url: str) -> SchemaSnapshot:
    """Tables, columns, indexes, unique constraints and recorded revisions, to compare."""
    return await _run(url, _snapshot)
