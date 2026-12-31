"""Connect Stafett to Styrmin's database and API application."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from stafett import AccessRequest, Settings
from stafett.plugins import WorkerAuth, WorkerIdentity
from stafett.storage import SQLStorage

from styrmin_backend.db.models import Role, User
from styrmin_backend.db.utils import get_async_engine
from styrmin_backend.orchestration.tasks import (
    AGENT_QUEUE,
    AGENT_TASKS,
    SERVER_QUEUE,
    cleanup_expired_sessions,
    refresh_agent_session,
    repair_orphans,
    run_hook_primitive,
    send_telemetry_report,
    tasks,
)
from styrmin_backend.services.auth.bootstrap import AGENT_SERVICE_ACCOUNT
from styrmin_backend.services.auth.roles import effective_role
from styrmin_backend.services.auth.session import lookup_session, touch_session

#: How many workflows one API server executes at once. A workflow that waits for
#: the agent is not counted.
SERVER_SLOTS = 50


class AgentSessionAuth(WorkerAuth):
    """Accepts the token of the ``styrmin-agent`` user, and nobody else.

    The name of the worker is constant, so a changed token does not interrupt a run.
    """

    async def authenticate(self, headers: Mapping[str, str]) -> WorkerIdentity | None:
        """The agent's identity, or ``None`` to refuse the request."""
        scheme, _, token = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        async with AsyncSession(get_async_engine(), expire_on_commit=False) as session:
            found = await lookup_session(session, token.strip())
            if found is None:
                return None
            user = (
                await session.exec(select(User).where(User.id == found.user_id))
            ).first()
            if (
                user is None
                or not user.active
                or user.username != AGENT_SERVICE_ACCOUNT
            ):
                return None
            await touch_session(session, found)
        return WorkerIdentity(
            name=AGENT_SERVICE_ACCOUNT,
            queues=frozenset({AGENT_QUEUE}),
            tasks=frozenset(task.name for task in AGENT_TASKS.values()),
            start_tasks=frozenset({run_hook_primitive.name}),
        )


async def admins_can_view(access: AccessRequest) -> bool:
    """Let administrators read the runs through the Stafett API. Nobody can change them there."""
    from styrmin_backend.api.dependency import _resolve_current_user

    if access.action != "view":
        return False
    async with AsyncSession(get_async_engine(), expire_on_commit=False) as session:
        user, _ = await _resolve_current_user(access.request, session)
        return user is not None and effective_role(user) == Role.ADMIN


async def _declare_schedules() -> None:
    await tasks.schedule(
        cleanup_expired_sessions, cron="17 3 * * *", key="cleanup-expired-sessions"
    )
    # A report that is more than an hour late is not sent (spec 020).
    await tasks.schedule(
        send_telemetry_report,
        cron="43 2 * * *",
        key="send-telemetry-report",
        start_within=timedelta(hours=1),
    )
    await tasks.schedule(
        repair_orphans, every=timedelta(minutes=5), key="repair-orphans"
    )
    await tasks.schedule(
        refresh_agent_session, every=timedelta(hours=1), key="refresh-agent-session"
    )


def configure_orchestration() -> None:
    """Connect Stafett to the database. The tables exist once the migrations are applied."""
    engine = get_async_engine()
    # Several API servers can share a PostgreSQL database, but not a SQLite file.
    processes = 1 if engine.dialect.name == "sqlite" else 2
    tasks.configure(
        storage=SQLStorage(engine),
        worker_auth=AgentSessionAuth(),
        authorize=admins_can_view,
        settings=Settings(server_processes=processes),
    )


@asynccontextmanager
async def orchestration_running() -> AsyncGenerator[None]:
    """Execute workflows in this process and serve the agent until the block ends."""
    configure_orchestration()
    async with tasks.running(queues=[SERVER_QUEUE], slots=SERVER_SLOTS):
        await _declare_schedules()
        yield
