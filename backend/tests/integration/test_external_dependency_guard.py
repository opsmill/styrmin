"""The guard that keeps the unit tests free of external dependencies."""

import socket
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable

import pytest

from tests.helpers.external_dependencies import (
    ExternalDependencyError,
    refuse_external_dependencies,
)


def _open_database() -> None:
    sqlite3.connect(":memory:").close()


def _open_connection() -> None:
    with socket.socket() as client:
        client.connect(("127.0.0.1", 9))


def _start_process() -> None:
    subprocess.run([sys.executable, "-c", ""], check=True)


USES = pytest.mark.parametrize(
    ("use", "message"),
    [
        (_open_database, "opened the SQLite database ':memory:'"),
        (_open_connection, r"opened a network connection to \('127.0.0.1', 9\)"),
        (_start_process, "started the process"),
    ],
    ids=["database", "network", "process"],
)


@USES
def test_an_external_dependency_is_refused(
    use: Callable[[], None], message: str
) -> None:
    with (
        pytest.raises(ExternalDependencyError, match=message),
        refuse_external_dependencies(),
    ):
        use()


@USES
def test_a_refusal_that_the_code_catches_is_raised_at_the_end(
    use: Callable[[], None], message: str
) -> None:
    def use_and_ignore_errors() -> None:
        try:
            use()
        except Exception:  # noqa: BLE001, S110 - as a best-effort sender does
            pass

    with (
        pytest.raises(ExternalDependencyError, match=message),
        refuse_external_dependencies(),
    ):
        use_and_ignore_errors()


def test_a_thread_that_ran_before_is_ignored() -> None:
    start, errors = threading.Event(), []

    def work() -> None:
        start.wait(timeout=10)
        try:
            _open_database()
        except ExternalDependencyError as error:
            errors.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    with refuse_external_dependencies():
        start.set()
        thread.join(timeout=10)

    assert errors == []


def test_external_dependencies_work_again_after_the_block() -> None:
    with refuse_external_dependencies():
        pass

    _open_database()
