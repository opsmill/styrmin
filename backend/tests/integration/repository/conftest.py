import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.helpers.databases import create_schema


@pytest.fixture
async def session():
    """Create a new database for testing."""
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await create_schema(conn)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
    await engine.dispose()
