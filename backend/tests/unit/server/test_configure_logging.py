"""``configure_logging()`` runs twice in one process: once before uvicorn, once in the app start."""

from __future__ import annotations

import logging
import sys
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from styrmin_backend.server.logging import (
    REDACTED,
    STANDARD_LOGGERS,
    configure_logging,
)

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def restore_loguru() -> Iterator[None]:
    """Give loguru back the state it has at import: one stderr sink, and no patcher at work.

    ``configure_logging()`` replaces every sink and installs the redaction patcher. Loguru has
    no public way to read the sinks and the patcher, so their state before the test cannot be
    saved; and ``configure(patcher=None)`` keeps the patcher, so a patcher that changes nothing
    replaces it.

    ``configure_logging()`` also changes the loggers in ``STANDARD_LOGGERS``, so
    their handlers, level and ``propagate`` are saved and restored. Without this, ``caplog``
    receives no records in the tests that run later in the same process.
    """
    standard = [logging.getLogger(name) for name in STANDARD_LOGGERS]
    saved = [(item, item.handlers[:], item.level, item.propagate) for item in standard]
    yield
    logger.configure(handlers=[{"sink": sys.stderr}], patcher=lambda _record: None)
    for item, handlers, level, propagate in saved:
        item.handlers = handlers
        item.setLevel(level)
        item.propagate = propagate


def test_configure_logging_twice_adds_one_sink(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    configure_logging("INFO")

    logger.info("configured twice")

    assert capsys.readouterr().err.count("configured twice") == 1


def test_configure_logging_redacts_sensitive_fields() -> None:
    configure_logging("INFO")
    extras: list[dict] = []
    sink = logger.add(lambda message: extras.append(message.record["extra"]))
    try:
        logger.bind(password="hunter2").info("login")
    finally:
        logger.remove(sink)

    assert extras == [{"password": REDACTED}]
