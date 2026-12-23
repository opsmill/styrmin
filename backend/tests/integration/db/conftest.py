"""Database fixtures for the tests of ``migrate_database()`` and its helpers (spec 034)."""

from pathlib import Path

import pytest

from styrmin_backend import config


@pytest.fixture(params=["postgresql", "sqlite"])
def database_url(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> str:
    """URL of a new, empty database, which ``get_database_url()`` returns during the test.

    A test module that defines its own ``database_url`` fixture overrides this one.
    """
    if request.param == "postgresql":
        url = request.getfixturevalue("postgres_url")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'styrmin.db'}"
    monkeypatch.setattr(config.SETTINGS.database, "db_url", url)
    return url
