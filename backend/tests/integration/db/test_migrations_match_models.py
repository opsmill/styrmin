"""The revisions build the schema that the models describe (spec 034, FR-009, research R10).

A fresh install builds its database with the revisions; the code reads and writes the tables
that the models describe. A model change without the matching revision fails these tests.
"""

from typing import Any

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.sql import functions

from styrmin_backend.db import models
from styrmin_backend.db.models import SQLModel
from tests.integration.db import migration_states

# ``applicationinstance`` and ``deployment`` reference each other, so SQLAlchemy cannot sort
# them and warns that it does not consider their foreign keys. The warning concerns only the
# order in which SQLAlchemy lists the tables: the comparison still compares the foreign keys
# between the two tables, as
# ``test_comparison_reports_a_foreign_key_between_the_tables_that_reference_each_other`` shows.
pytestmark = pytest.mark.filterwarnings(
    "ignore:Cannot correctly sort tables; there are unresolvable cycles between tables "
    '"applicationinstance, deployment":sqlalchemy.exc.SAWarning'
)


@pytest.fixture(autouse=True)
def render_now_as_the_server_does(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo, for the test, Prefect's rendering of ``now()`` on SQLite.

    ``prefect.server.utilities.database``, which other test modules import through
    ``prefect.testing.utilities``, makes the whole process render ``now()`` as ``strftime(...)``
    on SQLite. Importing ``styrmin_backend.server.app`` does not load it, so ``now()`` renders
    as ``CURRENT_TIMESTAMP`` there, as in the revisions. Without this fixture, every
    ``server_default=func.now()`` of the models would differ on SQLite whenever pytest collects
    such a module in the same run.
    """
    dispatcher = vars(functions.now).get("_compiler_dispatcher")
    if dispatcher is not None:
        monkeypatch.delitem(dispatcher.specs, "sqlite", raising=False)


def _models() -> sa.MetaData:
    """A copy of the tables that ``styrmin_backend.db.models`` defines.

    Not ``SQLModel.metadata`` itself: it also holds the tables that test modules define, such as
    ``dummymodel``, when pytest collects them in the same run.
    """
    metadata = sa.MetaData()
    for value in vars(models).values():
        if (
            isinstance(value, type)
            and issubclass(value, SQLModel)
            and value.__module__ == models.__name__
            and isinstance(getattr(value, "__table__", None), sa.Table)
        ):
            value.__table__.to_metadata(metadata)
    return metadata


async def _differences(url: str, metadata: sa.MetaData) -> list[Any]:
    """The changes that ``alembic revision --autogenerate`` would write for ``metadata``."""
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(
                lambda sync_connection: compare_metadata(
                    MigrationContext.configure(
                        sync_connection,
                        # The options that env.py gives ``alembic revision --autogenerate``.
                        opts={"compare_type": True, "compare_server_default": True},
                    ),
                    metadata,
                )
            )
    finally:
        await engine.dispose()


async def test_revisions_build_the_schema_of_the_models(database_url: str) -> None:
    await migration_states.up_to_date(database_url)

    assert await _differences(database_url, _models()) == []


async def test_comparison_reports_a_column_that_no_revision_adds(
    database_url: str,
) -> None:
    """Without this test, the first one would also pass if the comparison compared nothing."""
    await migration_states.up_to_date(database_url)
    changed_models = _models()
    changed_models.tables["backup"].append_column(
        sa.Column("probe", sa.Integer, nullable=True)
    )

    differences = await _differences(database_url, changed_models)

    assert len(differences) == 1, differences
    kind, _schema, table, column = differences[0]
    assert (kind, table, column.name) == ("add_column", "backup", "probe")


async def test_comparison_reports_a_foreign_key_between_the_tables_that_reference_each_other(
    database_url: str,
) -> None:
    await migration_states.up_to_date_without_active_instance_foreign_key(database_url)

    differences = await _differences(database_url, _models())

    assert len(differences) == 1, differences
    kind, foreign_key = differences[0]
    assert (kind, foreign_key.table.name, foreign_key.column_keys) == (
        "add_fk",
        "deployment",
        ["active_application_instance_id"],
    )
