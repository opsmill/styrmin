"""Storage of deployment reservations (specs/agent-without-prefect, research R4).

A reservation row per deployment is the lock that allows one top-level
state-changing operation at a time. Its primary key is the deployment id, so of
two concurrent inserts exactly one succeeds (FR-022).

A reservation is releasable when its holder (task, backup or restore) is no
longer pending or running **and** no agent operation on the deployment may
still run. Every unfinished run that a workflow of the deployment started
counts, not only the holder's: this also covers the operations of the holder's
child tasks, which run under the same reservation.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Select,
    String,
    and_,
    cast,
    delete,
    exists,
    func,
    insert,
    not_,
    or_,
)
from sqlalchemy import select as sa_select
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from stafett import RunState
from stafett.storage import Tables

from styrmin_backend.db.models import (
    Backup,
    BackupStatus,
    DeploymentReservation,
    DeploymentReservationHolderKind,
    Restore,
    RestoreStatus,
    Task,
    TaskStatus,
)
from styrmin_backend.orchestration.run_context import RESOURCE_PREFIX
from styrmin_backend.repository.db_clock import db_now_plus
from styrmin_backend.services.exceptions import DeploymentBusyError

_HolderKind = DeploymentReservationHolderKind

#: Most reservations that one repair handles.
REPAIR_BATCH = 100

_runs = Tables().runs
_UNFINISHED = tuple(state.value for state in RunState if not state.finished)


def _holder_active() -> ColumnElement[bool]:
    """The reservation's holder is still pending or running."""
    holder_id = col(DeploymentReservation.holder_id)
    holder_kind = col(DeploymentReservation.holder_kind)
    task_active = exists().where(
        col(Task.id) == holder_id,
        col(Task.status).in_((TaskStatus.PENDING, TaskStatus.RUNNING)),
    )
    backup_active = exists().where(
        col(Backup.id) == holder_id,
        col(Backup.status).in_((BackupStatus.PENDING, BackupStatus.IN_PROGRESS)),
    )
    restore_active = exists().where(
        col(Restore.id) == holder_id,
        col(Restore.status).in_((RestoreStatus.PENDING, RestoreStatus.IN_PROGRESS)),
    )
    return or_(
        and_(holder_kind == _HolderKind.TASK, task_active),
        and_(holder_kind == _HolderKind.BACKUP, backup_active),
        and_(holder_kind == _HolderKind.RESTORE, restore_active),
    )


def _unfinished_run() -> Select[Any]:
    """Selects the unfinished runs whose resource is the reserved deployment."""
    # PostgreSQL writes a UUID with hyphens and SQLite stores it without them,
    # so both sides are compared without hyphens.
    deployment_id = func.replace(
        cast(col(DeploymentReservation.deployment_id), String), "-", ""
    )
    return sa_select(_runs.c.id).where(
        func.replace(_runs.c.resource, "-", "") == RESOURCE_PREFIX + deployment_id,
        _runs.c.state.in_(_UNFINISHED),
    )


def _operation_running() -> ColumnElement[bool]:
    """An agent operation on the reserved deployment may still change the cluster.

    Counts each unfinished run that a workflow started. The workflow itself is
    not counted, because it releases the reservation before its own run ends.
    """
    return _unfinished_run().where(_runs.c.parent_id.is_not(None)).exists()


def _releasable() -> ColumnElement[bool]:
    return not_(or_(_holder_active(), _operation_running()))


class SQLModelDeploymentReservationRepository:
    """The async SQLModel deployment reservation repository."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, deployment_id: UUID) -> DeploymentReservation | None:
        result = await self.session.exec(
            select(DeploymentReservation)
            .where(DeploymentReservation.deployment_id == deployment_id)
            .execution_options(populate_existing=True)
        )
        return result.first()

    async def get_by_holder(self, holder_id: UUID) -> DeploymentReservation | None:
        """The reservation that ``holder_id`` holds, if any."""
        result = await self.session.exec(
            select(DeploymentReservation)
            .where(DeploymentReservation.holder_id == holder_id)
            .execution_options(populate_existing=True)
        )
        return result.first()

    async def acquire(
        self,
        deployment_id: UUID,
        holder_kind: DeploymentReservationHolderKind,
        holder_id: UUID,
    ) -> None:
        """Reserve the deployment for the holder, or raise ``DeploymentBusyError``.

        Call it in the transaction that creates the holder, so a refused
        request rolls back with nothing changed (FR-024). The insert runs in a
        savepoint, so the caller's transaction stays usable to raise the error.
        """
        statement = insert(DeploymentReservation).values(
            deployment_id=deployment_id, holder_kind=holder_kind, holder_id=holder_id
        )
        last_error: IntegrityError | None = None
        # Two tries: the blocking reservation can be released between the
        # failed insert and the read of its holder.
        for _ in range(2):
            try:
                async with self.session.begin_nested():
                    await self.session.exec(statement)
                return
            except IntegrityError as error:
                blocking = await self.get(deployment_id)
                if blocking is None:
                    last_error = error
                    continue
                raise DeploymentBusyError(
                    deployment_id=deployment_id,
                    holder_kind=blocking.holder_kind.value,
                    holder_id=blocking.holder_id,
                    work=await self._work_of(blocking),
                ) from error
        # The insert failed without a blocking reservation, for example
        # because the deployment does not exist.
        assert last_error is not None
        raise last_error

    async def _work_of(self, reservation: DeploymentReservation) -> str:
        """The holder's type of work, as the ``DEPLOYMENT_BUSY`` message names it."""
        if reservation.holder_kind == _HolderKind.TASK:
            result = await self.session.exec(
                select(Task.type).where(Task.id == reservation.holder_id)
            )
            task_type = result.first()
            return task_type.value if task_type is not None else "task"
        return reservation.holder_kind.value

    async def release_if_settled(self, deployment_id: UUID) -> bool:
        """Delete the deployment's reservation when it is releasable.

        Returns ``True`` when a reservation was deleted.
        """
        result = await self.session.exec(
            delete(DeploymentReservation).where(
                col(DeploymentReservation.deployment_id) == deployment_id,
                _releasable(),
            )
        )
        return bool(getattr(result, "rowcount", 0))

    async def list_holders_without_run(
        self, min_age_seconds: int, limit: int = REPAIR_BATCH
    ) -> list[DeploymentReservation]:
        """Reservations whose holder is active while no run acts on the deployment.

        Nothing ends such a holder. The reservation is older than
        ``min_age_seconds``, because a request can create the holder and start
        its run in two transactions.
        """
        result = await self.session.exec(
            select(DeploymentReservation)
            .where(
                _holder_active(),
                not_(_unfinished_run().exists()),
                col(DeploymentReservation.created_at) <= db_now_plus(-min_age_seconds),
            )
            .order_by(col(DeploymentReservation.created_at))
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        return list(result.all())

    async def list_inactive(
        self, min_age_seconds: int = 0, limit: int = REPAIR_BATCH
    ) -> list[UUID]:
        """Deployment ids whose reservation can be released.

        ``min_age_seconds`` leaves out younger reservations. A request that
        reserves a deployment and creates the holder in a later transaction
        (``updateDeployment``) has a reservation whose holder does not exist
        yet for a short time.
        """
        result = await self.session.exec(
            select(DeploymentReservation.deployment_id)
            .where(
                _releasable(),
                col(DeploymentReservation.created_at) <= db_now_plus(-min_age_seconds),
            )
            .order_by(col(DeploymentReservation.created_at))
            .limit(limit)
        )
        return list(result.all())
