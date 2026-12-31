"""The environment values of ``runJob`` tasks, kept until the task ends."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlmodel import col, delete
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import JobEnvironment


class SQLModelJobEnvironmentRepository:
    """The async SQLModel job environment repository."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def save(self, task_id: UUID, env: Sequence[dict[str, Any]]) -> None:
        # The task row is written first, because this row refers to it.
        await self.session.flush()
        self.session.add(JobEnvironment(task_id=task_id, env=list(env)))

    async def get(self, task_id: UUID) -> list[dict[str, Any]] | None:
        row = await self.session.get(JobEnvironment, task_id)
        return None if row is None else row.env

    async def delete(self, task_id: UUID) -> None:
        await self.session.exec(
            delete(JobEnvironment).where(col(JobEnvironment.task_id) == task_id)
        )
