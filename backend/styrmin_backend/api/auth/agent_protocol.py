"""Agent protocol version check (research R12).

Every request that ``styrmin-agent`` makes carries the header
``X-Styrmin-Agent-Protocol``. The check runs where the caller is resolved,
in the FastAPI dependencies that build the GraphQL context and that
authenticate the REST context route, so it covers every GraphQL field and
REST route the agent calls. A missing or different value raises
:class:`AgentProtocolMismatchError`, which the app turns into HTTP 426.
Requests from any other user are not checked.
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import Request
from fastapi.responses import JSONResponse

from styrmin_backend.db.models import User
from styrmin_backend.domain.agent_operations import (
    AGENT_PROTOCOL_HEADER,
    AGENT_PROTOCOL_VERSION,
)
from styrmin_backend.services.auth.bootstrap import AGENT_SERVICE_ACCOUNT
from styrmin_backend.services.exceptions import AgentProtocolMismatchError

__all__ = [
    "AGENT_PROTOCOL_HEADER",
    "AGENT_PROTOCOL_VERSION",
    "agent_protocol_mismatch_handler",
    "check_agent_protocol",
]


def check_agent_protocol(headers: Mapping[str, str], user: User | None) -> None:
    """Raise when ``user`` is ``styrmin-agent`` and the protocol header is wrong."""
    if user is None or user.username != AGENT_SERVICE_ACCOUNT:
        return
    received = headers.get(AGENT_PROTOCOL_HEADER)
    if received != AGENT_PROTOCOL_VERSION:
        raise AgentProtocolMismatchError(
            expected=AGENT_PROTOCOL_VERSION, received=received
        )


async def agent_protocol_mismatch_handler(
    request: Request,  # noqa: ARG001
    exc: AgentProtocolMismatchError,
) -> JSONResponse:
    """Answer HTTP 426 in a shape both GraphQL and REST clients can read."""
    extensions = {"code": exc.error_code, **exc.error_metadata}
    return JSONResponse(
        status_code=426,
        content={
            "detail": str(exc),
            "errors": [{"message": str(exc), "extensions": extensions}],
        },
    )
