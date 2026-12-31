"""The run that executes in the current asyncio task, for code that has no ``ctx`` argument."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from stafett import RunContext

#: Field of the run context that holds the deployment a run acts on.
DEPLOYMENT_CONTEXT = "deployment_id"
#: Start of the Stafett resource of the runs that act on a deployment.
RESOURCE_PREFIX = "deployment:"

_current: ContextVar[RunContext[Any] | None] = ContextVar(
    "styrmin_current_run", default=None
)

_LEVELS = {
    logging.DEBUG: "debug",
    logging.INFO: "info",
    logging.WARNING: "warning",
    logging.ERROR: "error",
    logging.CRITICAL: "error",
}


@contextmanager
def executing(ctx: RunContext[Any]) -> Iterator[None]:
    """Make ``ctx`` the current run inside the block."""
    token = _current.set(ctx)
    try:
        yield
    finally:
        _current.reset(token)


def current_run() -> RunContext[Any] | None:
    """The run that executes now, or ``None`` outside a run."""
    return _current.get()


def deployment_resource(deployment_id: UUID | str) -> str:
    """The Stafett resource of the runs that act on a deployment."""
    return f"{RESOURCE_PREFIX}{deployment_id}"


class _RunLogHandler(logging.Handler):
    """Adds the log lines of a workflow to the logs of its run."""

    def emit(self, record: logging.LogRecord) -> None:
        ctx = _current.get()
        if ctx is None:
            return
        try:
            ctx.log(record.getMessage(), _LEVELS.get(record.levelno, "info"))
        except Exception:  # noqa: BLE001 - a log line never fails the work
            self.handleError(record)


_logger = logging.getLogger("styrmin_backend.run")
_logger.addHandler(_RunLogHandler(logging.INFO))


def get_run_logger() -> logging.Logger:
    """The logger of the workflows. Its lines go to the server's log and to the run's log.

    Do not log secrets: the run's log is stored as plain text.
    """
    return _logger
