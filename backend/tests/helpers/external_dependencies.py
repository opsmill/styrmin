"""Refuse databases, network connections and processes while a unit test runs.

The guard is a Python audit hook, so it sees these operations whichever library starts them:
``aiosqlite``, ``asyncpg``, ``httpx``, ``testcontainers``, Prefect and ``asyncio`` all reach one
of the audited calls.
"""

from __future__ import annotations

import sys
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

RULE = (
    "A unit test uses no database, no network connection and no other process. Use a fake, or "
    "move the test to backend/tests/integration/. See dev/knowledge/backend/testing.md."
)

#: Audit event -> description of the refused operation, built from the event's arguments.
_REFUSED: dict[str, Callable[[tuple[Any, ...]], str]] = {
    "sqlite3.connect": lambda args: f"opened the SQLite database {args[0]!r}",
    "socket.connect": lambda args: f"opened a network connection to {args[1]!r}",
    # The event also carries the environment, which can hold secrets.
    "subprocess.Popen": lambda args: f"started the process {args[1]!r}",
    "os.system": lambda args: f"started the process {args[0]!r}",
    "os.posix_spawn": lambda args: f"started the process {args[1]!r}",
}


#: ``platform.architecture()`` runs this, and Prefect calls it when its schedules are imported.
_PLATFORM_PROBE = ["file", "-b"]


class ExternalDependencyError(AssertionError):
    """A unit test used a database, a network connection or another process."""


class _Guard:
    def __init__(self) -> None:
        self.active = False
        self.installed = False
        self.uses: list[str] = []
        self.earlier_threads: frozenset[int] = frozenset()

    def audit(self, event: str, args: tuple[Any, ...]) -> None:
        if not self.active or event not in _REFUSED:
            return
        if threading.get_ident() in self.earlier_threads:
            return
        if event == "subprocess.Popen" and args[1][:2] == _PLATFORM_PROBE:
            return
        use = _REFUSED[event](args)
        self.uses.append(use)
        raise ExternalDependencyError(f"The test {use}. {RULE}")


_guard = _Guard()


def is_refusing() -> bool:
    return _guard.active


@contextmanager
def refuse_external_dependencies() -> Iterator[None]:
    """Raise ``ExternalDependencyError`` when the block uses an external dependency.

    The error is raised where the operation starts, and again at the end of the block when the
    code under test caught it. Threads that ran before the block are ignored: when the whole
    suite runs in one process, Prefect's threads outlive the tests that started them.
    """
    if not _guard.installed:
        sys.addaudithook(_guard.audit)  # Python cannot remove an audit hook.
        _guard.installed = True
    _guard.uses = []
    _guard.earlier_threads = frozenset(
        thread.ident
        for thread in threading.enumerate()
        if thread.ident is not None and thread is not threading.current_thread()
    )
    _guard.active = True
    try:
        yield
    finally:
        _guard.active = False
    if _guard.uses:
        raise ExternalDependencyError(f"The test {'; '.join(_guard.uses)}. {RULE}")
