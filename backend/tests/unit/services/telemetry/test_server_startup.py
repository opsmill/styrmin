"""Where the server startup logs the telemetry line and creates the install ID (spec 020, FR-010, FR-014)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI

from styrmin_backend.config import TelemetrySettings
from styrmin_backend.server import app as server_app
from styrmin_backend.services.telemetry import state

STEPS = (
    "wait_for_database",
    "migrate_database",
    "bootstrap_default_admin_from_settings",
    "ensure_agent_token_from_settings",
    "ensure_install_id",
    "initialize_utilities",
    "initialize_internal_drivers",
)

TELEMETRY_LINE = "info: Telemetry is off (STYRMIN_TELEMETRY_ENABLED=false)."


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    recorded: list[str] = []

    def record(name: str) -> AsyncMock:
        return AsyncMock(side_effect=lambda *_args, **_kwargs: recorded.append(name))

    config = MagicMock()
    config.SETTINGS.log_level = "INFO"
    config.SETTINGS.telemetry = TelemetrySettings(enabled=False)
    logger = MagicMock()
    logger.info.side_effect = lambda message: recorded.append(f"info: {message}")
    manager = MagicMock(initialize=record("prefect_manager.initialize"))

    monkeypatch.setattr(server_app, "config", config)
    monkeypatch.setattr(state, "logger", logger)
    # As in a new process: no telemetry line logged yet.
    monkeypatch.setattr(state, "_startup_message_logged", False)
    monkeypatch.setattr(server_app, "configure_logging", MagicMock())
    monkeypatch.setattr(server_app, "get_manager", lambda: manager)
    for step in STEPS:
        monkeypatch.setattr(server_app, step, record(step))
    return recorded


async def test_telemetry_line_comes_before_the_database_wait_and_the_id_after_the_schema(
    calls: list[str],
) -> None:
    await server_app.app_initialization(FastAPI())

    assert calls == [
        TELEMETRY_LINE,
        "wait_for_database",
        "migrate_database",
        "bootstrap_default_admin_from_settings",
        "ensure_agent_token_from_settings",
        "ensure_install_id",
        "prefect_manager.initialize",
        "initialize_utilities",
        "initialize_internal_drivers",
    ]


async def test_app_start_does_not_log_the_telemetry_line_that_its_process_logged(
    calls: list[str],
) -> None:
    """``styrmin server start`` logs the line, then uvicorn runs the app start in its process."""
    state.log_startup_message(server_app.config.SETTINGS.telemetry)

    await server_app.app_initialization(FastAPI())

    assert calls.count(TELEMETRY_LINE) == 1
    assert calls[:2] == [TELEMETRY_LINE, "wait_for_database"]


@pytest.mark.usefixtures("calls")
@pytest.mark.parametrize("migrate_on_start", [True, False])
async def test_migrate_database_applies_revisions_as_the_setting_says(
    migrate_on_start: bool,
) -> None:
    server_app.config.SETTINGS.database.db_migrate_on_start = migrate_on_start

    await server_app.app_initialization(FastAPI())

    server_app.migrate_database.assert_awaited_once_with(apply=migrate_on_start)
