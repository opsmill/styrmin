"""Binding the deployment references of a config inside the caller's database transaction."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import Cluster
from styrmin_backend.services.exceptions import UnresolvableAffinityReferenceError
from styrmin_backend.services.scheduling.references import (
    bind_deployment_references,
)
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.helpers.databases import create_schema

pytestmark = pytest.mark.anyio


class TestBindInsideTheCallersUnitOfWork:
    async def test_refusal_in_a_savepoint_keeps_the_callers_earlier_work(self) -> None:
        engine = create_async_engine(
            "sqlite+aiosqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        async with engine.begin() as conn:
            await create_schema(conn)
        term = {
            "topology_key": "kubernetes.io/hostname",
            "deployment_ref": {"deployment_name": "nope"},
        }
        config = {"scheduling": {"pod_affinity": {"required": [term]}}}
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                uow = SqlModelUnitOfWork(session)
                async with uow:
                    session.add(Cluster(name="before", config={}))
                    await session.flush()
                    with pytest.raises(UnresolvableAffinityReferenceError):
                        async with session.begin_nested():
                            async with uow:  # the service's own block
                                await bind_deployment_references(
                                    uow,
                                    uuid4(),
                                    config,
                                    path_prefix="deployment.config",
                                )
                    await uow.commit()
                names = set((await session.exec(select(Cluster.name))).all())
        finally:
            await engine.dispose()

        assert names == {"before"}
