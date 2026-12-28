"""The actions service account that ``action_api_token`` mints tokens for (issue #381, ADR-059).

The server's Prefect flows use the token to call the API (``orchestration_callback``).
Driver actions no longer use it: they run on the agent and reach the server with
the agent token (specs/agent-without-prefect T087).
"""

from __future__ import annotations

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import Role, User
from styrmin_backend.services.auth.bootstrap import (
    ACTIONS_SERVICE_ACCOUNT_USERNAME,
    ensure_actions_service_account,
)
from styrmin_backend.services.auth.login import authenticate
from styrmin_backend.services.exceptions import InvalidCredentialsError
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork


@pytest.mark.asyncio
async def test_service_account_is_read_write_and_cannot_log_in(
    session: AsyncSession,
) -> None:
    first = await ensure_actions_service_account(session)
    assert await ensure_actions_service_account(session) == first

    account = await session.get(User, first)
    assert account is not None
    assert account.username == ACTIONS_SERVICE_ACCOUNT_USERNAME
    assert account.role == Role.READ_WRITE

    uow = SqlModelUnitOfWork(session=session)
    async with uow:
        with pytest.raises(InvalidCredentialsError):
            await authenticate(uow, ACTIONS_SERVICE_ACCOUNT_USERNAME, "any-password")
