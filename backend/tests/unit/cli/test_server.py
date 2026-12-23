"""Tests for the server management commands."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_mock import MockerFixture

from styrmin_backend.cli.server import server_app
from styrmin_backend.db.migrate import (
    DatabaseMigrationError,
)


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
