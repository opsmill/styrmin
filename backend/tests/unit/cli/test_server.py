"""Tests for the server management commands."""

import asyncio
import os
import signal
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from prefect.settings import get_current_settings
from prefect.testing.utilities import prefect_test_harness
from pytest_mock import MockerFixture
from styrmin_sdk import StyrminClient

from styrmin_backend.cli.server import server_app
from styrmin_backend.db.migrate import (
    MIGRATIONS_DIR,
    DatabaseBehindError,
    DatabaseMigrationError,
)
from tests.unit.db import migration_states
from tests.unit.db.migration_states import (
    EXTRA_REVISION,
    FAILING_REVISION_SOURCE,
    FAILURE_TEXT,
    UNKNOWN_REVISION,
    head,
    head_parents,
    schema_snapshot,
)

#: Seeded as the admin's password by the server that the subprocess test starts.
ADMIN_PASSWORD = "migrate-then-serve"

#: Starts the server with the script directory given as first argument. The second argument
#: is ``uvicorn``, to run the application in one uvicorn process, or the arguments of the
#: ``styrmin`` command.
START_WITH_SCRIPT_DIRECTORY = """
import sys
from pathlib import Path

import uvicorn

from styrmin_backend.cli import app as styrmin
from styrmin_backend.db import migrate
from styrmin_backend.server.app import app

migrate.MIGRATIONS_DIR = Path(sys.argv[1])
if sys.argv[2] == "uvicorn":
    uvicorn.run(app, host="127.0.0.1", port=0)
else:
    styrmin(sys.argv[2:])
"""

#: A start that fails must exit within this time, not restart its processes without end.
START_FAILURE_TIMEOUT = 60

#: The telemetry line of a server started with ``_server_env()`` (spec 020, FR-010).
TELEMETRY_LINE = "Telemetry is off (STYRMIN_TELEMETRY_ENABLED=false)."


@pytest.fixture(autouse=True)
def configure_logging(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("styrmin_backend.cli.server.configure_logging")


@pytest.fixture(autouse=True)
def log_startup_message(mocker: MockerFixture) -> MagicMock:
    """The telemetry line, logged once per process; the subprocess tests log the real one."""
    return mocker.patch("styrmin_backend.cli.server.log_startup_message")


@pytest.fixture(autouse=True)
def migrate_database(mocker: MockerFixture) -> AsyncMock:
    """The database step before uvicorn; the subprocess test runs the real one."""
    return mocker.patch(
        "styrmin_backend.cli.server.migrate_database", new_callable=AsyncMock
    )


def test_server_start_help_shows_options(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that server start --help shows all expected options."""
    with pytest.raises(SystemExit) as exc_info:
        server_app(["start", "--help"])

    assert exc_info.value.code == 0
    output = capsys.readouterr().out

    # Verify all options are documented
    assert "--host" in output
    assert "--port" in output
    assert "--workers" in output
    assert "--reload" in output
    assert "--config" in output


def test_server_start_accepts_host_option(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that server start accepts --host option."""
    with pytest.raises(SystemExit) as exc_info:
        server_app(["start", "--help"])

    assert exc_info.value.code == 0
    assert "--host" in capsys.readouterr().out


def test_server_start_accepts_port_option(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that server start accepts --port option."""
    with pytest.raises(SystemExit) as exc_info:
        server_app(["start", "--help"])

    assert exc_info.value.code == 0
    assert "--port" in capsys.readouterr().out


def test_server_start_invokes_uvicorn_with_defaults(mocker: MockerFixture) -> None:
    """Test that server start invokes uvicorn with default parameters."""
    mock_uvicorn = mocker.patch("styrmin_backend.cli.server.uvicorn")
    mock_config = mocker.patch("styrmin_backend.cli.server.config")

    with pytest.raises(SystemExit) as exc_info:
        server_app(["start"])

    assert exc_info.value.code == 0
    mock_config.SETTINGS.initialize.assert_called_once_with()
    mock_uvicorn.run.assert_called_once_with(
        "styrmin_backend.server.app:app",
        host="",
        port=8000,
        workers=1,
        reload=False,
    )


def test_server_start_invokes_uvicorn_with_custom_options(
    mocker: MockerFixture,
) -> None:
    """Test that server start passes custom options to uvicorn."""
    mock_uvicorn = mocker.patch("styrmin_backend.cli.server.uvicorn")
    mocker.patch("styrmin_backend.cli.server.config")

    with pytest.raises(SystemExit) as exc_info:
        server_app(["start", "--host", "127.0.0.1", "--port", "9000", "--workers", "4"])

    assert exc_info.value.code == 0
    mock_uvicorn.run.assert_called_once_with(
        "styrmin_backend.server.app:app",
        host="127.0.0.1",
        port=9000,
        workers=4,
        reload=False,
    )


def test_server_start_with_reload_uses_single_worker(mocker: MockerFixture) -> None:
    """Test that server start with --reload uses 1 worker regardless of --workers."""
    mock_uvicorn = mocker.patch("styrmin_backend.cli.server.uvicorn")
    mocker.patch("styrmin_backend.cli.server.config")

    with pytest.raises(SystemExit) as exc_info:
        server_app(["start", "--reload", "--workers", "4"])

    assert exc_info.value.code == 0
    mock_uvicorn.run.assert_called_once_with(
        "styrmin_backend.server.app:app",
        host="",
        port=8000,
        workers=1,  # Should be 1 when reload is enabled
        reload=True,
    )


def test_server_start_with_config_file(mocker: MockerFixture) -> None:
    """Test that server start loads config from specified file."""
    mocker.patch("styrmin_backend.cli.server.uvicorn")
    mock_config = mocker.patch("styrmin_backend.cli.server.config")

    config_path = "/path/to/config.toml"
    with pytest.raises(SystemExit) as exc_info:
        server_app(["start", "--config-file", config_path])

    assert exc_info.value.code == 0
    mock_config.SETTINGS.initialize.assert_called_once_with(config_path)


def test_server_start_logs_the_telemetry_line_then_migrates_before_uvicorn_starts(
    mocker: MockerFixture,
    configure_logging: MagicMock,
    log_startup_message: MagicMock,
    migrate_database: AsyncMock,
) -> None:
    """The telemetry line comes before the database wait, which ``migrate_database()`` runs."""
    events: list[str] = []
    mock_config = mocker.patch("styrmin_backend.cli.server.config")
    mock_config.SETTINGS.log_level = "DEBUG"
    mock_config.SETTINGS.database.db_migrate_on_start = False
    configure_logging.side_effect = lambda level: events.append(f"logging {level}")
    log_startup_message.side_effect = lambda settings: events.append(
        f"telemetry {settings is mock_config.SETTINGS.telemetry}"
    )
    migrate_database.side_effect = lambda *, apply: events.append(f"migrate {apply}")
    mock_uvicorn = mocker.patch("styrmin_backend.cli.server.uvicorn")
    mock_uvicorn.run.side_effect = lambda *_args, **_kwargs: events.append("uvicorn")

    with pytest.raises(SystemExit) as exc_info:
        server_app(["start"])

    assert exc_info.value.code == 0
    assert events == ["logging DEBUG", "telemetry True", "migrate False", "uvicorn"]


def test_server_start_prints_the_migration_error_and_exits_1_before_uvicorn(
    capsys: pytest.CaptureFixture[str],
    mocker: MockerFixture,
    migrate_database: AsyncMock,
) -> None:
    migrate_database.side_effect = DatabaseMigrationError(
        "Revision bbbbbbbbbbbb failed"
    )
    mocker.patch("styrmin_backend.cli.server.config")
    mock_uvicorn = mocker.patch("styrmin_backend.cli.server.uvicorn")

    with pytest.raises(SystemExit) as exc_info:
        server_app(["start"])

    assert exc_info.value.code == 1
    assert "Revision bbbbbbbbbbbb failed" in capsys.readouterr().out
    mock_uvicorn.run.assert_not_called()


@pytest.fixture(scope="module")
def prefect_api_url() -> Iterator[str]:
    """A temporary Prefect server, for the Prefect set-up of the application start.

    One for the module, because it takes about 5 seconds to start.
    """
    with prefect_test_harness():
        url = get_current_settings().api.url
        assert url is not None
        yield url


def _server_env(tmp_path: Path, database_url: str) -> dict[str, str]:
    """This process's environment without Styrmin or Prefect settings, for a server subprocess.

    ``COLUMNS`` goes too, as in a pod: it sets the width at which Rich splits the lines.
    """
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("STYRMIN_", "PREFECT_")) and name != "COLUMNS"
    }
    return env | {
        "STYRMIN_DB_URL": database_url,
        "STYRMIN_TELEMETRY_ENABLED": "false",
        "PREFECT_HOME": str(tmp_path / "prefect"),
    }


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _wait_for_health(
    server: subprocess.Popen[bytes], url: str, log: Path, timeout: float = 120
) -> None:
    async with httpx.AsyncClient() as client:
        for _ in range(int(timeout * 2)):
            assert server.poll() is None, f"The server exited:\n{log.read_text()}"
            try:
                if (await client.get(url)).status_code == httpx.codes.OK:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.5)
    pytest.fail(f"{url} did not answer within {timeout} seconds:\n{log.read_text()}")


async def _start_and_log_in(
    tmp_path: Path, database_url: str, prefect_api_url: str
) -> tuple[str, str]:
    """Run ``styrmin server start`` until ``/health`` answers, then log in as the admin.

    Returns the name of the user logged in and the server log.
    """
    port = _free_port()
    env = _server_env(tmp_path, database_url) | {
        "STYRMIN_ADMIN_PASSWORD": ADMIN_PASSWORD,
        "PREFECT_API_URL": prefect_api_url,
    }
    styrmin = Path(sys.executable).with_name("styrmin")
    log = tmp_path / "server.log"
    with log.open("wb") as output:
        server = subprocess.Popen(  # noqa: S603 - fixed arguments
            [styrmin, "server", "start", "--host", "127.0.0.1", "--port", str(port)],
            cwd=tmp_path,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        await _wait_for_health(server, f"http://127.0.0.1:{port}/health", log)
        async with StyrminClient(server_address=f"http://127.0.0.1:{port}") as client:
            login = await client.auth.login("admin", ADMIN_PASSWORD)
    finally:
        server.terminate()
        server.wait(timeout=30)
    return login.user.username, log.read_text()


async def test_server_start_migrates_then_serves_requests_in_one_process(
    postgres_url: str, prefect_api_url: str, tmp_path: Path
) -> None:
    """The pre-start step's event loop is closed when uvicorn serves from the same process.

    If a connection of that loop reached uvicorn's loop, the application start or the login
    would fail on it (critique E1).
    """
    await migration_states.behind(postgres_url)

    username, server_log = await _start_and_log_in(
        tmp_path, postgres_url, prefect_api_url
    )

    assert username == "admin"
    assert (await schema_snapshot(postgres_url)).recorded == (head(),)
    # The pre-start step applied the revision; the application start found nothing to apply.
    assert server_log.count(f"Applied database revision {head()}") == 1
    # uvicorn runs the application start in the process that logged the line before the migration.
    assert server_log.count(TELEMETRY_LINE) == 1, server_log
    assert (
        f"The database is at revision {head()}, the latest: nothing to apply"
        in server_log
    )


async def test_server_start_serves_requests_on_a_database_at_an_unknown_revision(
    prefect_api_url: str, tmp_path: Path
) -> None:
    """The database of a newer release, after ``helm rollback`` to this one (FR-008)."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'styrmin.db'}"
    await migration_states.unknown_revision(database_url)
    before = await schema_snapshot(database_url)

    username, server_log = await _start_and_log_in(
        tmp_path, database_url, prefect_api_url
    )

    assert username == "admin"
    warning = (
        f"The database is at revision {UNKNOWN_REVISION}, unknown to this version of "
        "Styrmin; a rollback of one release is supported; nothing applied. To bring the "
        f"schema back to this version, run `styrmin db downgrade {head()}` with the image "
        "of the newer release"
    )
    assert any(
        "WARNING" in line and warning in line for line in server_log.splitlines()
    ), server_log
    assert await schema_snapshot(database_url) == before


def _start_until_exit(
    tmp_path: Path, env: dict[str, str], script_location: Path, arguments: list[str]
) -> tuple[int, str]:
    """Run ``START_WITH_SCRIPT_DIRECTORY``; return its exit code and its output."""
    start = tmp_path / "start_with_script_directory.py"
    start.write_text(START_WITH_SCRIPT_DIRECTORY)
    server = subprocess.Popen(  # noqa: S603 - fixed arguments
        [sys.executable, start, script_location, *arguments],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        output, _ = server.communicate(timeout=START_FAILURE_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(server.pid, signal.SIGKILL)
        output, _ = server.communicate()
        pytest.fail(
            f"The start did not exit within {START_FAILURE_TIMEOUT} seconds:\n"
            f"{output.decode()}"
        )
    return server.returncode, output.decode()


#: The two ways to start the server, and the exit code of each when the database step fails.
FAILED_START = pytest.mark.parametrize(
    ("arguments", "exit_code"),
    [
        (["uvicorn"], 3),
        (
            ["server", "start", "--host", "127.0.0.1", "--port", "0", "--workers", "2"],
            1,
        ),
    ],
    ids=["uvicorn_one_process", "styrmin_server_start_two_workers"],
)


@FAILED_START
async def test_server_start_exits_when_a_revision_fails(
    tmp_path: Path, arguments: list[str], exit_code: int
) -> None:
    """With ``--workers 2``, a failure inside the processes would make uvicorn restart them
    without end; the step before uvicorn makes the command exit instead (research R1).
    """
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'styrmin.db'}"
    await migration_states.up_to_date(database_url)
    script_location = migration_states.script_copy(tmp_path, FAILING_REVISION_SOURCE)

    returncode, log = _start_until_exit(
        tmp_path, _server_env(tmp_path, database_url), script_location, arguments
    )

    assert returncode == exit_code, log
    failure = (
        f"Revision {EXTRA_REVISION} failed: RuntimeError: {FAILURE_TEXT}; "
        f"the database was left at {head()}. Fix the cause of the error, then restart the "
        "server or run `styrmin db migrate`, or go back to the previous release with "
        "`helm rollback`. During a `helm upgrade`, the pod of the previous release keeps "
        "serving requests."
    )
    assert failure in log
    assert "Uvicorn running on" not in log
    # Logged before the database step, so also when that step fails (spec 020, FR-010).
    assert log.count(TELEMETRY_LINE) == 1, log
    assert log.index(TELEMETRY_LINE) < log.index(failure)


@FAILED_START
async def test_server_start_with_migration_off_exits_on_a_database_behind(
    tmp_path: Path, arguments: list[str], exit_code: int
) -> None:
    """``STYRMIN_DB_MIGRATE_ON_START=false`` reaches the database step of each start (FR-011)."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'styrmin.db'}"
    await migration_states.behind(database_url)
    before = await schema_snapshot(database_url)
    env = _server_env(tmp_path, database_url) | {"STYRMIN_DB_MIGRATE_ON_START": "false"}

    returncode, log = _start_until_exit(tmp_path, env, MIGRATIONS_DIR, arguments)

    assert returncode == exit_code, log
    recorded = ", ".join(sorted(head_parents()))
    assert str(DatabaseBehindError(recorded, head())) in log
    assert "Uvicorn running on" not in log
    assert await schema_snapshot(database_url) == before
