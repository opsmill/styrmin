"""Storage of deployment reservations (specs/agent-without-prefect, research R4).

A reservation row per deployment is the lock that allows one top-level
state-changing operation at a time. Its primary key is the deployment id, so of
two concurrent inserts exactly one succeeds (FR-022).

A reservation is releasable when its holder (task, backup or restore) is no
longer pending or running **and** no agent operation on the deployment is
``running``, or failed with ``PARENT_ENDED`` under a lease that has not
expired yet (critique E1). Counting every running operation on the deployment,
not only the holder's, also covers the operations of the holder's child tasks,
which run under the same reservation.
"""

from uuid import UUID

from sqlalchemy import ColumnElement, and_, delete, exists, insert, not_, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import (
    AgentOperation,
    AgentOperationStatus,
    Backup,
    BackupStatus,
    DeploymentReservation,
    DeploymentReservationHolderKind,
    Restore,
    RestoreStatus,
    Task,
    TaskStatus,
)
from styrmin_backend.repository.agent_operation import SWEEP_BATCH
from styrmin_backend.domain.agent_operations import AgentOperationErrorCode
from styrmin_backend.repository.db_clock import db_now, db_now_plus
from styrmin_backend.services.exceptions import DeploymentBusyError

_HolderKind = DeploymentReservationHolderKind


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


def _operation_running() -> ColumnElement[bool]:
    """An agent operation on the reserved deployment may still be running.

    That is a ``running`` operation, or one failed with ``PARENT_ENDED``
    whose former lease has not expired yet: the agent may still be running it
    until its next lease-scoped request is refused (critique E1/E10).
    """
    return exists().where(
        col(AgentOperation.deployment_id) == col(DeploymentReservation.deployment_id),
        or_(
            col(AgentOperation.status) == AgentOperationStatus.RUNNING,
            and_(
                col(AgentOperation.status) == AgentOperationStatus.FAILED,
                col(AgentOperation.error_code)
                == AgentOperationErrorCode.PARENT_ENDED.value,
                col(AgentOperation.lease_expires_at) > db_now(),
            ),
        ),
    )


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

    async def list_idle_active_holders(
        self, min_age_seconds: int, limit: int = SWEEP_BATCH
    ) -> list[DeploymentReservation]:
        """Reservations whose holder is active while no agent operation is open.

        The reservation is older than ``min_age_seconds``, its holder (task,
        backup or restore) is still pending or running, and no agent operation
        on the deployment is pending or running. The sweeper then checks the
        holder's flow run: a holder whose flow run has ended can no longer end
        itself. No row is locked; the paths that end a holder lock what they
        change.
        """
        open_operation = exists().where(
            col(AgentOperation.deployment_id)
            == col(DeploymentReservation.deployment_id),
            col(AgentOperation.status).in_(
                (AgentOperationStatus.PENDING, AgentOperationStatus.RUNNING)
            ),
        )
        result = await self.session.exec(
            select(DeploymentReservation)
            .where(
                _holder_active(),
                not_(open_operation),
                col(DeploymentReservation.created_at) <= db_now_plus(-min_age_seconds),
            )
            .order_by(col(DeploymentReservation.created_at))
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        return list(result.all())

    async def list_releasable(
        self, limit: int = SWEEP_BATCH, min_age_seconds: int = 0
    ) -> list[UUID]:
        """Deployment ids whose reservation is releasable; rows locked elsewhere are skipped.

        ``min_age_seconds`` leaves out reservations younger than that. A
        request that reserves a deployment and creates the holder in a later
        transaction (``updateDeployment``) has a reservation whose holder does
        not exist yet for a short time; the sweeper must not release it then.
        """
        result = await self.session.exec(
            select(DeploymentReservation.deployment_id)
            .where(
                _releasable(),
                col(DeploymentReservation.created_at) <= db_now_plus(-min_age_seconds),
            )
            .order_by(col(DeploymentReservation.created_at))
            .limit(limit)
            .with_for_update(skip_locked=True, of=DeploymentReservation)  # type: ignore[arg-type]
        )
        return list(result.all())
