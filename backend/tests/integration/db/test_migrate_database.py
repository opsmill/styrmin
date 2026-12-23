"""``migrate_database()`` brings each database state to the head (spec 034, contracts/server-start.md)."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import traceback
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from alembic.util import to_tuple
from asyncpg.exceptions import LockNotAvailableError
from loguru import logger
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from styrmin_backend import config
from styrmin_backend.db import migrate
from styrmin_backend.db.migrate import (
    MIGRATION_LOCK_KEY,
    MIGRATIONS_DIR,
    UPGRADE_DOCS_URL,
    V0_1_48_INDEX,
    V0_2_6_REVISION,
    DatabaseBehindError,
    DatabaseState,
    DatabaseTooOldError,
    MigrationResult,
    RevisionFailedError,
    StampFailedError,
    migrate_database,
)
from styrmin_backend.db.models import SQLModel
from tests.integration.db import migration_states
from tests.integration.db.migration_states import (
    ADD_PROBE_COLUMN_SOURCE,
    EXTRA_REVISION,
    FAILING_REVISION_SOURCE,
    FAILURE_TEXT,
    OTHER_APPLICATION_TABLE,
    UNKNOWN_REVISION,
    head,
    head_parents,
    schema_snapshot,
    script_directory,
)

if TYPE_CHECKING:
    from loguru import Message


#: Logged by a process that finds the migration lock taken, before it waits (research R4).
WAIT_MESSAGE = "another server process is applying database revisions; waiting"

#: The end of the message of a failed revision: what to do next.
NEXT_STEP = (
    "Fix the cause of the error, then restart the server or run `styrmin db migrate`, "
    "or go back to the previous release with `helm rollback`. During a `helm upgrade`, "
    "the pod of the previous release keeps serving requests."
)

#: The secret access key of the backup storage location that ``_store_a_secret()`` adds.
SECRET_ACCESS_KEY = "secret-access-key-of-the-storage-location"

#: For ``script_copy()``: a data revision that reads a secret access key, binds it as a parameter
#: of a statement, and fails on a column that does not exist. The database's error names the
#: column, not the value.
SECRET_PARAMETER_REVISION_SOURCE = """
def upgrade() -> None:
    connection = op.get_bind()
    secret = connection.execute(
        sa.text("SELECT secret_access_key FROM backupstoragelocation")
    ).scalar_one()
    connection.execute(
        sa.text(
            "UPDATE backupstoragelocation SET secret_access_key = :secret "
            "WHERE no_such_column IS NULL"
        ),
        {"secret": secret},
    )
"""

#: For ``script_copy()``: a revision that keeps the migration lock long enough for the other
#: processes of the test to find it taken.
SLOW_REVISION_SOURCE = """
import time


def upgrade() -> None:
    time.sleep(2)
"""

#: Run by each process of the test with three processes. Arguments: the script directory, a
#: file to create once the imports are done, and a file to wait for before migrating, so that
#: the three processes call ``migrate_database()`` within a few milliseconds of each other.
MIGRATE_WHEN_RELEASED = """
import asyncio
import json
import sys
import time
from pathlib import Path

from styrmin_backend.db import migrate

script_location, ready, release = (Path(argument) for argument in sys.argv[1:4])
migrate.MIGRATIONS_DIR = script_location
# Shorter than the slow revision: if the lock timeout were set before the migration lock is
# held, the processes that wait for the lock would fail.
migrate.MIGRATION_LOCK_TIMEOUT = "500ms"
ready.touch()
while not release.exists():
    time.sleep(0.01)
result = asyncio.run(migrate.migrate_database(apply=True))
print(json.dumps({"applied": result.applied}))
"""

#: Time for the processes of the test with three processes to import, then to migrate.
PROCESS_TIMEOUT = 60


def _heads() -> tuple[str, ...]:
    return tuple(sorted(script_directory().get_heads()))


def _revisions_after_v0_2_6(script_location: Path = MIGRATIONS_DIR) -> set[str]:
    return {
        revision.revision
        for revision in script_directory(script_location).iterate_revisions(
            "heads", V0_2_6_REVISION
        )
    }


@pytest.fixture
def logged() -> Iterator[list[str]]:
    """What loguru writes during the test: each record formatted, with its traceback if any."""
    messages: list[str] = []
    sink = logger.add(messages.append)
    yield messages
    logger.remove(sink)


@pytest.fixture
def warnings_logged() -> Iterator[list[tuple[str, str]]]:
    """Level and message of each record at WARNING or above that loguru receives during the test."""
    records: list[tuple[str, str]] = []

    def record(message: Message) -> None:
        records.append((message.record["level"].name, message.record["message"]))

    sink = logger.add(record, level="WARNING")
    yield records
    logger.remove(sink)


@pytest.fixture
async def url_with_password(database_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """``database_url``; on PostgreSQL, for a role whose password appears nowhere else.

    The container's own password, ``test``, is part of ordinary words such as "latest".
    """
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        return database_url
    role = f"styrmin_{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(
                text(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
            )
            await connection.execute(
                text(f'ALTER DATABASE "{url.database}" OWNER TO {role}')
            )
    finally:
        await engine.dispose()
    role_url = url.set(username=role, password=password).render_as_string(
        hide_password=False
    )
    monkeypatch.setattr(config.SETTINGS.database, "db_url", role_url)
    return role_url


async def test_migrate_database_applies_every_revision_to_an_empty_database(
    database_url: str,
) -> None:
    await migration_states.empty(database_url)

    result = await migrate_database(apply=True)

    revisions = list(script_directory().walk_revisions())
    assert result.state == DatabaseState.EMPTY
    assert result.recorded_before == ()
    assert sorted(result.applied) == sorted(rev.revision for rev in revisions)
    position = {revision: index for index, revision in enumerate(result.applied)}
    for revision in revisions:
        for parent in to_tuple(revision.down_revision, default=()):
            assert position[parent] < position[revision.revision]
    assert result.stamped is None
    assert result.recorded_after == _heads()
    assert (await schema_snapshot(database_url)).recorded == _heads()


async def test_migrate_database_applies_only_the_head_to_a_database_one_revision_behind(
    database_url: str, logged: list[str]
) -> None:
    await migration_states.behind(database_url)

    result = await migrate_database(apply=True)

    assert result == MigrationResult(
        state=DatabaseState.BEHIND,
        recorded_before=tuple(sorted(head_parents())),
        applied=(head(),),
        stamped=None,
        recorded_after=(head(),),
    )
    assert (await schema_snapshot(database_url)).recorded == (head(),)
    messages = "\n".join(logged)
    assert f"The database is at revision {', '.join(head_parents())}" in messages
    assert f"Applied database revision {head()}" in messages
    assert f"The database is at revision {head()}" in messages


@pytest.mark.parametrize("apply", [True, False])
async def test_migrate_database_changes_nothing_on_a_database_at_the_head(
    database_url: str, apply: bool
) -> None:
    await migration_states.up_to_date(database_url)
    before = await schema_snapshot(database_url)

    result = await migrate_database(apply=apply)

    assert result == MigrationResult(
        state=DatabaseState.UP_TO_DATE,
        recorded_before=_heads(),
        applied=(),
        stamped=None,
        recorded_after=_heads(),
    )
    assert await schema_snapshot(database_url) == before


@pytest.mark.parametrize("apply", [True, False])
@pytest.mark.parametrize(
    ("build", "recorded"),
    [
        (migration_states.unknown_revision, (UNKNOWN_REVISION,)),
        (
            migration_states.unknown_revision_beside_the_head,
            tuple(sorted((head(), UNKNOWN_REVISION))),
        ),
    ],
    ids=["unknown_revision", "unknown_revision_beside_the_head"],
)
async def test_migrate_database_changes_nothing_on_a_database_at_an_unknown_revision(
    database_url: str,
    warnings_logged: list[tuple[str, str]],
    build,
    recorded: tuple[str, ...],
    apply: bool,
) -> None:
    """After a rollback of one release, the older code starts on the newer schema (FR-008)."""
    await build(database_url)
    before = await schema_snapshot(database_url)

    result = await migrate_database(apply=apply)

    assert result == MigrationResult(
        state=DatabaseState.UNKNOWN_REVISION,
        recorded_before=recorded,
        applied=(),
        stamped=None,
        recorded_after=recorded,
    )
    assert warnings_logged == [
        (
            "WARNING",
            f"The database is at revision {UNKNOWN_REVISION}, unknown to this version of "
            "Styrmin; a rollback of one release is supported; nothing applied. To bring the "
            f"schema back to this version, run `styrmin db downgrade {head()}` with the image "
            "of the newer release",
        )
    ]
    assert await schema_snapshot(database_url) == before


async def test_migrate_database_records_v0_2_6_on_a_database_built_by_create_all(
    database_url: str, logged: list[str]
) -> None:
    await migration_states.v0_2_6(database_url)

    result = await migrate_database(apply=True)

    assert result.state == DatabaseState.V0_2_6
    assert result.recorded_before == ()
    assert result.stamped == V0_2_6_REVISION
    assert V0_2_6_REVISION not in result.applied
    assert set(result.applied) == _revisions_after_v0_2_6()
    assert result.recorded_after == _heads()
    assert (await schema_snapshot(database_url)).recorded == _heads()
    messages = "\n".join(logged)
    assert "no recorded revision" in messages
    assert V0_1_48_INDEX.name in messages
    assert f"{V0_2_6_REVISION} (v0.2.6)" in messages
    assert f"The database is at revision {', '.join(_heads())}" in messages


async def test_migrate_database_applies_the_revisions_after_the_one_it_records(
    database_url: str, tmp_path: Path
) -> None:
    """After the stamp, the same start applies the revisions that follow v0.2.6."""
    copy = migration_states.script_copy(tmp_path, ADD_PROBE_COLUMN_SOURCE)
    await migration_states.v0_2_6(database_url)

    result = await migrate_database(apply=True, script_location=copy)

    assert result.stamped == V0_2_6_REVISION
    assert set(result.applied) == _revisions_after_v0_2_6(copy)
    assert result.applied[-1] == EXTRA_REVISION
    assert result.recorded_after == (EXTRA_REVISION,)
    snapshot = await schema_snapshot(database_url)
    assert snapshot.recorded == (EXTRA_REVISION,)
    assert "probe" in snapshot.tables["backup"]["columns"]


@pytest.mark.parametrize("apply", [True, False])
@pytest.mark.parametrize(
    "build",
    [migration_states.before_v0_1_48, migration_states.without_backup_table],
    ids=["without_the_v0_1_48_index", "without_the_backup_table"],
)
async def test_migrate_database_refuses_a_database_created_before_v0_1_48(
    database_url: str, build, apply: bool
) -> None:
    await build(database_url)
    before = await schema_snapshot(database_url)

    with pytest.raises(DatabaseTooOldError) as error:
        await migrate_database(apply=apply)

    assert UPGRADE_DOCS_URL in str(error.value)
    assert f"styrmin db stamp {V0_2_6_REVISION}" in str(error.value)
    assert await schema_snapshot(database_url) == before


@pytest.mark.parametrize(
    ("build", "recorded"),
    [
        (migration_states.empty, None),
        (migration_states.v0_2_6, None),
        (migration_states.behind, ", ".join(sorted(head_parents()))),
    ],
    ids=["empty", "v0_2_6", "behind"],
)
async def test_migrate_database_without_apply_refuses_a_database_behind_the_head(
    database_url: str, build, recorded: str | None
) -> None:
    await build(database_url)
    before = await schema_snapshot(database_url)

    with pytest.raises(DatabaseBehindError) as error:
        await migrate_database(apply=False)

    assert error.value.recorded == recorded
    assert error.value.head == head()
    message = str(error.value)
    assert "`styrmin db migrate`" in message
    assert "STYRMIN_DB_MIGRATE_ON_START=false" in message
    assert head() in message
    assert (recorded or "no recorded revision") in message
    assert await schema_snapshot(database_url) == before


@pytest.mark.parametrize("database_url", ["postgresql"], indirect=True)
async def test_migrate_database_without_apply_waits_for_the_migration_lock(
    database_url: str, logged: list[str]
) -> None:
    """A server that only reads the revision still waits for one that applies revisions."""
    await migration_states.up_to_date(database_url)
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as other:
            lock = {"key": MIGRATION_LOCK_KEY}
            await other.execute(text("SELECT pg_advisory_lock(:key)"), lock)
            check = asyncio.create_task(migrate_database(apply=False))
            async with asyncio.timeout(30):
                while WAIT_MESSAGE not in "\n".join(logged):
                    await asyncio.sleep(0.05)
            assert not check.done()
            await other.execute(text("SELECT pg_advisory_unlock(:key)"), lock)
            result = await asyncio.wait_for(check, timeout=30)
    finally:
        await engine.dispose()

    assert result.state == DatabaseState.UP_TO_DATE


async def test_migrate_database_reads_a_database_with_only_other_applications_tables_as_empty(
    database_url: str,
) -> None:
    await migration_states.other_application_only(database_url)

    result = await migrate_database(apply=True)

    assert result.state == DatabaseState.EMPTY
    assert result.recorded_after == _heads()
    assert OTHER_APPLICATION_TABLE in (await schema_snapshot(database_url)).tables


@pytest.mark.parametrize(
    ("build", "state"),
    [
        (migration_states.empty, DatabaseState.EMPTY),
        (migration_states.v0_2_6, DatabaseState.V0_2_6),
    ],
    ids=["empty", "v0_2_6"],
)
async def test_migrate_database_reads_an_empty_version_table_as_no_recorded_revision(
    database_url: str, build, state: DatabaseState
) -> None:
    await build(database_url)
    await migration_states.add_empty_version_table(database_url)
    assert (await schema_snapshot(database_url)).recorded == ()

    result = await migrate_database(apply=True)

    assert result.state == state
    assert result.recorded_before == ()
    assert result.recorded_after == _heads()


@pytest.mark.parametrize(
    ("build", "recorded", "left_at"),
    [
        (migration_states.up_to_date, (head(),), f"left at {head()}"),
        # The stamp of V0_2_6_REVISION is rolled back with the revisions (research R3).
        (migration_states.v0_2_6, None, "left with no recorded revision"),
    ],
    ids=["at_the_previous_head", "v0_2_6"],
)
async def test_migrate_database_rolls_back_everything_when_a_revision_fails(
    url_with_password: str,
    tmp_path: Path,
    logged: list[str],
    build,
    recorded: tuple[str, ...] | None,
    left_at: str,
) -> None:
    copy = migration_states.script_copy(tmp_path, FAILING_REVISION_SOURCE)
    await build(url_with_password)
    before = await schema_snapshot(url_with_password)

    with pytest.raises(RevisionFailedError) as error:
        await migrate_database(apply=True, script_location=copy)

    assert error.value.revision == EXTRA_REVISION
    assert isinstance(error.value.__cause__, RuntimeError)
    message = str(error.value)
    assert message == (
        f"Revision {EXTRA_REVISION} failed: RuntimeError: {FAILURE_TEXT}; "
        f"the database was {left_at}. {NEXT_STEP}"
    )
    after = await schema_snapshot(url_with_password)
    assert after == before
    assert after.recorded == recorded
    secrets_in_url = [url_with_password]
    if password := make_url(url_with_password).password:
        secrets_in_url.append(password)
    for secret in secrets_in_url:
        assert secret not in "\n".join(logged)
        assert secret not in message


async def _store_a_secret(url: str) -> None:
    """Add a backup storage location whose secret access key is ``SECRET_ACCESS_KEY``."""
    table = SQLModel.metadata.tables["backupstoragelocation"]
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                table.insert().values(
                    id=uuid.uuid4(),
                    name="garage",
                    endpoint="http://garage:3900",
                    bucket="backups",
                    region="garage",
                    access_key_id="GK0123",
                    secret_access_key=SECRET_ACCESS_KEY,
                )
            )
    finally:
        await engine.dispose()


async def test_migrate_database_hides_the_parameters_of_a_failed_statement(
    database_url: str, tmp_path: Path, logged: list[str]
) -> None:
    copy = migration_states.script_copy(tmp_path, SECRET_PARAMETER_REVISION_SOURCE)
    await migration_states.up_to_date(database_url)
    await _store_a_secret(database_url)

    with pytest.raises(RevisionFailedError) as error:
        await migrate_database(apply=True, script_location=copy)

    assert error.value.revision == EXTRA_REVISION
    assert isinstance(error.value.__cause__, DBAPIError)
    # What uvicorn logs when the application start fails: the error, its cause and their tracebacks.
    shown = "".join(traceback.format_exception(error.value))
    assert "no_such_column" in shown
    assert SECRET_ACCESS_KEY not in shown
    assert SECRET_ACCESS_KEY not in "\n".join(logged)


async def _url_that_cannot_create_a_table(url: str) -> str:
    """``url`` for a user that can read the database but not create a table in it.

    SQLite: the file opened read-only. PostgreSQL: a new role, which neither owns the database
    nor has the CREATE privilege on the schema ``public`` (PostgreSQL 15 and later).
    """
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite":
        return f"sqlite+aiosqlite:///file:{parsed.database}?mode=ro&uri=true"
    role = f"styrmin_{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(
                text(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
            )
    finally:
        await engine.dispose()
    return parsed.set(username=role, password=password).render_as_string(
        hide_password=False
    )


async def test_migrate_database_rolls_back_when_recording_v0_2_6_fails(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database user without the right to create a table cannot record a revision."""
    await migration_states.v0_2_6(database_url)
    before = await schema_snapshot(database_url)
    monkeypatch.setattr(
        config.SETTINGS.database,
        "db_url",
        await _url_that_cannot_create_a_table(database_url),
    )

    with pytest.raises(StampFailedError) as error:
        await migrate_database(apply=True)

    assert error.value.revision == V0_2_6_REVISION
    assert isinstance(error.value.__cause__, DBAPIError)
    message = str(error.value)
    assert message.startswith(f"Recording revision {V0_2_6_REVISION} (v0.2.6) failed: ")
    assert message.endswith(
        f"; the database was left with no recorded revision. {NEXT_STEP}"
    )
    assert await schema_snapshot(database_url) == before


async def _wait_until_ready(
    processes: list[subprocess.Popen[bytes]], ready: list[Path]
) -> None:
    for _ in range(PROCESS_TIMEOUT * 20):
        if all(path.exists() for path in ready):
            return
        for process in processes:
            if process.poll() is not None:
                _, stderr = process.communicate()
                pytest.fail(f"A process exited before migrating:\n{stderr.decode()}")
        await asyncio.sleep(0.05)
    pytest.fail(f"The processes did not import within {PROCESS_TIMEOUT} seconds")


@pytest.mark.parametrize("database_url", ["postgresql"], indirect=True)
async def test_migrate_database_applies_a_revision_once_when_three_processes_start_together(
    database_url: str, tmp_path: Path
) -> None:
    copy = migration_states.script_copy(tmp_path, SLOW_REVISION_SOURCE)
    # At the real head: one revision behind the copy.
    await migration_states.up_to_date(database_url)
    script = tmp_path / "migrate_when_released.py"
    script.write_text(MIGRATE_WHEN_RELEASED)
    release = tmp_path / "release"
    ready = [tmp_path / f"ready-{index}" for index in range(3)]
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("STYRMIN_")
    } | {"STYRMIN_DB_URL": database_url}
    processes = [
        subprocess.Popen(  # noqa: S603 - fixed arguments
            [sys.executable, script, copy, path, release],
            cwd=tmp_path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for path in ready
    ]
    try:
        await _wait_until_ready(processes, ready)
        release.touch()
        outputs = [
            process.communicate(timeout=PROCESS_TIMEOUT) for process in processes
        ]
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()

    logs = [stderr.decode() for _, stderr in outputs]
    assert [process.returncode for process in processes] == [0, 0, 0], logs
    applied = [
        json.loads(stdout.decode().splitlines()[-1])["applied"] for stdout, _ in outputs
    ]
    assert sorted(applied) == [[], [], [EXTRA_REVISION]], logs
    assert any(WAIT_MESSAGE in log for log in logs), logs
    assert (await schema_snapshot(database_url)).recorded == (EXTRA_REVISION,)


@pytest.mark.parametrize("database_url", ["postgresql"], indirect=True)
async def test_migrate_database_stops_a_revision_that_waits_for_a_table_lock(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Shorter than the 10 seconds of production, so that the test does not wait them.
    monkeypatch.setattr(migrate, "MIGRATION_LOCK_TIMEOUT", "500ms")
    copy = migration_states.script_copy(tmp_path, ADD_PROBE_COLUMN_SOURCE)
    await migration_states.up_to_date(database_url)
    before = await schema_snapshot(database_url)
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as other:
            # Holds an ACCESS SHARE lock on ``backup`` until it commits, as a request of the
            # running server would; the revision's ALTER TABLE waits for it.
            transaction = await other.begin()
            await other.execute(text("SELECT count(*) FROM backup"))

            with pytest.raises(RevisionFailedError) as error:
                await asyncio.wait_for(
                    migrate_database(apply=True, script_location=copy), timeout=30
                )

            assert error.value.revision == EXTRA_REVISION
            cause = error.value.__cause__
            assert isinstance(cause, DBAPIError)
            assert isinstance(cause.orig.__cause__, LockNotAvailableError)
            assert await schema_snapshot(database_url) == before
            await transaction.commit()
    finally:
        await engine.dispose()

    result = await migrate_database(apply=True, script_location=copy)

    assert result.applied == (EXTRA_REVISION,)
    assert "probe" in (await schema_snapshot(database_url)).tables["backup"]["columns"]
