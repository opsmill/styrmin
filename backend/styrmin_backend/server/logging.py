"""Loguru set-up of the server."""

from __future__ import annotations

import sys

from loguru import logger

from styrmin_backend.redaction import redact_loguru_record


def configure_logging(level: str) -> None:
    """Install the redaction patcher and replace every sink with one stderr sink at ``level``.

    A second call still leaves one sink, so a process that configured logging before the
    application start can run the application start in the same process. Loguru installs the
    patcher before it adds the sink, so sensitive fields never reach stderr, and ``diagnose``
    stays off so tracebacks never print local variable values.
    """
    logger.configure(
        handlers=[{"sink": sys.stderr, "level": level, "diagnose": False}],
        patcher=redact_loguru_record,
    )
