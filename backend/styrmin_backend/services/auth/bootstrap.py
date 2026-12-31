"""Default-admin bootstrap. See ADR-016.

Seeds a default admin row on startup so a fresh install is immediately
usable. Multi-replica safe via ``INSERT ... ON CONFLICT (username) DO
NOTHING RETURNING id``: only the replica that wins the insert race
observes the returned id and emits the generated-password log; losing
replicas exit silently.
"""

from __future__ import annotations

import secrets
import warnings
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from loguru import logger
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend import config
from styrmin_backend.db.models import Role, Session as SessionModel, User
from styrmin_backend.db.utils import get_async_engine
from styrmin_backend.services.auth.password import hash_password
from styrmin_backend.services.auth.session import hash_token

DEFAULT_ADMIN_USERNAME = "admin"
_GENERATED_PASSWORD_BYTES = 24

#: Built-in account that driver actions call the API as. See ADR-059.
ACTIONS_SERVICE_ACCOUNT_USERNAME = "styrmin-actions"
#: Built-in account that the agent calls the API as (research R2).
AGENT_SERVICE_ACCOUNT = "styrmin-agent"
#: Expiry of the agent token's session, refreshed at every server start and
#: every hour by the ``refresh-agent-session`` task.
AGENT_TOKEN_LIFETIME = timedelta(days=365)

#: Built-in accounts that no person can log in as or give a password.
SERVICE_ACCOUNT_USERNAMES: frozenset[str] = frozenset(
    {ACTIONS_SERVICE_ACCOUNT_USERNAME, AGENT_SERVICE_ACCOUNT}
)
#: Not an Argon2 hash, so ``verify_password`` rejects every password for it.
_UNUSABLE_PASSWORD_HASH = "!"


def _build_insert(dialect_name: str):
    if dialect_name == "sqlite":
        return sqlite_insert
    if dialect_name == "postgresql":
        return pg_insert
    msg = f"Bootstrap does not support dialect: {dialect_name}"
    raise RuntimeError(msg)


async def bootstrap_default_admin(
    session: AsyncSession,
    *,
    username: str,
    password: str | None,
) -> UUID | None:
    """Insert a default admin if one does not exist for ``username``.

    Returns the new user's id when this call wins the insert race, or
    ``None`` when the username already exists (idempotent re-run, or
    another replica won). When ``password`` is ``None`` a random one is
    generated and logged at WARN level — exactly once, only on the
    winning call.
    """
    canonical = username.casefold()
    generated = password is None
    if generated:
        password = secrets.token_urlsafe(_GENERATED_PASSWORD_BYTES)

    password_hash = hash_password(password)

    dialect_name = session.bind.dialect.name  # type: ignore[union-attr]
    insert = _build_insert(dialect_name)
    stmt = (
        insert(User.__table__)
        .values(
            id=uuid4(),
            username=canonical,
            password_hash=password_hash,
            display_name=canonical,
            active=True,
            role=Role.ADMIN.name,
        )
        .on_conflict_do_nothing(index_elements=["username"])
        .returning(User.__table__.c.id)
    )
    # SQLModel's exec() is for SELECT; INSERT goes through execute(). The
    # accompanying deprecation warning is a false positive for DML.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        result = await session.execute(stmt)  # ty: ignore[deprecated]
    inserted_id = result.scalar()
    await session.commit()

    if inserted_id is None:
        return None

    if generated:
        logger.warning(
            "Bootstrapped admin user '{}' with a generated password "
            "(this line is logged ONCE — capture it now): {}",
            canonical,
            password,
        )
    else:
        logger.info(
            "Bootstrapped admin user '{}' from STYRMIN_ADMIN_PASSWORD", canonical
        )
    return inserted_id


async def ensure_actions_service_account(session: AsyncSession) -> UUID:
    """Return the id of the actions service account, creating it if missing.

    The account has the READ_WRITE role and no usable password. An existing
    row is returned as is, so an admin who deactivates it or changes its role
    keeps that choice.
    """
    dialect_name = session.bind.dialect.name  # type: ignore[union-attr]
    insert = _build_insert(dialect_name)
    stmt = (
        insert(User.__table__)
        .values(
            id=uuid4(),
            username=ACTIONS_SERVICE_ACCOUNT_USERNAME,
            password_hash=_UNUSABLE_PASSWORD_HASH,
            display_name="Styrmin driver actions",
            active=True,
            role=Role.READ_WRITE.name,
        )
        .on_conflict_do_nothing(index_elements=["username"])
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        await session.execute(stmt)  # ty: ignore[deprecated]
        result = await session.execute(  # ty: ignore[deprecated]
            select(User.__table__.c.id).where(
                User.__table__.c.username == ACTIONS_SERVICE_ACCOUNT_USERNAME
            )
        )
    await session.commit()
    return result.scalar_one()


async def ensure_agent_service_account(session: AsyncSession) -> UUID:
    """Return the id of the agent service account, creating it if missing.

    The account has the READ_ONLY role and no usable password. Its access to
    the agent API comes from ``IsAgentServiceAccount``, not from its role. An
    existing row is returned as is, so an admin who deactivates it keeps that
    choice, which revokes the agent token.
    """
    dialect_name = session.bind.dialect.name  # type: ignore[union-attr]
    insert = _build_insert(dialect_name)
    stmt = (
        insert(User.__table__)
        .values(
            id=uuid4(),
            username=AGENT_SERVICE_ACCOUNT,
            password_hash=_UNUSABLE_PASSWORD_HASH,
            display_name="Styrmin agent",
            active=True,
            role=Role.READ_ONLY.name,
        )
        .on_conflict_do_nothing(index_elements=["username"])
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        await session.execute(stmt)  # ty: ignore[deprecated]
        result = await session.execute(  # ty: ignore[deprecated]
            select(User.__table__.c.id).where(
                User.__table__.c.username == AGENT_SERVICE_ACCOUNT
            )
        )
    await session.commit()
    return result.scalar_one()


async def ensure_agent_token(session: AsyncSession, token: str) -> UUID:
    """Make ``token`` the only session of ``styrmin-agent`` (research R2).

    Upserts the session whose hash is the token's, with an expiry of
    :data:`AGENT_TOKEN_LIFETIME` from now, and deletes every other session of
    the agent user, so that changing the configured token revokes the old one.
    Returns the id of the agent user.
    """
    user_id = await ensure_agent_service_account(session)
    digest = hash_token(token)
    now = datetime.now(UTC)
    table = SessionModel.__table__
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        await session.execute(  # ty: ignore[deprecated]
            delete(table).where(
                table.c.user_id == user_id, table.c.token_hash != digest
            )
        )
        # Filtered on the agent user too: a token equal to another user's
        # session then fails the unique hash constraint instead of taking
        # that session over.
        existing = await session.execute(  # ty: ignore[deprecated]
            select(table.c.id).where(
                table.c.token_hash == digest, table.c.user_id == user_id
            )
        )
        row = existing.first()
        if row is None:
            await session.execute(  # ty: ignore[deprecated]
                table.insert().values(
                    id=uuid4(),
                    user_id=user_id,
                    token_hash=digest,
                    created_at=now,
                    last_used_at=now,
                    expires_at=now + AGENT_TOKEN_LIFETIME,
                )
            )
        else:
            await session.execute(  # ty: ignore[deprecated]
                table.update()
                .where(table.c.id == row.id)
                .values(last_used_at=now, expires_at=now + AGENT_TOKEN_LIFETIME)
            )
    await session.commit()
    return user_id


async def ensure_agent_token_from_settings() -> None:
    """Provision the agent identity when ``STYRMIN_AGENT_TOKEN`` is set.

    Called from ``app_initialization`` and every hour by the ``refresh-agent-session`` task, so the
    session never reaches the idle or absolute session limit. Without the
    setting nothing changes.
    """
    token = config.SETTINGS.active_settings.agent.token
    if token is None:
        return
    async with AsyncSession(get_async_engine(), expire_on_commit=False) as session:
        await ensure_agent_token(session, token.get_secret_value())
    logger.info("Ensured the session of the '{}' user", AGENT_SERVICE_ACCOUNT)


async def bootstrap_default_admin_from_settings() -> None:
    """Read settings and seed the default admin. Called from ``app_initialization``."""
    settings = config.SETTINGS.active_settings
    async with AsyncSession(get_async_engine(), expire_on_commit=False) as session:
        await bootstrap_default_admin(
            session,
            username=settings.admin_username,
            password=settings.admin_password,
        )
