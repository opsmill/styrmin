"""Log GraphQL errors without the request document (#573).

Strawberry's default ``Schema.process_errors`` logs ``str(error)``, which
prints the lines of the request document around the error. A request that
writes a password as a literal, such as
``mutation { login(username: "u", password: "...") }``, then puts the
password in the server log at ``ERROR``. graphql-core's messages for an
invalid request can also repeat a value of the request, such as
``String cannot represent a non string value: hunter2``.

:class:`StyrminSchema` logs one line per error on the same logger,
``strawberry.execution``, at the same level, with the traceback of any
non-``GraphQLError`` Python exception (whether raised by a resolver or a
schema extension). The line holds the operation name, the path, and the
message only for a ``ServiceError`` or a pre-coded error; unexpected Python
exceptions log their exception type only, and invalid requests log only
where the error is (only the client receives the message).
"""

from __future__ import annotations

import logging
import re

import strawberry
from graphql import GraphQLError
from strawberry.types import ExecutionContext

from styrmin_backend.services.exceptions import ServiceError

#: Strawberry's logger for these errors, kept so that existing log filters still match.
logger = logging.getLogger("strawberry.execution")


def _python_exception(error: GraphQLError) -> BaseException | None:
    """The Python exception behind ``error``, or ``None`` for a graphql-core error."""
    original = error.original_error
    if original is None or isinstance(original, GraphQLError):
        return None
    return original


def describe_error(error: GraphQLError) -> str:
    """A log-safe summary of ``error`` that holds no part of the request.

    A ``ServiceError`` and an error that Styrmin built with a code, such as
    ``UNAUTHENTICATED``, have a message that Styrmin wrote. Any other Python
    exception (from a resolver or an extension) logs its type only — the
    redacted traceback carries the details. An error from graphql-core
    (parsing, validation, variable or argument coercion) can repeat a value
    of the request, so the log says only where the error is.
    """
    original = _python_exception(error)
    if isinstance(original, ServiceError) or (error.extensions or {}).get("code"):
        return error.message
    if original is not None:
        return type(original).__name__
    where = ", ".join(
        f"line {location.line} column {location.column}"
        for location in error.locations or ()
    )
    return (
        f"invalid request at {where or 'an unknown place'}; "
        "only the client receives the message"
    )


# A GraphQL name, cut to a length that fits a log line.
_OPERATION_NAME = re.compile(r"[_A-Za-z][_0-9A-Za-z]{0,99}")


def _operation_name(execution_context: ExecutionContext | None) -> str:
    """The operation name, or a placeholder when it is missing or not a GraphQL name.

    The client sends the ``operationName`` of a request as any string, so a
    value that is not a GraphQL name, such as one with a line break, is not
    written to the log.
    """
    name = execution_context.operation_name if execution_context else None
    if not name:
        return "<anonymous>"
    return name if _OPERATION_NAME.fullmatch(name) else "<invalid name>"


class StyrminSchema(strawberry.Schema):
    """Strawberry schema whose error log holds no part of the request."""

    def process_errors(
        self,
        errors: list[GraphQLError],
        execution_context: ExecutionContext | None = None,
    ) -> None:
        operation = _operation_name(execution_context)
        for error in errors:
            path = ".".join(str(key) for key in error.path) if error.path else "-"
            logger.error(
                "GraphQL error in operation %s, path %s, error: %s",
                operation,
                path,
                describe_error(error),
                # The traceback of a GraphQLError prints the request document.
                exc_info=_python_exception(error),
            )
