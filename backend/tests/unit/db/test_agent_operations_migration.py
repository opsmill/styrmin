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


def test_agent_operations_revision_upgrades_downgrades_and_upgrades_again(
    database_url: str,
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

    command.downgrade(alembic_config, PREVIOUS_REVISION)
    tables, columns, enum_types = _run(database_url, _schema)
    assert not tables and "actions_source" not in columns and not enum_types

    command.upgrade(alembic_config, REVISION)
    tables, columns, _ = _run(database_url, _schema)
    assert tables == NEW_TABLES
    assert "actions_source" in columns
