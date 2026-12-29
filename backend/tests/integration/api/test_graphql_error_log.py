"""Database-backed integration tests for GraphQL error logging (#573)."""

from __future__ import annotations

import logging

import pytest
import strawberry
from sqlalchemy import text

from styrmin_backend.api.errors import StructuredErrorExtension
from styrmin_backend.api.logging.error_log import StyrminSchema
from styrmin_backend.db import utils as db_utils


@pytest.mark.asyncio
async def test_a_database_error_in_a_resolver_keeps_parameters_out_of_the_logs(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db_utils, "_async_engine", None)
    monkeypatch.setattr(
        db_utils, "get_database_url", lambda: "sqlite+aiosqlite:///:memory:"
    )
    engine = db_utils.get_async_engine()
    try:

        @strawberry.type
        class _Query:
            @strawberry.field
            async def fail_db(self) -> str:
                async with engine.connect() as conn:
                    await conn.execute(
                        text("INSERT INTO missing_table (payload) VALUES (:payload)"),
                        {"payload": '{"LICENSE": "SECRET-LICENSE"}'},
                    )
                return "ok"

        schema = StyrminSchema(query=_Query, extensions=[StructuredErrorExtension])
        caplog.set_level(logging.INFO)

        result = await schema.execute("{ failDb }")

        assert result.errors
        assert "SECRET-LICENSE" not in caplog.text
        assert "OperationalError" in caplog.text
        assert "hide_parameters=True" in caplog.text
        records = [r for r in caplog.records if r.name == "strawberry.execution"]
        assert len(records) == 1
        assert records[0].exc_info is not None
    finally:
        await engine.dispose()
        monkeypatch.setattr(db_utils, "_async_engine", None)
