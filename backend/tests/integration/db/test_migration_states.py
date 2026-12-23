"""Each builder of ``migration_states`` gives the database state it claims (spec 034)."""

from pathlib import Path

from styrmin_backend.db.migrate import V0_1_48_INDEX
from tests.integration.db import migration_states
from tests.integration.db.migration_states import (
    ADD_PROBE_COLUMN_SOURCE,
    EXTRA_REVISION,
    UNKNOWN_REVISION,
    SchemaSnapshot,
    head,
    head_parents,
    schema_snapshot,
    script_directory,
)

V0_1_48_INDEX_SHAPE = (V0_1_48_INDEX.columns, False)


async def test_empty_has_no_table(database_url: str) -> None:
    await migration_states.empty(database_url)

    assert await schema_snapshot(database_url) == SchemaSnapshot(
        tables={}, recorded=None
    )


async def test_up_to_date_records_the_head(database_url: str) -> None:
    await migration_states.up_to_date(database_url)

    assert (await schema_snapshot(database_url)).recorded == (head(),)


async def test_behind_records_the_parent_of_the_head(database_url: str) -> None:
    await migration_states.behind(database_url)

    assert (await schema_snapshot(database_url)).recorded == tuple(
        sorted(head_parents())
    )


async def test_v0_2_6_has_the_v0_1_48_index_and_no_recorded_revision(
    database_url: str,
) -> None:
    await migration_states.v0_2_6(database_url)

    snapshot = await schema_snapshot(database_url)
    assert snapshot.recorded is None
    assert "alembic_version" not in snapshot.tables
    indexes = snapshot.tables[V0_1_48_INDEX.table]["indexes"]
    assert indexes[V0_1_48_INDEX.name] == V0_1_48_INDEX_SHAPE


async def test_before_v0_1_48_has_no_v0_1_48_index_and_no_recorded_revision(
    database_url: str,
) -> None:
    await migration_states.before_v0_1_48(database_url)

    snapshot = await schema_snapshot(database_url)
    assert snapshot.recorded is None
    assert "alembic_version" not in snapshot.tables
    assert V0_1_48_INDEX.name not in snapshot.tables[V0_1_48_INDEX.table]["indexes"]


async def test_unknown_revision_records_a_revision_no_script_has(
    database_url: str,
) -> None:
    await migration_states.unknown_revision(database_url)

    assert (await schema_snapshot(database_url)).recorded == (UNKNOWN_REVISION,)
    known = {revision.revision for revision in script_directory().walk_revisions()}
    assert UNKNOWN_REVISION not in known


async def test_unknown_revision_beside_the_head_records_both(
    database_url: str,
) -> None:
    await migration_states.unknown_revision_beside_the_head(database_url)

    assert (await schema_snapshot(database_url)).recorded == tuple(
        sorted((head(), UNKNOWN_REVISION))
    )


async def test_script_copy_applies_its_extra_revision_after_the_head(
    database_url: str, tmp_path: Path
) -> None:
    copy = migration_states.script_copy(tmp_path, ADD_PROBE_COLUMN_SOURCE)
    await migration_states.up_to_date(database_url)
    before = await schema_snapshot(database_url)

    await migration_states.upgrade(database_url, "heads", script_location=copy)

    after = await schema_snapshot(database_url)
    assert script_directory(copy).get_heads() == [EXTRA_REVISION]
    assert script_directory(copy).get_revision(EXTRA_REVISION).down_revision == head()
    assert after.recorded == (EXTRA_REVISION,)
    added = (
        after.tables["backup"]["columns"].keys()
        - before.tables["backup"]["columns"].keys()
    )
    assert added == {"probe"}
