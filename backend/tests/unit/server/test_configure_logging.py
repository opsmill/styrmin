"""``configure_logging()`` runs twice in one process: once before uvicorn, once in the app start."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from styrmin_backend.redaction import REDACTED, redact_loguru_record
from styrmin_backend.server.logging import configure_logging

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def restore_loguru() -> Iterator[None]:
    """Give loguru back the state it has after importing ``styrmin_backend``.

    ``configure_logging()`` replaces every sink and installs ``redact_loguru_record``.
    Restoring the same patcher keeps the process-wide redaction active for later tests.
    """
    yield
    logger.configure(
        handlers=[{"sink": sys.stderr, "diagnose": False}],
        patcher=redact_loguru_record,
    )


def test_configure_logging_twice_adds_one_sink(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    configure_logging("INFO")

    logger.info("configured twice")

    assert capsys.readouterr().err.count("configured twice") == 1


def test_configure_logging_redacts_sensitive_fields_and_messages() -> None:
    configure_logging("INFO")
    captured: list[tuple[str, dict]] = []
    sink = logger.add(
        lambda message: captured.append(
            (message.record["message"], message.record["extra"])
        )
    )
    try:
        logger.bind(password="hunter2").info("login password=hunter2")
    finally:
        logger.remove(sink)

    assert captured == [(f"login password={REDACTED}", {"password": REDACTED})]
