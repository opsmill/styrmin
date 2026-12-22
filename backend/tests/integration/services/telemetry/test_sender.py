"""The telemetry sender against an HTTP server of the test (spec 020, FR-007, research D3, D8)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
from styrminctl.telemetry import envelope as styrminctl_envelope

from styrmin_backend.services.telemetry import sender
from styrmin_backend.services.telemetry.sender import (
    send_report,
)
from tests.helpers.http_sink import Sink, refused_url, serve_sink
from tests.unit.services.telemetry.test_sender import (
    FAILURE_TIME_LIMIT_SECONDS,
    FIXED_DATA,
    _log_methods,
    _timed_send,
)


@pytest.fixture
def sink() -> Iterator[Sink]:
    with serve_sink() as running:
        yield running


async def test_send_report_posts_the_envelope_and_returns_true_on_200(
    sink: Sink,
) -> None:
    logger = MagicMock()

    assert await send_report(FIXED_DATA, sink.url, logger) is True

    (request,) = sink.requests
    assert request.method == "POST"
    assert request.path == "/report"
    assert request.content_type == "application/json"
    body = json.loads(request.body)
    assert list(body) == ["data", "checksum", "kind", "payload_format"]
    assert body["kind"] == "styrmin"
    assert body["payload_format"] == "1.0"
    assert body["data"] == FIXED_DATA
    assert body["checksum"] == styrminctl_envelope.checksum(body["data"])
    logger.info.assert_called_once_with("Telemetry report sent to %s", sink.url)


async def test_send_report_returns_false_when_the_connection_is_refused() -> None:
    logger = MagicMock()

    with refused_url() as url:
        sent, elapsed = await _timed_send(url, logger)

    assert sent is False
    assert elapsed < FAILURE_TIME_LIMIT_SECONDS
    assert _log_methods(logger) == ["info"]


@pytest.mark.parametrize("status", [404, 503])
async def test_send_report_returns_false_on_an_error_status(status: int) -> None:
    logger = MagicMock()

    with serve_sink(status) as error_sink:
        sent, elapsed = await _timed_send(error_sink.url, logger)

    assert sent is False
    assert elapsed < FAILURE_TIME_LIMIT_SECONDS
    assert len(error_sink.requests) == 1
    assert _log_methods(logger) == ["info"]
    assert status in logger.info.call_args.args


async def test_send_report_stops_when_the_endpoint_never_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sender, "SEND_TIMEOUT_SECONDS", 1)
    logger = MagicMock()

    with serve_sink(answer=False) as silent_sink:
        sent, elapsed = await _timed_send(silent_sink.url, logger)

    assert sent is False
    assert 0.9 <= elapsed < FAILURE_TIME_LIMIT_SECONDS
    assert len(silent_sink.requests) == 1
    assert _log_methods(logger) == ["info"]
