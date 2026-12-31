"""Agent operation and reservation storage on a real database: SQLite and PostgreSQL.

The fixtures are the step storage fixtures: one deployment with an instance, a
backup, a restore and two tasks. The Styrmin tasks use the same database.
"""

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.helpers.databases import create_schema
from tests.helpers.orchestration import stafett_on
from tests.integration.steps.conftest import (  # noqa: F401 - pytest fixtures
    parents,
    uow,
)


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "postgresql":
        return request.getfixturevalue("postgres_url")
    # A file: Stafett reads and writes on connections of its own.
    return f"sqlite+aiosqlite:///{tmp_path / 'styrmin.db'}"


@pytest.fixture
async def session(database_url: str) -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine(database_url)
    async with engine.begin() as connection:
        await create_schema(connection)
    with stafett_on(engine):
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
    await engine.dispose()
