"""Tests for the database management commands."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from alembic.util.exc import CommandError
from pytest_mock import MockerFixture

from styrmin_backend import config
from styrmin_backend.cli.db import db_app
from styrmin_backend.db.migrate import (
    V0_2_6_REVISION,
    DatabaseMigrationError,
    DatabaseState,
    DatabaseTooOldError,
    MigrationResult,
)
from tests.unit.db import migration_states
from tests.unit.db.migration_states import (
    UNKNOWN_REVISION,
    head,
    head_parents,
    schema_snapshot,
)


#: What ``migrate_database()`` returns in the tests of ``db init`` and ``db migrate``.
MIGRATED = MigrationResult(
    state=DatabaseState.BEHIND,
    recorded_before=("aaaaaaaaaaaa",),
    applied=("bbbbbbbbbbbb",),
    stamped=None,
    recorded_after=("bbbbbbbbbbbb",),
)


@pytest.fixture
def migrate_database(mocker: MockerFixture) -> AsyncMock:
    return mocker.patch(
        "styrmin_backend.cli.db.migrate_database",
        new_callable=AsyncMock,
        return_value=MIGRATED,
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


def test_db_init_help_shows_options(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that db init --help shows expected options."""
    with pytest.raises(SystemExit) as exc_info:
        db_app(["init", "--help"])

    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    assert "--config-file" in output or "CONFIG-FILE" in output


def test_db_commands_available(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that all db commands are available."""
    with pytest.raises(SystemExit) as exc_info:
        db_app(["--help"])

    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    assert "init" in output
    assert "migrate" in output
    assert "downgrade" in output
    assert "status" in output
    assert "stamp" in output


@pytest.mark.parametrize(
    ("command", "success"),
    [
        ("init", "Database initialized successfully"),
        ("migrate", "All migrations applied successfully"),
    ],
)
@pytest.mark.parametrize("migrate_on_start", [True, False])
def test_db_command_applies_every_pending_revision_whatever_the_start_setting(
    capsys: pytest.CaptureFixture[str],
    mocker: MockerFixture,
    migrate_database: AsyncMock,
    command: str,
    success: str,
    migrate_on_start: bool,
) -> None:
    """``db init`` and ``db migrate`` are what people run when the start does not migrate."""
    mock_config = mocker.patch("styrmin_backend.cli.db.config")
    mock_config.SETTINGS.database.db_migrate_on_start = migrate_on_start

    with pytest.raises(SystemExit) as exc_info:
        db_app([command])

    assert exc_info.value.code == 0
    mock_config.SETTINGS.initialize.assert_called_once_with()
    migrate_database.assert_awaited_once_with(apply=True)
    output = capsys.readouterr().out
    assert success in output
    assert "bbbbbbbbbbbb" in output


@pytest.mark.parametrize(
    ("command", "success"),
    [
        ("init", "Database initialized successfully"),
        ("migrate", "All migrations applied successfully"),
    ],
)
def test_db_command_says_nothing_was_applied_on_a_database_at_an_unknown_revision(
    capsys: pytest.CaptureFixture[str],
    mocker: MockerFixture,
    migrate_database: AsyncMock,
    command: str,
    success: str,
) -> None:
    migrate_database.return_value = MigrationResult(
        state=DatabaseState.UNKNOWN_REVISION,
        recorded_before=(UNKNOWN_REVISION,),
        applied=(),
        stamped=None,
        recorded_after=(UNKNOWN_REVISION,),
    )
    mocker.patch("styrmin_backend.cli.db.config")

    with pytest.raises(SystemExit) as exc_info:
        db_app([command])

    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    assert success not in output
    assert f"Nothing applied. The database is at revision {UNKNOWN_REVISION}." in output


@pytest.mark.usefixtures("migrate_database")
def test_db_init_with_config_file(mocker: MockerFixture) -> None:
    """Test that db init loads config from specified file."""
    mock_config = mocker.patch("styrmin_backend.cli.db.config")

    config_path = "/path/to/config.toml"
    with pytest.raises(SystemExit) as exc_info:
        db_app(["init", "--config-file", config_path])

    assert exc_info.value.code == 0
    mock_config.SETTINGS.initialize.assert_called_once_with(config_path)


@pytest.mark.parametrize(
    ("command", "failure"),
    [("init", "Failed to initialize database"), ("migrate", "Migration failed")],
)
def test_db_command_prints_the_migration_error_and_exits_1(
    capsys: pytest.CaptureFixture[str],
    mocker: MockerFixture,
    migrate_database: AsyncMock,
    command: str,
    failure: str,
) -> None:
    migrate_database.side_effect = DatabaseMigrationError(
        "Revision bbbbbbbbbbbb failed"
    )
    mocker.patch("styrmin_backend.cli.db.config")

    with pytest.raises(SystemExit) as exc_info:
        db_app([command])

    assert exc_info.value.code == 1
    output = capsys.readouterr().out
    assert failure in output
    assert "Revision bbbbbbbbbbbb failed" in output


def test_db_downgrade_calls_alembic_downgrade(mocker: MockerFixture) -> None:
    """Test that db downgrade calls alembic downgrade -1."""
    mock_downgrade = mocker.patch("styrmin_backend.cli.db.alembic_command.downgrade")
    mock_config = mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    with pytest.raises(SystemExit) as exc_info:
        db_app(["downgrade"])

    assert exc_info.value.code == 0
    mock_config.SETTINGS.initialize.assert_called_once_with()
    mock_downgrade.assert_called_once()
    assert mock_downgrade.call_args[0][1] == "-1"


def test_db_downgrade_accepts_explicit_revision(mocker: MockerFixture) -> None:
    """An explicit target is forwarded to Alembic instead of the default -1."""
    mock_downgrade = mocker.patch("styrmin_backend.cli.db.alembic_command.downgrade")
    mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    with pytest.raises(SystemExit) as exc_info:
        db_app(["downgrade", "base"])

    assert exc_info.value.code == 0
    mock_downgrade.assert_called_once()
    assert mock_downgrade.call_args[0][1] == "base"


def test_db_downgrade_accepts_revision_as_option(mocker: MockerFixture) -> None:
    """The target is also settable as a named option."""
    mock_downgrade = mocker.patch("styrmin_backend.cli.db.alembic_command.downgrade")
    mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    with pytest.raises(SystemExit) as exc_info:
        db_app(["downgrade", "--revision", "d0e1f2a3b4c5"])

    assert exc_info.value.code == 0
    mock_downgrade.assert_called_once()
    assert mock_downgrade.call_args[0][1] == "d0e1f2a3b4c5"


def test_db_downgrade_hints_on_ambiguous_walk(
    capsys: pytest.CaptureFixture[str], mocker: MockerFixture
) -> None:
    """A relative walk across a merge revision explains how to recover."""
    mock_downgrade = mocker.patch("styrmin_backend.cli.db.alembic_command.downgrade")
    mock_downgrade.side_effect = CommandError("Ambiguous walk")
    mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    with pytest.raises(SystemExit) as exc_info:
        db_app(["downgrade"])

    assert exc_info.value.code == 1
    output = capsys.readouterr().out
    assert "Ambiguous walk" in output
    assert "merge revision" in output
    assert "styrmin db downgrade base" in output


def test_db_downgrade_handles_error(
    capsys: pytest.CaptureFixture[str], mocker: MockerFixture
) -> None:
    """Test that db downgrade returns exit code 1 on error."""
    mock_downgrade = mocker.patch("styrmin_backend.cli.db.alembic_command.downgrade")
    mock_downgrade.side_effect = Exception("Downgrade failed")
    mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    with pytest.raises(SystemExit) as exc_info:
        db_app(["downgrade"])

    assert exc_info.value.code == 1
    output = capsys.readouterr().out
    assert "Downgrade failed" in output


def test_db_status_calls_alembic_current(mocker: MockerFixture) -> None:
    """Test that db status calls alembic current."""
    mock_current = mocker.patch("styrmin_backend.cli.db.alembic_command.current")
    mock_config = mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    with pytest.raises(SystemExit) as exc_info:
        db_app(["status"])

    assert exc_info.value.code == 0
    mock_config.SETTINGS.initialize.assert_called_once_with()
    mock_current.assert_called_once()


def test_db_status_handles_error(
    capsys: pytest.CaptureFixture[str], mocker: MockerFixture
) -> None:
    """Test that db status returns exit code 1 on error."""
    mock_current = mocker.patch("styrmin_backend.cli.db.alembic_command.current")
    mock_current.side_effect = Exception("Status check failed")
    mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    with pytest.raises(SystemExit) as exc_info:
        db_app(["status"])

    assert exc_info.value.code == 1
    output = capsys.readouterr().out
    assert "Failed to get migration status" in output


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


def test_db_stamp_help_says_it_records_without_migrating_and_when_the_server_does_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        db_app(["stamp", "--help"])

    assert exc_info.value.code == 0
    # Rich wraps the description at the terminal width.
    help_text = " ".join(capsys.readouterr().out.split())
    assert (
        "Record REVISION as the database's revision, without running migrations."
    ) in help_text
    assert (
        "When it starts on a database that an older Styrmin built without recording a "
        "revision, the server records the revision by itself"
    ) in help_text


def test_db_stamp_with_config_file(mocker: MockerFixture) -> None:
    mock_stamp = mocker.patch("styrmin_backend.cli.db.alembic_command.stamp")
    mock_config = mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    config_path = "/path/to/config.toml"
    with pytest.raises(SystemExit) as exc_info:
        db_app(["stamp", V0_2_6_REVISION, "--config-file", config_path])

    assert exc_info.value.code == 0
    mock_config.SETTINGS.initialize.assert_called_once_with(config_path)
    assert mock_stamp.call_args.args[1] == V0_2_6_REVISION


def test_db_stamp_handles_error(
    capsys: pytest.CaptureFixture[str], mocker: MockerFixture
) -> None:
    """Test that db stamp returns exit code 1 on error."""
    mock_stamp = mocker.patch("styrmin_backend.cli.db.alembic_command.stamp")
    mock_stamp.side_effect = Exception("Stamp failed")
    mocker.patch("styrmin_backend.cli.db.config")
    mocker.patch("styrmin_backend.cli.db._get_alembic_config")

    with pytest.raises(SystemExit) as exc_info:
        db_app(["stamp", V0_2_6_REVISION])

    assert exc_info.value.code == 1
    output = capsys.readouterr().out
    assert "Failed to stamp database" in output
