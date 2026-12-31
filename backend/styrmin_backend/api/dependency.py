from collections.abc import AsyncGenerator
from typing import Any

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import selectinload
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.api.auth.agent_protocol import check_agent_protocol
from styrmin_backend.db.models import Role
from styrmin_backend.db.models import Session as SessionModel
from styrmin_backend.db.models import User
from styrmin_backend.db.utils import get_session
from styrmin_backend.services.auth.bootstrap import AGENT_SERVICE_ACCOUNT
from styrmin_backend.services.auth.roles import effective_role
from styrmin_backend.services.auth.session import lookup_session, touch_session
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork

SESSION_COOKIE_NAME = "styrmin_session"


async def get_unit_of_work_dependency(
    session: AsyncSession = Depends(get_session),
) -> AsyncGenerator[SqlModelUnitOfWork, None]:
    """FastAPI dependency that provides a UnitOfWork via DI session."""
    uow = SqlModelUnitOfWork(session=session)
    async with uow:
        yield uow


def _extract_token(request: Request) -> str | None:
    """Bearer header takes precedence over the session cookie. See ADR-016."""
    auth_header = request.headers.get("authorization") or request.headers.get(
        "Authorization"
    )
    if auth_header:
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() == "bearer" and token:
            return token
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    return None


async def _resolve_current_user(
    request: Request, session: AsyncSession
) -> tuple[User | None, SessionModel | None]:
    """Returns ``(user, session_row)`` for the current request.

    ``session_row`` is exposed so resolvers like ``logout`` and
    ``changePassword`` can target the calling session specifically.
    """
    token = _extract_token(request)
    if token is None:
        return None, None
    session_row = await lookup_session(session, token)
    if session_row is None:
        return None, None
    await touch_session(session, session_row)
    # Eager-load groups so RequiresRole(effective_role) and the User
    # serialiser can read the membership without an async lazy-load.
    #
    # Inactive users return ``(None, None)``: a stale session whose user
    # was deactivated mid-window must not surface a current_user, or the
    # ``RequiresRole`` gate will read ``effective_role`` off the inactive
    # row and let a deactivated principal keep operating until their
    # session row is reaped. The session-delete in ``update_user`` is the
    # primary defence; this filter is the belt-and-suspenders read-side
    # guard that closes the race window.
    result = await session.exec(
        select(User)
        .where(User.id == session_row.user_id)
        .where(User.active.is_(True))  # type: ignore[union-attr]
        .options(selectinload(User.groups))  # type: ignore[arg-type]
    )
    user = result.first()
    if user is None:
        return None, None
    return user, session_row


async def get_context(
    request: Request,
    response: Response,
    uow: SqlModelUnitOfWork = Depends(get_unit_of_work_dependency),
) -> dict[str, Any]:
    current_user, current_session = await _resolve_current_user(request, uow.session)
    check_agent_protocol(request.headers, current_user)
    return {
        "uow": uow,
        "request": request,
        "response": response,
        "current_user": current_user,
        "current_session": current_session,
    }


async def require_agent_or_read_write(
    request: Request,
    uow: SqlModelUnitOfWork = Depends(get_unit_of_work_dependency),
) -> User:
    """Authenticate a REST route that the agent and READ_WRITE users call (research R11).

    401 without a valid session; 403 unless the caller is ``styrmin-agent``
    or has at least READ_WRITE. The agent must also send the protocol header.
    """
    user, _session_row = await _resolve_current_user(request, uow.session)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    check_agent_protocol(request.headers, user)
    if user.username == AGENT_SERVICE_ACCOUNT:
        return user
    if effective_role(user) >= Role.READ_WRITE:
        return user
    raise HTTPException(status_code=403, detail="Insufficient permissions")
