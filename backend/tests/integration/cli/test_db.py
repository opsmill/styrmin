"""``styrmin db`` in a process of its own, on a real database."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from styrmin_backend import config
from styrmin_backend.cli.db import db_app
from styrmin_backend.db.migrate import (
    V0_2_6_REVISION,
    DatabaseTooOldError,
)
from tests.integration.db import migration_states
from tests.integration.db.migration_states import (
    UNKNOWN_REVISION,
    head,
    head_parents,
    schema_snapshot,
)


@pytest.fixture
def sqlite_url(tmp_path: Path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path / 'styrmin.db'}"


def _styrmin(url: str, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the ``styrmin`` executable on ``url`` as ``kubectl exec`` does: no terminal, 80 columns.

    A subprocess, because Alembic's ``db status`` writes to the ``sys.stdout`` of its import
    time, which pytest's capture fixtures do not see.
    """
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("STYRMIN_")
    }
    env |= {"STYRMIN_DB_URL": url, "COLUMNS": "80"}
    return subprocess.run(  # noqa: S603 - fixed arguments
        [Path(sys.executable).with_name("styrmin"), *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_db_migrate_brings_a_v0_2_6_database_to_the_head(
    sqlite_url: str, tmp_path: Path
) -> None:
    asyncio.run(migration_states.v0_2_6(sqlite_url))

    migrate = _styrmin(sqlite_url, tmp_path, "db", "migrate")
    status = _styrmin(sqlite_url, tmp_path, "db", "status")

    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    assert status.returncode == 0, status.stdout + status.stderr
    assert f"Rev: {head()} (head)" in status.stdout


def test_db_migrate_refuses_a_database_created_before_v0_1_48(
    sqlite_url: str, tmp_path: Path
) -> None:
    asyncio.run(migration_states.before_v0_1_48(sqlite_url))
    before = asyncio.run(schema_snapshot(sqlite_url))

    migrate = _styrmin(sqlite_url, tmp_path, "db", "migrate")

    assert migrate.returncode == 1, migrate.stdout + migrate.stderr
    # On one line: a person copies the `styrmin db stamp` command and the link from it.
    assert str(DatabaseTooOldError()) in migrate.stdout
    assert asyncio.run(schema_snapshot(sqlite_url)) == before


def test_db_migrate_changes_nothing_on_a_database_at_an_unknown_revision(
    sqlite_url: str, tmp_path: Path
) -> None:
    asyncio.run(migration_states.unknown_revision(sqlite_url))
    before = asyncio.run(schema_snapshot(sqlite_url))

    migrate = _styrmin(sqlite_url, tmp_path, "db", "migrate")

    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    # Loguru writes the warning to stderr.
    warnings = [line for line in migrate.stderr.splitlines() if "WARNING" in line]
    assert len(warnings) == 1, migrate.stderr
    assert UNKNOWN_REVISION in warnings[0]
    assert "a rollback of one release is supported" in warnings[0]
    assert f"run `styrmin db downgrade {head()}`" in warnings[0]
    assert "All migrations applied successfully" not in migrate.stdout
    assert f"Nothing applied. The database is at revision {UNKNOWN_REVISION}." in (
        migrate.stdout
    )
    assert asyncio.run(schema_snapshot(sqlite_url)) == before


@pytest.mark.parametrize(
    "revision",
    [
        pytest.param(V0_2_6_REVISION, id="v0.2.6"),
        # Not the head, so recording the head instead would fail the test.
        pytest.param(head_parents()[0], id="parent-of-head"),
    ],
)
def test_db_stamp_records_the_given_revision(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    sqlite_url: str,
    revision: str,
) -> None:
    asyncio.run(migration_states.v0_2_6(sqlite_url))
    monkeypatch.setattr(config.SETTINGS.database, "db_url", sqlite_url)

    with pytest.raises(SystemExit) as exc_info:
        db_app(["stamp", revision])

    assert exc_info.value.code == 0
    assert asyncio.run(schema_snapshot(sqlite_url)).recorded == (revision,)
    assert f"Database stamped at {revision}." in capsys.readouterr().out


def test_db_stamp_without_a_revision_is_a_usage_error_and_records_nothing(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    sqlite_url: str,
) -> None:
    """Recording the head by default would mark revisions as applied that never ran."""
    asyncio.run(migration_states.v0_2_6(sqlite_url))
    monkeypatch.setattr(config.SETTINGS.database, "db_url", sqlite_url)
    before = asyncio.run(schema_snapshot(sqlite_url))

    with pytest.raises(SystemExit) as exc_info:
        db_app(["stamp"])

    assert exc_info.value.code != 0
    output = capsys.readouterr()
    assert 'parameter "--revision" requires an argument' in output.err
    assert "Stamping" not in output.out
    after = asyncio.run(schema_snapshot(sqlite_url))
    assert after.recorded is None
    assert after == before
