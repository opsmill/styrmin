"""Two transactions that reserve one deployment at once have exactly one winner (FR-022)."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import DeploymentReservationHolderKind as HolderKind
from styrmin_backend.services.exceptions import DeploymentBusyError
from styrmin_backend.services.reservations import acquire_for
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.integration.steps.conftest import Parents


async def test_concurrent_upgrade_and_restore_have_exactly_one_winner(
    database_url: str,
    uow: SqlModelUnitOfWork,
    parents: Parents,
) -> None:
    """Two transactions, an upgrade task and a restore, reserve one deployment at once."""
    if not database_url.startswith("postgresql"):
        pytest.skip("concurrent transactions need PostgreSQL")
    await uow.commit()
    upgrade_id = uuid4()
    restore_id = uuid4()

    engine = create_async_engine(database_url)
    try:
        async with (
            AsyncSession(engine, expire_on_commit=False) as upgrade_session,
            AsyncSession(engine, expire_on_commit=False) as restore_session,
        ):

            async def reserve(
                session: AsyncSession, kind: HolderKind, holder_id
            ) -> DeploymentBusyError | None:
                async with SqlModelUnitOfWork(session) as request:
                    try:
                        await acquire_for(
                            kind, holder_id, parents.deployment_id, request
                        )
                        # Hold the row lock long enough for the other insert to wait.
                        await asyncio.sleep(0.2)
                        await request.commit()
                    except DeploymentBusyError as busy:
                        await request.rollback()
                        return busy
                return None

            outcomes = await asyncio.gather(
                reserve(upgrade_session, HolderKind.TASK, upgrade_id),
                reserve(restore_session, HolderKind.RESTORE, restore_id),
            )
    finally:
        await engine.dispose()

    refusals = [outcome for outcome in outcomes if outcome is not None]
    assert len(refusals) == 1
    winner_id = restore_id if refusals[0].holder_id == str(restore_id) else upgrade_id
    assert refusals[0].holder_id == str(winner_id)
    reservation = await uow.deployment_reservations.get(parents.deployment_id)
    assert reservation is not None
    assert reservation.holder_id == winner_id
