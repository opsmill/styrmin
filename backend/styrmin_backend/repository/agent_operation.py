"""Storage of agent operations and their leases (specs/agent-without-prefect, research R1, R3, R5).

Every time this repository writes is computed by the database clock
(``now()``), never by the server's or the agent's clock (critique E6).

Lease-scoped methods (``renew``, ``complete``, ``record_checkpoint``) return
``None`` when the lease is not valid: the operation is not ``running``, the
lease id differs, or the lease has expired. The service turns that into
``AgentLeaseInvalidError``.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, and_, func, or_
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import AgentOperation
from styrmin_backend.db.models import AgentOperationKind as AgentOperationKindModel
from styrmin_backend.db.models import (
    AgentOperationRecovery as AgentOperationRecoveryModel,
)
from styrmin_backend.db.models import AgentOperationStatus as AgentOperationStatusModel
from styrmin_backend.domain.agent_operations import (
    MAX_ATTEMPTS,
    RECOVERY_BY_KIND,
    AgentOperationErrorCode,
    AgentOperationKind,
    checkpoints_for,
    validate_arguments,
    validate_result,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.repository.db_clock import db_now, db_now_plus
from styrmin_backend.services.exceptions import ValidationError

#: A claim or a renewal extends the lease by this many seconds (research R3).
LEASE_SECONDS = 30
#: A pending operation that no agent claims within this time fails (critique E4).
CLAIM_DEADLINE_SECONDS = 600
#: Most rows a sweeper query locks at once.
SWEEP_BATCH = 100

_PENDING = AgentOperationStatusModel.PENDING
_RUNNING = AgentOperationStatusModel.RUNNING
_NON_TERMINAL = (_PENDING, _RUNNING)


def _lease_valid(lease_id: UUID) -> ColumnElement[bool]:
    return and_(
        col(AgentOperation.status) == _RUNNING,
        col(AgentOperation.lease_id) == lease_id,
        col(AgentOperation.lease_expires_at) > db_now(),
    )


def may_still_run() -> ColumnElement[bool]:
    """The agent may still be running the operation.

    That is a ``running`` operation, or one that ``fail_non_terminal_for_parent``
    failed with ``PARENT_ENDED`` while it was running and whose former lease has
    not expired yet: the agent runs it until its next lease-scoped request is
    refused, at the latest until that time (critique E1/E10).

    This is the only failed state that keeps ``lease_expires_at``; the check
    constraint ``ck_agentoperation_lease_expiry`` refuses it for any other
    error code, and every other way to end an operation clears it.
    """
    return or_(
        col(AgentOperation.status) == _RUNNING,
        and_(
            col(AgentOperation.status) == AgentOperationStatusModel.FAILED,
            col(AgentOperation.error_code)
            == AgentOperationErrorCode.PARENT_ENDED.value,
            col(AgentOperation.lease_expires_at) > db_now(),
        ),
    )


def _of_parent(parent: StepParent) -> ColumnElement[bool]:
    if parent.task_id is not None:
        return col(AgentOperation.task_id) == parent.task_id
    if parent.backup_id is not None:
        return col(AgentOperation.backup_id) == parent.backup_id
    return col(AgentOperation.restore_id) == parent.restore_id


class SQLModelAgentOperationRepository:
    """The async SQLModel agent operation repository."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _reload(self, operations: Sequence[AgentOperation]) -> None:
        # Columns written from SQL expressions are expired on flush; reading
        # them would lazy-load outside the async context.
        await self.session.flush()
        for operation in operations:
            await self.session.refresh(operation)

    async def get(self, id: UUID, for_update: bool = False) -> AgentOperation | None:
        statement = select(AgentOperation).where(AgentOperation.id == id)
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.exec(
            statement.execution_options(populate_existing=True)
        )
        return result.first()

    async def list_for_parent(self, parent: StepParent) -> list[AgentOperation]:
        result = await self.session.exec(
            select(AgentOperation)
            .where(_of_parent(parent))
            .order_by(col(AgentOperation.created_at), col(AgentOperation.id))
            .execution_options(populate_existing=True)
        )
        return list(result.all())

    async def create(
        self,
        *,
        kind: AgentOperationKind,
        arguments: Any,
        deployment_id: UUID | None,
        parent: StepParent | None = None,
        counts_toward_capacity: bool = True,
    ) -> AgentOperation:
        """Create a pending operation. ``arguments`` are validated against the kind's model."""
        operation = AgentOperation(
            kind=AgentOperationKindModel(kind.value),
            deployment_id=deployment_id,
            task_id=parent.task_id if parent else None,
            backup_id=parent.backup_id if parent else None,
            restore_id=parent.restore_id if parent else None,
            arguments=validate_arguments(kind, arguments),
            status=_PENDING,
            recovery=AgentOperationRecoveryModel(RECOVERY_BY_KIND[kind].value),
            counts_toward_capacity=counts_toward_capacity,
            claim_deadline=db_now_plus(CLAIM_DEADLINE_SECONDS),  # type: ignore[arg-type]
        )
        self.session.add(operation)
        await self._reload([operation])
        return operation

    async def claim(self, top_level_capacity: int, holder: str) -> list[AgentOperation]:
        """Claim the oldest pending operations for the agent ``holder``.

        Every pending child operation (``counts_toward_capacity = false``) is
        returned; top-level ones only up to ``top_level_capacity`` (research R6).
        Rows another transaction has locked are skipped, so two agents never
        claim the same operation.
        """
        oldest_first = (col(AgentOperation.created_at), col(AgentOperation.id))
        pending = col(AgentOperation.status) == _PENDING

        children = await self.session.exec(
            select(AgentOperation)
            .where(pending, col(AgentOperation.counts_toward_capacity).is_(False))
            .order_by(*oldest_first)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        claimed = list(children.all())
        if top_level_capacity > 0:
            top_level = await self.session.exec(
                select(AgentOperation)
                .where(pending, col(AgentOperation.counts_toward_capacity).is_(True))
                .order_by(*oldest_first)
                .limit(top_level_capacity)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
            claimed.extend(top_level.all())

        for operation in claimed:
            operation.status = _RUNNING
            operation.lease_id = uuid4()
            operation.lease_holder = holder
            operation.lease_expires_at = db_now_plus(LEASE_SECONDS)  # type: ignore[assignment]
            operation.claimed_at = db_now()  # type: ignore[assignment]
        await self._reload(claimed)
        return claimed

    async def get_under_lease(
        self, operation_id: UUID, lease_id: UUID
    ) -> AgentOperation | None:
        """The operation, locked, when ``lease_id`` is its valid lease; else ``None``."""
        result = await self.session.exec(
            select(AgentOperation)
            .where(AgentOperation.id == operation_id, _lease_valid(lease_id))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.first()

    async def renew(self, operation_id: UUID, lease_id: UUID) -> AgentOperation | None:
        """Extend a valid lease by ``LEASE_SECONDS``. An expired lease cannot be renewed."""
        operation = await self.get_under_lease(operation_id, lease_id)
        if operation is None:
            return None
        operation.lease_expires_at = db_now_plus(LEASE_SECONDS)  # type: ignore[assignment]
        await self._reload([operation])
        return operation

    async def complete(
        self,
        operation_id: UUID,
        lease_id: UUID,
        *,
        succeeded: bool,
        result: Any = None,
        error_code: str | None = None,
        error: str | None = None,
    ) -> AgentOperation | None:
        """Move a running operation to ``succeeded`` or ``failed`` under its lease.

        A successful result is validated against the kind's result model. The
        lease is cleared, so a late request under it is refused (FR-018).
        """
        operation = await self.get_under_lease(operation_id, lease_id)
        if operation is None:
            return None
        if succeeded:
            kind = AgentOperationKind(operation.kind.value)
            operation.result = validate_result(kind, result)
            operation.status = AgentOperationStatusModel.SUCCEEDED
        else:
            operation.status = AgentOperationStatusModel.FAILED
            operation.error_code = (
                error_code or AgentOperationErrorCode.HANDLER_ERROR.value
            )
            operation.error = error
        self._finish(operation)
        await self._reload([operation])
        return operation

    async def record_checkpoint(
        self, operation_id: UUID, lease_id: UUID, checkpoint: str
    ) -> AgentOperation | None:
        """Store ``checkpoint`` under the lease. It must be one of the kind's checkpoints."""
        operation = await self.get_under_lease(operation_id, lease_id)
        if operation is None:
            return None
        allowed = checkpoints_for(AgentOperationKind(operation.kind.value))
        if checkpoint not in allowed:
            raise ValidationError(
                f"{checkpoint!r} is not a checkpoint of {operation.kind.value} "
                f"operations; expected one of {list(allowed)}"
            )
        operation.checkpoint = checkpoint
        await self._reload([operation])
        return operation

    async def list_expired(self, limit: int = SWEEP_BATCH) -> list[AgentOperation]:
        """Running operations whose lease has expired, locked; rows locked elsewhere are skipped."""
        result = await self.session.exec(
            select(AgentOperation)
            .where(
                col(AgentOperation.status) == _RUNNING,
                col(AgentOperation.lease_expires_at) <= db_now(),
            )
            .order_by(col(AgentOperation.lease_expires_at))
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        return list(result.all())

    async def list_unclaimed_past_deadline(
        self, limit: int = SWEEP_BATCH
    ) -> list[AgentOperation]:
        """Pending operations past their claim deadline, locked; rows locked elsewhere are skipped."""
        result = await self.session.exec(
            select(AgentOperation)
            .where(
                col(AgentOperation.status) == _PENDING,
                col(AgentOperation.claim_deadline) <= db_now(),
            )
            .order_by(col(AgentOperation.claim_deadline))
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        return list(result.all())

    async def count_pending_unclaimed_for(self, seconds: int) -> int:
        """Pending operations that no agent has claimed for at least ``seconds``.

        Measured from the claim deadline, which restarts when an operation is
        resumed, so a resumed operation counts from its return to ``pending``.
        """
        result = await self.session.exec(
            select(func.count())
            .select_from(AgentOperation)
            .where(
                col(AgentOperation.status) == _PENDING,
                col(AgentOperation.claim_deadline)
                <= db_now_plus(CLAIM_DEADLINE_SECONDS - seconds),
            )
        )
        return int(result.one())

    async def last_claimed_at(self) -> datetime | None:
        """The most recent claim of any operation, or ``None`` when none was ever claimed."""
        result = await self.session.exec(
            select(func.max(col(AgentOperation.claimed_at)))
        )
        return result.one()

    async def fail(
        self, operation: AgentOperation, error_code: str, error: str | None = None
    ) -> bool:
        """Fail a locked, non-terminal operation without a lease (sweeper, recovery).

        Returns ``False`` and changes nothing when the operation is already terminal.
        """
        if operation.status not in _NON_TERMINAL:
            return False
        operation.status = AgentOperationStatusModel.FAILED
        operation.error_code = error_code
        operation.error = error
        self._finish(operation)
        await self._reload([operation])
        return True

    async def requeue_for_resume(self, operation: AgentOperation) -> bool:
        """Return a locked, running ``resume`` operation to ``pending`` (research R5).

        The id, the arguments and the checkpoint stay; ``attempt`` grows by one
        and the claim deadline restarts. Returns ``False`` and changes nothing
        when the operation is not running, cannot resume, or used its attempts.
        """
        if (
            operation.status != _RUNNING
            or operation.recovery != AgentOperationRecoveryModel.RESUME
            or operation.attempt >= MAX_ATTEMPTS
        ):
            return False
        operation.status = _PENDING
        operation.attempt += 1
        operation.lease_id = None
        operation.lease_expires_at = None
        operation.claim_deadline = db_now_plus(CLAIM_DEADLINE_SECONDS)  # type: ignore[assignment]
        await self._reload([operation])
        return True

    async def fail_non_terminal_for_parent(
        self, parent: StepParent, error: str | None = None
    ) -> list[AgentOperation]:
        """Fail every pending or running operation of ``parent`` with ``PARENT_ENDED`` (critique E1).

        Called in the transaction that moves the task, backup or restore to a
        terminal state. Clearing the lease ids makes the agent stop the
        handlers at their next lease-scoped request.

        A running operation keeps its ``lease_expires_at``: the agent may run
        it until it notices, at the latest when the lease would have expired.
        ``may_still_run`` reads that state, so the deployment reservation stays
        until then (critique E1/E10). The error code is always
        ``PARENT_ENDED``: the check constraint ``ck_agentoperation_lease_expiry``
        refuses a kept lease expiry with any other code.
        """
        error_code = AgentOperationErrorCode.PARENT_ENDED.value
        result = await self.session.exec(
            select(AgentOperation)
            .where(_of_parent(parent), col(AgentOperation.status).in_(_NON_TERMINAL))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        operations = list(result.all())
        for operation in operations:
            was_running = operation.status == _RUNNING
            lease_expires_at = operation.lease_expires_at
            operation.status = AgentOperationStatusModel.FAILED
            operation.error_code = error_code
            operation.error = error
            self._finish(operation)
            if was_running:
                operation.lease_expires_at = lease_expires_at
        await self._reload(operations)
        return operations

    @staticmethod
    def _finish(operation: AgentOperation) -> None:
        operation.finished_at = db_now()  # type: ignore[assignment]
        operation.lease_id = None
        operation.lease_expires_at = None
