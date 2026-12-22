"""Round trip of the agent-operations revision (agent without Prefect) on PostgreSQL and SQLite.

A database at the previous head is migrated, downgraded and migrated again. On
PostgreSQL the migrated tables must also match the models, so a fresh
``create_all()`` database and a migrated one agree.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel

from styrmin_backend.cli.db import _get_alembic_config
from styrmin_backend.db import utils as db_utils

REVISION = "0bb36c1b33f2"
PREVIOUS_REVISION = "859c9d31dc11"
NEW_TABLES = {"agentoperation", "deploymentreservation"}
ENUM_TYPES = {
    "agentoperationkind",
    "agentoperationstatus",
    "agentoperationrecovery",
    "deploymentreservationholderkind",
}


@pytest.fixture(params=["postgresql", "sqlite"])
def database_url(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> str:
    if request.param == "postgresql":
        url = request.getfixturevalue("postgres_url")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'agent_operations.db'}"
    # ``migrations/env.py`` resolves the URL through this function on each command.
    monkeypatch.setattr(db_utils, "get_database_url", lambda: url)
    return url


def _run(url: str, inspect: Any) -> Any:
    async def read() -> Any:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(inspect)
        finally:
            await engine.dispose()

    return asyncio.run(read())


def _schema(connection: sa.Connection) -> tuple[set[str], set[str], set[str]]:
    inspector = sa.inspect(connection)
    tables = set(inspector.get_table_names()) & NEW_TABLES
    columns = {c["name"] for c in inspector.get_columns("applicationdriverversion")}
    enum_types: set[str] = set()
    if connection.dialect.name == "postgresql":
        rows = connection.execute(sa.text("SELECT typname FROM pg_type"))
        enum_types = {row.typname for row in rows} & ENUM_TYPES
    return tables, columns, enum_types


def _model_drift(connection: sa.Connection) -> list[Any]:
    """Differences between the models and the migrated schema, for this revision's objects."""
    context = MigrationContext.configure(
        connection, opts={"compare_type": True, "compare_server_default": False}
    )
    drift = []
    for diff in compare_metadata(context, SQLModel.metadata):
        text = repr(diff)
        if any(name in text for name in (*NEW_TABLES, "actions_source")):
            drift.append(diff)
    return drift


def _check_constraints(
    connection: sa.Connection, schema: str | None = None
) -> set[tuple[str, str]]:
    inspector = sa.inspect(connection)
    return {
        (str(check["name"]), check["sqltext"])
        for check in inspector.get_check_constraints("agentoperation", schema=schema)
    }


def _fresh_check_constraints(url: str, tmp_path: Path) -> set[tuple[str, str]]:
    """The ``agentoperation`` check constraints of a database built by ``create_all()``."""
    if sa.make_url(url).get_backend_name() == "postgresql":

        def build(connection: sa.Connection) -> set[tuple[str, str]]:
            connection.execute(sa.text("CREATE SCHEMA fresh"))
            connection.execute(sa.text("SET search_path TO fresh"))
            SQLModel.metadata.create_all(connection)
            checks = _check_constraints(connection, schema="fresh")
            connection.execute(sa.text("DROP SCHEMA fresh CASCADE"))
            connection.execute(sa.text("SET search_path TO public"))
            connection.commit()
            return checks

        return _run(url, build)

    fresh = f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}"

    def build_sqlite(connection: sa.Connection) -> set[tuple[str, str]]:
        SQLModel.metadata.create_all(connection)
        return _check_constraints(connection)

    return _run(fresh, build_sqlite)


def test_agent_operations_revision_upgrades_downgrades_and_upgrades_again(
    database_url: str, tmp_path: Path
) -> None:
    dialect = sa.make_url(database_url).get_backend_name()
    alembic_config = _get_alembic_config()

    command.upgrade(alembic_config, PREVIOUS_REVISION)
    tables, columns, enum_types = _run(database_url, _schema)
    assert not tables and "actions_source" not in columns and not enum_types

    # What ``styrmin db migrate`` runs.
    command.upgrade(alembic_config, "head")
    tables, columns, enum_types = _run(database_url, _schema)
    assert tables == NEW_TABLES
    assert "actions_source" in columns
    if dialect == "postgresql":
        assert enum_types == ENUM_TYPES
        assert _run(database_url, _model_drift) == []
    # Alembic does not compare check constraints, so compare them here: the
    # revision and ``create_all()`` must refuse the same combinations.
    migrated_checks = _run(database_url, _check_constraints)
    assert {name for name, _ in migrated_checks} == {
        "ck_agentoperation_at_most_one_parent",
        "ck_agentoperation_attempt_range",
        "ck_agentoperation_lease_id",
        "ck_agentoperation_lease_expiry",
        "ck_agentoperation_finished_at",
        "ck_agentoperation_error",
        "ck_agentoperation_result",
    }
    assert migrated_checks == _fresh_check_constraints(database_url, tmp_path)

    command.downgrade(alembic_config, PREVIOUS_REVISION)
    tables, columns, enum_types = _run(database_url, _schema)
    assert not tables and "actions_source" not in columns and not enum_types

    command.upgrade(alembic_config, REVISION)
    tables, columns, _ = _run(database_url, _schema)
    assert tables == NEW_TABLES
    assert "actions_source" in columns


def test_migration_applies_after_a_new_server_created_the_tables_at_startup(
    database_url: str,
) -> None:
    """A server of this release that starts before ``styrmin db migrate`` runs
    ``create_all()``, which creates the new tables but does not add
    ``actions_source`` to the existing ``applicationdriverversion`` table. The
    migration must still apply afterwards and add the column."""
    alembic_config = _get_alembic_config()
    command.upgrade(alembic_config, PREVIOUS_REVISION)

    def start_new_server(connection: sa.Connection) -> None:
        SQLModel.metadata.create_all(connection)
        connection.commit()

    _run(database_url, start_new_server)
    tables, columns, _ = _run(database_url, _schema)
    assert tables == NEW_TABLES
    assert "actions_source" not in columns

    command.upgrade(alembic_config, "head")
    tables, columns, _ = _run(database_url, _schema)
    assert tables == NEW_TABLES
    assert "actions_source" in columns
