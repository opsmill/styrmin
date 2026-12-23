"""The daily telemetry flow with the real sender and an HTTP server of the test (spec 020, FR-003)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from styrmin_backend.services.telemetry import sender
from tests.helpers.http_sink import refused_url, serve_sink
from tests.unit.workflows.test_telemetry_flow import (
    REPORT_DATA,
    _log_methods,
    _run_flow,
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "STYRMIN_TELEMETRY_ENABLED",
        "STYRMIN_TELEMETRY_ENDPOINT",
        "STYRMIN_TELEMETRY",
        "DO_NOT_TRACK",
    ):
        monkeypatch.delenv(name, raising=False)


async def test_on_setting_sends_one_request_with_the_real_sender(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with serve_sink() as sink:
        monkeypatch.setenv("STYRMIN_TELEMETRY_ENDPOINT", sink.url)

        run = await _run_flow(
            scheduled_start_time=datetime.now(UTC),
            send_report=AsyncMock(wraps=sender.send_report),
        )

    assert run.result is True
    assert len(sink.requests) == 1
    run.logger.info.assert_called_once_with("Telemetry report sent to %s", sink.url)


async def test_refused_endpoint_with_the_real_sender_returns_false_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with refused_url() as url:
        monkeypatch.setenv("STYRMIN_TELEMETRY_ENDPOINT", url)

        run = await _run_flow(
            scheduled_start_time=datetime.now(UTC),
            send_report=AsyncMock(wraps=sender.send_report),
        )

    assert run.result is False
    run.send_report.assert_awaited_once_with(REPORT_DATA, url, run.logger)
    assert _log_methods(run.logger) == ["info"]
    assert run.logger.info.call_args.args[:2] == (
        "Telemetry report not sent to %s: %s",
        url,
    )
