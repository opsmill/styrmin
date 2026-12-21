"""The lease rules of the agent API (specs/agent-without-prefect, contracts/agent-api.graphql).

Every call that names an operation and a lease first checks, under a row lock,
that the operation is ``running``, that the lease id matches and that
``lease_expires_at`` is later than the database's ``now()``. Any other case
raises ``AgentLeaseInvalidError`` (FR-018), and the agent stops the handler.

Two rules make the agent unable to reach outside its operation:

- A step is always recorded on the operation's own task, backup or restore. The
  request carries a step key, never a parent.
- A child task always acts on the operation's own deployment (FR-008). The
  request carries no deployment.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any
from uuid import UUID

import pydantic
from loguru import logger

from styrmin_backend.agent.redaction import redact
from styrmin_backend.domain.agent_operations import (
    AgentOperationErrorCode,
    AgentOperationKind,
    AgentOperationStatus,
    RecoveryDecision,
    RecoveryObservation,
    VeleroBackupObservation,
    UpgradeInstanceArguments,
    VeleroRestoreArguments,
    VeleroRestoreObservation,
)
from styrmin_backend.domain.models import StepEvent, StepKind, Task
from styrmin_backend.services.agent_operations import recovery
from styrmin_backend.services.exceptions import (
    AgentLeaseInvalidError,
    DeploymentScopeViolationError,
    TaskNotFoundError,
    ValidationError,
)
from styrmin_backend.services.steps.exceptions import (
    InvalidStartingStepError,
    StepNotFoundError,
)
from styrmin_backend.services.steps.recorder import StepRecord, record_event

if TYPE_CHECKING:
    from styrmin_backend.db.models import AgentOperation
    from styrmin_backend.services.unit_of_work import UnitOfWork

#: Longest ``holder`` (agent pod name) the server records.
MAX_HOLDER_LENGTH = 253
#: Longest error code the agent may send.
MAX_ERROR_CODE_LENGTH = 64

_OBSERVATION_MODELS: dict[AgentOperationKind, type[pydantic.BaseModel]] = {
    AgentOperationKind.VELERO_BACKUP: VeleroBackupObservation,
    AgentOperationKind.VELERO_RESTORE: VeleroRestoreObservation,
}


class AgentChildRequestKind(str, Enum):
    """The primitives a hook may ask the server to start as a child task."""

    STOP_COMPONENTS = "stop_components"
    START_COMPONENTS = "start_components"
    APPLY_TARGET_VERSION = "apply_target_version"


@dataclass(frozen=True)
class ChildTaskStarted:
    """The answer to a child task request. ``started`` is false when nothing changed."""

    task_id: UUID | None
    started: bool


@dataclass(frozen=True)
class AgentStepRecord:
    """A step event from the agent. It names no parent: the operation gives it."""

    key: str
    event: StepEvent
    name: str | None = None
    kind: StepKind | None = None
    error: str | None = None
    output: str | None = None
    output_truncated: bool = False
    occurred_at: datetime | None = None


def kind_of(operation: AgentOperation) -> AgentOperationKind:
    return AgentOperationKind(operation.kind.value)


async def require_lease(
    operation_id: UUID, lease_id: UUID, uow: UnitOfWork
) -> AgentOperation:
    """The operation, locked, when ``lease_id`` is its valid lease.

    Call inside ``async with uow``. Raises ``AgentLeaseInvalidError`` when the
    operation is not running, the lease id differs or the lease has expired.
    """
    operation = await uow.agent_operations.get_under_lease(operation_id, lease_id)
    if operation is None:
        raise AgentLeaseInvalidError(operation_id)
    return operation


def _redact(text: str | None) -> str | None:
    return None if text is None else redact(text)


async def claim(
    top_level_capacity: int, holder: str, uow: UnitOfWork
) -> list[AgentOperation]:
    """Claim the oldest pending operations for the agent pod ``holder`` (research R6).

    Child operations are returned whatever ``top_level_capacity`` is.
    """
    if top_level_capacity < 0:
        raise ValidationError("topLevelCapacity cannot be negative")
    if not holder or len(holder) > MAX_HOLDER_LENGTH:
        raise ValidationError(
            f"holder must be 1 to {MAX_HOLDER_LENGTH} characters long"
        )
    async with uow:
        claimed = await uow.agent_operations.claim(top_level_capacity, holder)
        await uow.commit()
    for operation in claimed:
        logger.info(
            "Agent {} claimed {} operation {} (attempt {})",
            holder,
            operation.kind.value,
            operation.id,
            operation.attempt,
        )
    return claimed


async def renew(operation_id: UUID, lease_id: UUID, uow: UnitOfWork) -> datetime:
    """Extend a valid lease and return its new expiry. An expired lease is refused."""
    async with uow:
        operation = await uow.agent_operations.renew(operation_id, lease_id)
        if operation is None or operation.lease_expires_at is None:
            raise AgentLeaseInvalidError(operation_id)
        await uow.commit()
        expires_at = operation.lease_expires_at
    # SQLite returns naive datetimes; every stored time is UTC.
    return expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)


async def complete(
    operation_id: UUID,
    lease_id: UUID,
    *,
    succeeded: bool,
    uow: UnitOfWork,
    result: Any = None,
    error: str | None = None,
    error_code: str | None = None,
) -> AgentOperationStatus:
    """Move the running operation to ``succeeded`` or ``failed`` and clear its lease.

    A successful result is validated against the kind's result model. The
    error is redacted again on the server (FR-019).
    """
    if error_code is not None and (
        not error_code
        or len(error_code) > MAX_ERROR_CODE_LENGTH
        or not error_code.replace("_", "").isalnum()
        or not error_code.isupper()
    ):
        raise ValidationError(
            "errorCode must be an upper-case code such as HANDLER_ERROR"
        )
    async with uow:
        try:
            operation = await uow.agent_operations.complete(
                operation_id,
                lease_id,
                succeeded=succeeded,
                result=result,
                error_code=None if succeeded else error_code,
                error=None if succeeded else _redact(error),
            )
        except pydantic.ValidationError as exc:
            # Sending the same result again cannot succeed, so the operation
            # fails now with the reason, rather than with AGENT_LOST once the
            # agent has given up and its lease has expired.
            operation = await uow.agent_operations.complete(
                operation_id,
                lease_id,
                succeeded=False,
                error_code=AgentOperationErrorCode.INVALID_RESULT.value,
                error=_redact(
                    "The agent completed the operation with a result that does "
                    f"not match the operation's result model: {exc}"
                ),
            )
        if operation is None:
            raise AgentLeaseInvalidError(operation_id)
        await uow.commit()
        status = AgentOperationStatus(operation.status.value)
    logger.info(
        "Agent operation {} ({}) {}{}",
        operation_id,
        operation.kind.value,
        status.value,
        f" with {operation.error_code}" if operation.error_code else "",
    )
    return status


async def record_checkpoint(
    operation_id: UUID, lease_id: UUID, checkpoint: str, uow: UnitOfWork
) -> None:
    """Store a write-ahead checkpoint (research R5). Returns once it is committed."""
    async with uow:
        operation = await uow.agent_operations.record_checkpoint(
            operation_id, lease_id, checkpoint
        )
        if operation is None:
            raise AgentLeaseInvalidError(operation_id)
        await uow.commit()


def _parse_observation(
    kind: AgentOperationKind, facts: dict[str, Any]
) -> RecoveryObservation:
    model = _OBSERVATION_MODELS.get(kind)
    if model is None:
        raise ValidationError(f"{kind.value} operations are not resumed")
    try:
        observation = model.model_validate(
            {key: value for key, value in facts.items() if key != "kind"}
        )
    except pydantic.ValidationError as exc:
        raise ValidationError(f"The observed facts are not valid: {exc}") from exc
    assert isinstance(observation, VeleroBackupObservation | VeleroRestoreObservation)
    return observation


async def observe(
    operation_id: UUID, lease_id: UUID, facts: dict[str, Any], uow: UnitOfWork
) -> RecoveryDecision:
    """Decide how a resumed operation goes on, from what the agent observed (research R5).

    A ``fail`` decision fails the operation with ``RECOVERY_AMBIGUOUS`` and
    clears its lease, in the same transaction.
    """
    async with uow:
        operation = await require_lease(operation_id, lease_id, uow)
        kind = kind_of(operation)
        observation = _parse_observation(kind, facts)
        in_place = True
        if kind is AgentOperationKind.VELERO_RESTORE:
            in_place = VeleroRestoreArguments.model_validate(
                operation.arguments
            ).in_place
        decision = recovery.decide(kind, operation.checkpoint, observation, in_place)
        logger.info(
            "Agent operation {} ({}) attempt {} at checkpoint {} observed {}: {}",
            operation.id,
            kind.value,
            operation.attempt,
            operation.checkpoint,
            observation.model_dump(mode="json"),
            (
                f"continue from {decision.continue_from}"
                if decision.continue_from
                else f"fail: {decision.fail}"
            ),
        )
        if decision.fail is not None:
            await uow.agent_operations.fail(
                operation,
                AgentOperationErrorCode.RECOVERY_AMBIGUOUS.value,
                decision.fail,
            )
        await uow.commit()
    return decision


async def record_step(
    operation_id: UUID, lease_id: UUID, record: AgentStepRecord, uow: UnitOfWork
) -> UUID:
    """Record a step on the operation's own task, backup or restore; returns the step id.

    The step rules are those of ``recordStep``. Error and output are redacted.
    """
    async with uow:
        operation = await require_lease(operation_id, lease_id, uow)
        if (
            operation.task_id is None
            and operation.backup_id is None
            and operation.restore_id is None
        ):
            raise ValidationError(
                f"Agent operation {operation.id} has no task, backup or restore "
                "to record steps on"
            )
        # ``record_event`` commits, which also releases the row lock.
        step = await record_event(
            StepRecord(
                event=record.event,
                task_id=operation.task_id,
                backup_id=operation.backup_id,
                restore_id=operation.restore_id,
                key=record.key,
                name=record.name,
                kind=record.kind,
                error=_redact(record.error),
                output=_redact(record.output),
                output_truncated=record.output_truncated,
                occurred_at=record.occurred_at,
            ),
            uow,
        )
    return step.id


async def get_task(
    operation_id: UUID, lease_id: UUID, task_id: UUID, uow: UnitOfWork
) -> Task:
    """Read a task of the operation's deployment, for a hook that waits on a child task."""
    async with uow:
        operation = await require_lease(operation_id, lease_id, uow)
        task = await uow.tasks.find(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task with id {task_id} not found.")
        if operation.deployment_id is None or task.deployment_id != (
            operation.deployment_id
        ):
            raise DeploymentScopeViolationError(
                f"Task {task_id} does not belong to the deployment of agent "
                f"operation {operation.id}"
            )
        await uow.commit()
        return task


async def _check_hook_step(
    operation: AgentOperation, step_id: UUID, uow: UnitOfWork
) -> None:
    """The step that starts a child task must be a step of the operation's own task."""
    step = await uow.steps.get(step_id)
    if step is None:
        raise StepNotFoundError(f"Step with id {step_id} not found.")
    if operation.task_id is None or step.task_id != operation.task_id:
        raise InvalidStartingStepError(
            f"Step {step_id} is not a step of the task of agent operation "
            f"{operation.id}"
        )


async def _target_version_applied(
    operation: AgentOperation, target_version: str, uow: UnitOfWork
) -> bool:
    """Whether the deployment's version already is ``target_version`` (T059).

    In an upgrade operation the server set the deployment's version and active
    instance to the target before the operation started, so the version is
    always applied there: the agent writes the target instance in the cluster
    itself, unless a child task of a hook wrote a later instance first
    (research R8). Calling ``update_deployment_version`` would then change
    nothing, or bind a newer driver build in the middle of the upgrade.

    Raises:
        ValidationError: An upgrade operation asks for another version than the
            one it upgrades to.
    """
    if kind_of(operation) is AgentOperationKind.UPGRADE_INSTANCE:
        upgrade = UpgradeInstanceArguments.model_validate(operation.arguments)
        if target_version != upgrade.target_version:
            raise ValidationError(
                f"upgrade_deployment_version was called with version "
                f"{target_version!r}, but the hook upgrades to "
                f"{upgrade.target_version!r}"
            )
    assert operation.deployment_id is not None
    deployment = await uow.deployments.find(id=operation.deployment_id)
    return deployment is not None and deployment.application_version == target_version


async def start_child_task(
    operation_id: UUID,
    lease_id: UUID,
    *,
    step_id: UUID,
    kind: AgentChildRequestKind,
    uow: UnitOfWork,
    components: list[str] | None = None,
    target_version: str | None = None,
) -> ChildTaskStarted:
    """Start a child task for a hook primitive, on the operation's own deployment (FR-008).

    The task is started by ``step_id``, which must be a step of the operation's
    task. ``STOP_COMPONENTS`` and ``START_COMPONENTS`` always start a task.
    ``APPLY_TARGET_VERSION`` returns ``started=false`` when the deployment's
    version already is the target (:func:`_target_version_applied`), and
    otherwise when ``update_deployment_version`` finds nothing to change.
    """
    # Imported here: the deployment services import the reconciliation flows.
    from styrmin_backend.services.deployment import update_deployment_version
    from styrmin_backend.services.primitives import start_components, stop_components

    async with uow:
        operation = await require_lease(operation_id, lease_id, uow)
        deployment_id = operation.deployment_id
        if deployment_id is None:
            raise DeploymentScopeViolationError(
                f"Agent operation {operation.id} acts on no deployment"
            )
        await _check_hook_step(operation, step_id, uow)

        task: Task | None
        if kind in (
            AgentChildRequestKind.STOP_COMPONENTS,
            AgentChildRequestKind.START_COMPONENTS,
        ):
            if not components:
                raise ValidationError(f"{kind.name} needs at least one component")
            primitive = (
                stop_components
                if kind is AgentChildRequestKind.STOP_COMPONENTS
                else start_components
            )
            task = await primitive(
                deployment_id=deployment_id,
                components=components,
                uow=uow,
                started_by_step_id=step_id,
            )
        else:
            if not target_version:
                raise ValidationError("APPLY_TARGET_VERSION needs a targetVersion")
            if await _target_version_applied(operation, target_version, uow):
                logger.info(
                    "Agent operation {} asked to apply version {} of deployment {}, "
                    "which is already its version: no child task started",
                    operation.id,
                    target_version,
                    deployment_id,
                )
                return ChildTaskStarted(task_id=None, started=False)
            task = await update_deployment_version(
                deployment_id=deployment_id,
                version=target_version,
                uow=uow,
                started_by_step_id=step_id,
            )
    return ChildTaskStarted(
        task_id=None if task is None else task.id, started=task is not None
    )
