"""The GraphQL logs of the server hold no secret of a request (#573).

Strawberry's default error log printed the request document around the error,
so a password written as a literal in a login mutation reached the server log
at ERROR. graphql-core's message for an invalid value repeats the value.
"""

from __future__ import annotations

import io
import logging
from typing import Iterator

import pytest
import strawberry
from graphql import GraphQLError
from loguru import logger
from sqlalchemy import text
from strawberry.extensions import SchemaExtension

from styrmin_backend.api import init_graphql_router
from styrmin_backend.api.errors import StructuredErrorExtension
from styrmin_backend.api.logging.error_log import StyrminSchema
from styrmin_backend.db import utils as db_utils
from styrmin_backend.services.exceptions import InvalidCredentialsError

LITERAL = "FAKE573-literal-4444"


@strawberry.input
class _EnvEntry:
    name: str
    value: str


async def _execute(document: str) -> list:
    schema = init_graphql_router().schema
    # No unit of work in the context: the login resolver raises, as a wrong
    # password makes it raise, with the literal still in the document.
    result = await schema.execute(document, context_value={})
    assert result.errors
    return result.errors


@pytest.mark.asyncio
async def test_an_unexpected_resolver_error_logs_its_path_and_type_not_the_document(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    await _execute(
        f'mutation Login {{ login(username: "nobody", password: "{LITERAL}") '
        "{ __typename } }"
    )

    records = [r for r in caplog.records if r.name == "strawberry.execution"]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert "operation Login, path login, error: KeyError" in records[0].getMessage()
    assert records[0].exc_info is not None
    assert LITERAL not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "document",
    [
        # Unknown field: the document is printed around the error.
        f'mutation {{ login(username: "nobody", password: "{LITERAL}") {{ nope }} }}',
        # A value of the wrong type: graphql-core's message repeats it.
        f'mutation {{ login(username: "nobody", password: {LITERAL.replace("-", "_")}) '
        "{ __typename } }",
    ],
    ids=["unknown-field", "invalid-value"],
)
async def test_an_invalid_request_logs_where_the_error_is_not_the_request(
    caplog: pytest.LogCaptureFixture, document: str
) -> None:
    caplog.set_level(logging.DEBUG)

    errors = await _execute(document)

    assert LITERAL not in caplog.text
    assert LITERAL.replace("-", "_") not in caplog.text
    assert "invalid request at line 1 column" in caplog.text
    # The client still receives graphql-core's message.
    assert errors[0].message


@pytest.mark.asyncio
async def test_an_invalid_variable_value_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    schema = init_graphql_router().schema

    result = await schema.execute(
        'mutation Login($p: String!) { login(username: "nobody", password: $p) '
        "{ __typename } }",
        variable_values={"p": 44714471},
        context_value={},
    )

    assert result.errors
    assert "44714471" in result.errors[0].message
    assert "44714471" not in caplog.text


@pytest.mark.asyncio
async def test_the_debug_request_log_masks_a_password_variable() -> None:
    schema = init_graphql_router().schema
    stream = io.StringIO()
    handler_id = logger.add(stream, level="DEBUG", format="{message}")
    try:
        await schema.execute(
            "mutation Login($u: String!, $p: String!) "
            "{ login(username: $u, password: $p) { __typename } }",
            variable_values={"u": "nobody", "p": "FAKE573-var-5555"},
            context_value={},
        )
    finally:
        logger.remove(handler_id)

    text = stream.getvalue()
    assert "'p': '***'" in text
    assert "FAKE573-var-5555" not in text


@pytest.mark.asyncio
async def test_an_operation_name_that_is_not_a_graphql_name_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The client chooses ``operationName``; a line break in it would start a
    # line of its own in the log.
    caplog.set_level(logging.DEBUG)
    schema = init_graphql_router().schema
    forged = "x\n09:00:00.000 | ERROR   | forged line"

    # A document that does not parse, so the error is logged before the
    # operation is looked up by its name.
    await schema.execute("query { nope", operation_name=forged, context_value={})

    assert "forged line" not in caplog.text
    assert "operation <invalid name>" in caplog.text


@pytest.mark.asyncio
async def test_a_server_fault_outside_a_resolver_logs_its_type_and_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _BrokenValidation(SchemaExtension):
        def on_validate(self) -> Iterator[None]:
            raise RuntimeError("server fault password=SECRET-FAULT")
            yield

    @strawberry.type
    class _Query:
        @strawberry.field
        def ok(self) -> str:
            return "ok"

    schema = StyrminSchema(query=_Query, extensions=[_BrokenValidation])
    caplog.set_level(logging.ERROR)

    result = await schema.execute("{ ok }")

    assert result.errors
    records = [r for r in caplog.records if r.name == "strawberry.execution"]
    assert len(records) == 1
    assert "RuntimeError" in records[0].getMessage()
    assert "invalid request" not in records[0].getMessage()
    assert records[0].exc_info is not None
    assert "SECRET-FAULT" not in caplog.text


@pytest.mark.asyncio
async def test_a_field_argument_coercion_error_does_not_log_the_document(
    caplog: pytest.LogCaptureFixture,
) -> None:
    @strawberry.type
    class _Query:
        @strawberry.field
        def set_env(self, deployment: str, env: list[_EnvEntry]) -> str:
            return deployment

    schema = StyrminSchema(query=_Query, extensions=[StructuredErrorExtension])
    caplog.set_level(logging.DEBUG)

    result = await schema.execute(
        f'query M($d: String = "a") {{ setEnv(deployment: $d, env: [{{name: "FOO", value: "{LITERAL}"}}]) }}',
        variable_values={"d": None},
    )

    assert result.errors
    records = [r for r in caplog.records if r.name == "strawberry.execution"]
    assert len(records) == 1
    assert records[0].exc_info is None
    assert "invalid request at line 1 column" in records[0].getMessage()
    assert LITERAL not in caplog.text


@pytest.mark.asyncio
async def test_a_field_argument_coercion_error_hides_a_secret_repeated_in_its_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    @strawberry.type
    class _Query:
        @strawberry.field
        def set_count(self, count: int) -> str:
            return str(count)

    schema = StyrminSchema(query=_Query, extensions=[StructuredErrorExtension])
    caplog.set_level(logging.DEBUG)

    result = await schema.execute(
        "query M($c: Int = 1) { setCount(count: $c) }",
        variable_values={"c": LITERAL},
    )

    assert result.errors
    assert LITERAL in result.errors[0].message
    assert LITERAL not in caplog.text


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


@pytest.mark.asyncio
async def test_a_service_error_and_coded_error_keep_their_messages_even_on_a_password_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    @strawberry.type
    class _Query:
        @strawberry.field
        def change_password(self) -> str:
            raise InvalidCredentialsError("Current password is wrong")

        @strawberry.field
        def protected(self) -> str:
            raise GraphQLError(
                "Authentication is required",
                extensions={"code": "UNAUTHENTICATED"},
            )

    schema = StyrminSchema(query=_Query, extensions=[StructuredErrorExtension])
    caplog.set_level(logging.ERROR)

    await schema.execute("{ changePassword }")
    await schema.execute("{ protected }")

    records = [r for r in caplog.records if r.name == "strawberry.execution"]
    assert len(records) == 2
    assert (
        "path changePassword, error: Current password is wrong"
        in records[0].getMessage()
    )
    assert (
        "path protected, error: Authentication is required" in records[1].getMessage()
    )
    assert records[1].exc_info is None
