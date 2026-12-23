"""Fail a unit test that uses a database, a network connection or another process."""

from collections.abc import Generator

import pytest

from tests.helpers.external_dependencies import refuse_external_dependencies


# Teardown is not guarded: the last test of a session also tears down the session's containers.
@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup() -> Generator[None]:
    with refuse_external_dependencies():
        return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call() -> Generator[None]:
    with refuse_external_dependencies():
        return (yield)
