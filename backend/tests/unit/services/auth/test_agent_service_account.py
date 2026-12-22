"""The built-in ``styrmin-agent`` user and its token (research R2, R12).

The server makes ``STYRMIN_AGENT_TOKEN`` the only session of the agent user
at every start, so changing the token revokes the old one. No person can log
in as the agent user or give it a password, because ``IsAgentServiceAccount``
trusts the username. Every agent request must carry the protocol header.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.api.auth.agent_protocol import (
    AGENT_PROTOCOL_HEADER,
    AGENT_PROTOCOL_VERSION,
    check_agent_protocol,
)
from styrmin_backend.api.auth.permissions import IsAgentServiceAccount
from styrmin_backend.api.dependency import _resolve_current_user
from styrmin_backend.db.models import Role, Session as SessionModel, User
from styrmin_backend.services.auth.bootstrap import (
    AGENT_SERVICE_ACCOUNT,
    AGENT_TOKEN_LIFETIME,
    ensure_agent_service_account,
    ensure_agent_token,
)
from styrmin_backend.services.auth.login import authenticate
from styrmin_backend.services.auth.password import hash_password
from styrmin_backend.services.auth.password_change import change_password
from styrmin_backend.services.agent_operations.sweeper import (
    AGENT_SESSION_REFRESH_SECONDS,
    run_sweeper,
)
from styrmin_backend.services.auth.session import (
    IDLE_LIFETIME,
    create_session,
    hash_token,
    lookup_session,
)
from styrmin_backend.services.auth.users import (
    CreateUserData,
    create_user,
    reset_user_password,
)
from styrmin_backend.services.exceptions import (
    ActionsServiceAccountError,
    AgentProtocolMismatchError,
    InvalidCredentialsError,
)
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork

_PASSWORD = "known-password"
_TOKEN = "agent-token-for-tests-only"
_ROTATED_TOKEN = "rotated-agent-token-for-tests-only"


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as ses:
        yield ses
    await engine.dispose()


async def _agent_sessions(db_session: AsyncSession) -> list[SessionModel]:
    db_session.expire_all()
    result = await db_session.exec(
        select(SessionModel).join(User).where(User.username == AGENT_SERVICE_ACCOUNT)
    )
    return list(result.all())


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# Bootstrap


@pytest.mark.asyncio
async def test_bootstrap_is_idempotent(db_session: AsyncSession) -> None:
    first = await ensure_agent_service_account(db_session)
    second = await ensure_agent_service_account(db_session)

    assert first == second
    users = (
        await db_session.exec(
            select(User).where(User.username == AGENT_SERVICE_ACCOUNT)
        )
    ).all()
    assert len(users) == 1
    (user,) = users
    assert (user.role, user.password_hash, user.active) == (Role.READ_ONLY, "!", True)


@pytest.mark.asyncio
async def test_bootstrap_keeps_a_deactivated_agent_user(
    db_session: AsyncSession,
) -> None:
    user_id = await ensure_agent_service_account(db_session)
    user = await db_session.get(User, user_id)
    assert user is not None
    user.active = False
    db_session.add(user)
    await db_session.commit()

    await ensure_agent_token(db_session, _TOKEN)

    db_session.expire_all()
    user = await db_session.get(User, user_id)
    assert user is not None
    assert user.active is False


@pytest.mark.asyncio
async def test_the_token_becomes_one_session_of_365_days(
    db_session: AsyncSession,
) -> None:
    before = datetime.now(UTC)

    await ensure_agent_token(db_session, _TOKEN)
    await ensure_agent_token(db_session, _TOKEN)

    (row,) = await _agent_sessions(db_session)
    assert row.token_hash == hash_token(_TOKEN)
    assert _aware(row.expires_at) >= before + AGENT_TOKEN_LIFETIME


@pytest.mark.asyncio
async def test_a_restart_refreshes_the_expiry(db_session: AsyncSession) -> None:
    await ensure_agent_token(db_session, _TOKEN)
    (row,) = await _agent_sessions(db_session)
    row.expires_at = datetime.now(UTC) + timedelta(days=1)
    db_session.add(row)
    await db_session.commit()
    row_id = row.id

    await ensure_agent_token(db_session, _TOKEN)

    (row,) = await _agent_sessions(db_session)
    assert row.id == row_id
    assert _aware(row.expires_at) > datetime.now(UTC) + timedelta(days=364)


@pytest.mark.asyncio
async def test_rotation_deletes_the_old_session(db_session: AsyncSession) -> None:
    other = User(
        username="someone",
        password_hash=hash_password(_PASSWORD),
        display_name="Someone",
        active=True,
        role=Role.ADMIN,
    )
    db_session.add(other)
    await db_session.commit()
    other_session_id = (await create_session(db_session, other.id))[0].id
    await ensure_agent_token(db_session, _TOKEN)

    await ensure_agent_token(db_session, _ROTATED_TOKEN)

    sessions = await _agent_sessions(db_session)
    assert [row.token_hash for row in sessions] == [hash_token(_ROTATED_TOKEN)]
    # Other users' sessions are left alone.
    assert await db_session.get(SessionModel, other_session_id) is not None


# No person can sign in as the agent user


@pytest.fixture
async def agent_user(db_session: AsyncSession) -> User:
    """The agent user with a usable hash, so the refusals do not depend on ``!``."""
    user = User(
        username=AGENT_SERVICE_ACCOUNT,
        password_hash=hash_password(_PASSWORD),
        display_name="Styrmin agent",
        active=True,
        role=Role.READ_ONLY,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.mark.asyncio
async def test_login_refuses_the_agent_user(
    db_session: AsyncSession, agent_user: User
) -> None:
    uow = SqlModelUnitOfWork(session=db_session)

    with pytest.raises(InvalidCredentialsError):
        await authenticate(uow, AGENT_SERVICE_ACCOUNT.upper(), _PASSWORD)

    assert await _agent_sessions(db_session) == []


@pytest.mark.asyncio
async def test_reset_user_password_refuses_the_agent_user(
    db_session: AsyncSession, agent_user: User
) -> None:
    session_row, _token = await create_session(db_session, agent_user.id)
    uow = SqlModelUnitOfWork(session=db_session)

    with pytest.raises(ActionsServiceAccountError, match="styrmin-agent"):
        await reset_user_password(
            uow,
            user_id=agent_user.id,
            new_password="new-long-password",
            actor_user_id=uuid4(),
        )

    # The refusal comes before the session wipe, so the agent keeps its token.
    assert await db_session.get(SessionModel, session_row.id) is not None


@pytest.mark.asyncio
async def test_change_password_refuses_the_agent_user(
    db_session: AsyncSession, agent_user: User
) -> None:
    session_row, _token = await create_session(db_session, agent_user.id)

    with pytest.raises(ActionsServiceAccountError) as exc_info:
        await change_password(
            db_session,
            user=agent_user,
            current_password=_PASSWORD,
            new_password="new-long-password",
            calling_session_id=session_row.id,
        )

    assert exc_info.value.error_code == "FORBIDDEN"


@pytest.mark.asyncio
async def test_create_user_refuses_the_agent_username(db_session: AsyncSession) -> None:
    uow = SqlModelUnitOfWork(session=db_session)

    with pytest.raises(ActionsServiceAccountError, match="styrmin-agent"):
        await create_user(
            uow,
            input=CreateUserData(
                username="Styrmin-Agent",
                password=_PASSWORD,
                display_name="Impostor",
                role=Role.ADMIN,
            ),
            actor_user_id=uuid4(),
        )

    assert (await db_session.exec(select(User))).all() == []


# Permission and protocol header


def _info(user: User | None) -> SimpleNamespace:
    return SimpleNamespace(context={"current_user": user})


def _user(username: str, role: Role = Role.ADMIN) -> User:
    return User(
        username=username,
        password_hash="!",
        display_name=username,
        active=True,
        role=role,
    )


def test_only_the_agent_user_passes_is_agent_service_account() -> None:
    permission = IsAgentServiceAccount()

    assert permission.has_permission(None, _info(_user(AGENT_SERVICE_ACCOUNT))) is True
    assert permission.has_permission(None, _info(_user("admin"))) is False
    assert permission.has_permission(None, _info(_user("styrmin-actions"))) is False
    assert permission.has_permission(None, _info(None)) is False


@pytest.mark.parametrize("received", [None, "", "0", "2"])
def test_an_agent_request_without_protocol_1_is_refused(received: str | None) -> None:
    headers = {} if received is None else {AGENT_PROTOCOL_HEADER: received}

    with pytest.raises(AgentProtocolMismatchError) as exc_info:
        check_agent_protocol(headers, _user(AGENT_SERVICE_ACCOUNT, Role.READ_ONLY))

    assert exc_info.value.error_code == "AGENT_PROTOCOL_MISMATCH"
    assert exc_info.value.error_metadata == {
        "expected": AGENT_PROTOCOL_VERSION,
        "received": received,
    }


def test_an_agent_request_with_protocol_1_passes() -> None:
    check_agent_protocol(
        {AGENT_PROTOCOL_HEADER: AGENT_PROTOCOL_VERSION},
        _user(AGENT_SERVICE_ACCOUNT, Role.READ_ONLY),
    )


@pytest.mark.parametrize("user", [None, _user("admin")])
def test_other_callers_need_no_protocol_header(user: User | None) -> None:
    check_agent_protocol({}, user)


# The sweeper keeps the agent session alive (review fix, code-reviewer M2)


async def _run_sweeper_passes(refresh, passes: int, step_seconds: float) -> None:
    """Run ``passes`` sweeper passes on a clock that advances ``step_seconds`` per pass."""
    ticks = iter(range(passes + 1))
    done = asyncio.Event()

    def clock() -> float:
        tick = next(ticks, None)
        if tick is None:
            done.set()
            return passes * step_seconds
        return tick * step_seconds

    @asynccontextmanager
    async def no_database():
        raise RuntimeError("no database in this test")
        yield  # pragma: no cover

    task = asyncio.create_task(
        run_sweeper(
            no_database,  # type: ignore[arg-type]
            interval=0,
            refresh_agent_session=refresh,
            clock=clock,
        )
    )
    await asyncio.wait_for(done.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_the_sweeper_refreshes_the_agent_session_every_hour() -> None:
    refreshes = 0

    async def refresh() -> None:
        nonlocal refreshes
        refreshes += 1

    # Four passes, 30 minutes apart: two hours after the start.
    await _run_sweeper_passes(refresh, passes=4, step_seconds=1800)

    assert AGENT_SESSION_REFRESH_SECONDS == 3600
    assert refreshes == 2


@pytest.mark.asyncio
async def test_an_agent_session_near_its_limits_is_renewed_by_the_sweeper(
    db_session: AsyncSession,
) -> None:
    await ensure_agent_token(db_session, _TOKEN)
    (row,) = await _agent_sessions(db_session)
    # Unused for almost 7 days, and its absolute expiry is a minute away.
    row.last_used_at = datetime.now(UTC) - IDLE_LIFETIME + timedelta(minutes=1)
    row.expires_at = datetime.now(UTC) + timedelta(minutes=1)
    db_session.add(row)
    await db_session.commit()

    await _run_sweeper_passes(
        lambda: ensure_agent_token(db_session, _TOKEN), passes=1, step_seconds=3600
    )

    (row,) = await _agent_sessions(db_session)
    assert _aware(row.last_used_at) > datetime.now(UTC) - timedelta(minutes=1)
    assert _aware(row.expires_at) > datetime.now(UTC) + timedelta(days=364)
    assert await lookup_session(db_session, _TOKEN) is not None


@pytest.mark.asyncio
async def test_a_refresh_with_a_new_token_revokes_the_old_one(
    db_session: AsyncSession,
) -> None:
    await ensure_agent_token(db_session, _TOKEN)

    await _run_sweeper_passes(
        lambda: ensure_agent_token(db_session, _ROTATED_TOKEN),
        passes=1,
        step_seconds=3600,
    )

    assert await lookup_session(db_session, _TOKEN) is None
    assert await lookup_session(db_session, _ROTATED_TOKEN) is not None


@pytest.mark.asyncio
async def test_a_deactivated_agent_user_stays_refused_after_a_refresh(
    db_session: AsyncSession,
) -> None:
    user_id = await ensure_agent_token(db_session, _TOKEN)
    user = await db_session.get(User, user_id)
    assert user is not None
    user.active = False
    db_session.add(user)
    await db_session.commit()

    await _run_sweeper_passes(
        lambda: ensure_agent_token(db_session, _TOKEN), passes=1, step_seconds=3600
    )

    request = SimpleNamespace(headers={"Authorization": f"Bearer {_TOKEN}"}, cookies={})
    current_user, _ = await _resolve_current_user(request, db_session)  # type: ignore[arg-type]
    assert current_user is None
