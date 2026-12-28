"""Give each test its own database without building the schema from scratch every time.

``create_schema()`` is for a test that needs the tables of the models. ``prepare()`` is for a test
that needs a state that the Alembic revisions build: replaying every revision takes about ten
times as long as copying the result.
"""

from __future__ import annotations

import functools
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel
from stafett.storage import Tables

from styrmin_backend.db import models  # noqa: F401 - registers the tables

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy.ext.asyncio import AsyncConnection

_sqlite_templates = tempfile.TemporaryDirectory(prefix="styrmin-test-databases-")
#: The PostgreSQL templates built so far: server address and name of the template database.
_postgres_templates: set[tuple[str | None, int | None, str]] = set()


@functools.cache
def _schema_script(dialect: str) -> str:
    """The statements that ``create_all()`` runs on an empty database."""
    statements: list[str] = []

    def record(statement: sa.DDLElement, *_args: object, **_kwargs: object) -> None:
        statements.append(str(statement.compile(dialect=engine.dialect)).strip())

    engine = sa.create_mock_engine(f"{dialect}://", record)
    SQLModel.metadata.create_all(engine, checkfirst=False)
    # The server creates the tables of the runs with a revision.
    Tables().metadata.create_all(engine, checkfirst=False)
    return ";\n".join(statements)


async def create_schema(connection: AsyncConnection) -> None:
    """Create the tables of the models in a new, empty database, as ``create_all()`` does."""
    driver_connection = (await connection.get_raw_connection()).driver_connection
    assert driver_connection is not None
    if connection.dialect.name == "sqlite":
        await driver_connection.executescript(_schema_script("sqlite"))
    else:
        await driver_connection.execute(_schema_script("postgresql"))


async def prepare(
    url: str, state: str, build: Callable[[str], Awaitable[None]]
) -> None:
    """Give the new, empty database at ``url`` the state that ``build`` creates.

    ``build`` runs once per session and database server, on a template that later calls copy.
    ``state`` names the template, so one name must always go with the same ``build``. A user of
    ``url`` that cannot create databases gets no copy: ``build`` then runs on ``url`` itself.
    """
    target = sa.make_url(url)
    if target.get_backend_name() == "sqlite":
        assert target.database is not None
        template = Path(_sqlite_templates.name) / f"{state}.db"
        if not template.exists():
            building = template.with_suffix(".building")
            building.unlink(missing_ok=True)
            await build(f"sqlite+aiosqlite:///{building}")
            building.rename(template)
        shutil.copyfile(template, target.database)
        return

    template_name = f"template_{state}"
    key = (target.host, target.port, template_name)
    engine = create_async_engine(
        target.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    try:
        async with engine.connect() as connection:

            async def run(statement: str) -> None:
                await connection.execute(sa.text(statement))

            can_create = await connection.scalar(
                sa.text(
                    "SELECT rolcreatedb OR rolsuper FROM pg_roles "
                    "WHERE rolname = current_user"
                )
            )
            if not can_create:
                await build(url)
                return

            if key not in _postgres_templates:
                await run(f'DROP DATABASE IF EXISTS "{template_name}"')
                await run(f'CREATE DATABASE "{template_name}"')
                await build(
                    target.set(database=template_name).render_as_string(
                        hide_password=False
                    )
                )
                _postgres_templates.add(key)
            await run(f'DROP DATABASE "{target.database}"')
            await run(f'CREATE DATABASE "{target.database}" TEMPLATE "{template_name}"')
    finally:
        await engine.dispose()
