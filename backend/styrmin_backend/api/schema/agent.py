"""The agent API: the queries and mutations only the ``styrmin-agent`` user calls.

See ``specs/agent-without-prefect/contracts/agent-api.graphql``. Every field
requires ``RequiresRole(READ_ONLY)`` and ``IsAgentServiceAccount``; the protocol
header is checked when the request context is built. Every field that takes an
operation id and a lease id is refused with ``AGENT_LEASE_INVALID`` unless the
lease is valid (FR-018).

``Query`` and ``Mutation`` inherit the fields of ``AgentQuery`` and
``AgentMutation``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import strawberry
from strawberry.permission import PermissionExtension

from styrmin_backend.api.auth.permissions import IsAgentServiceAccount, RequiresRole
from styrmin_backend.api.definitions.step.model import StepEvent, StepKind
from styrmin_backend.api.scalars import JSON
from styrmin_backend.db.models import AgentOperation
from styrmin_backend.db.models import Role
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind as AgentOperationKindEntity,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationStatus as AgentOperationStatusEntity,
)
from styrmin_backend.domain.models import StepEvent as StepEventEntity
from styrmin_backend.domain.models import StepKind as StepKindEntity
from styrmin_backend.domain.models import TaskStatus as TaskStatusEntity
from styrmin_backend.services.agent_operations import leases
from styrmin_backend.services.agent_operations.credentials import (
    get_operation_credentials,
)
from styrmin_backend.services.agent_operations.inputs import build_operation_input
from styrmin_backend.services.agent_operations.leases import (
    AgentChildRequestKind as AgentChildRequestKindEntity,
)
from styrmin_backend.services.agent_operations.leases import AgentStepRecord
from styrmin_backend.services.agent_operations.status_targets import (
    list_agent_deployments,
)

AgentOperationKind = strawberry.enum(
    AgentOperationKindEntity, name="AgentOperationKind"
)
AgentOperationStatus = strawberry.enum(
    AgentOperationStatusEntity, name="AgentOperationStatus"
)
AgentChildRequestKind = strawberry.enum(
    AgentChildRequestKindEntity, name="AgentChildRequestKind"
)


def _agent_only() -> PermissionExtension:
    return PermissionExtension([RequiresRole(Role.READ_ONLY), IsAgentServiceAccount()])


def _utc(at: datetime) -> datetime:
    # SQLite returns naive datetimes; every stored time is UTC.
    return at if at.tzinfo else at.replace(tzinfo=UTC)


@strawberry.type
class AgentOperationLease:
    operation_id: UUID
    lease_id: UUID
    kind: AgentOperationKind
    deployment_id: UUID | None
    arguments: JSON = strawberry.field(
        description="Validated against the kind's arguments model. Holds no credentials (FR-017)."
    )
    attempt: int
    checkpoint: str | None = strawberry.field(
        description="Last acknowledged checkpoint. Set when an operation is resumed."
    )
    lease_expires_at: datetime
    counts_toward_capacity: bool = strawberry.field(
        description=(
            "False for the operation of a child task. The agent counts only the "
            "other operations against its limit on top-level operations."
        )
    )

    @classmethod
    def from_operation(cls, operation: AgentOperation) -> AgentOperationLease:
        assert operation.lease_id is not None and operation.lease_expires_at is not None
        return cls(
            operation_id=operation.id,
            lease_id=operation.lease_id,
            kind=AgentOperationKindEntity(operation.kind.value),
            deployment_id=operation.deployment_id,
            arguments=operation.arguments,
            attempt=operation.attempt,
            checkpoint=operation.checkpoint,
            lease_expires_at=_utc(operation.lease_expires_at),
            counts_toward_capacity=operation.counts_toward_capacity,
        )


@strawberry.input
class ClaimAgentOperationsInput:
    top_level_capacity: int = strawberry.field(
        description=(
            "Number of top-level operations the agent can start now. Child "
            "operations are returned whatever this value."
        )
    )
    holder: str = strawberry.field(description="Agent pod name, for diagnostics.")


@strawberry.input
class AgentOperationOutcomeInput:
    operation_id: UUID
    lease_id: UUID
    succeeded: bool
    result: JSON | None = strawberry.field(
        default=None,
        description="Validated against the kind's result model when succeeded is true.",
    )
    error: str | None = strawberry.field(
        default=None, description="Redacted by the agent and again by the server."
    )
    error_code: str | None = None


@strawberry.input
class AgentOperationCheckpointInput:
    operation_id: UUID
    lease_id: UUID
    checkpoint: str = strawberry.field(
        description=(
            "One of the kind's checkpoint names. Recorded before the work it names starts."
        )
    )


@strawberry.input
class AgentOperationObservationInput:
    operation_id: UUID
    lease_id: UUID
    facts: JSON = strawberry.field(description="Kind-specific observed facts.")


@strawberry.type
class RecoveryDecision:
    continue_from: str | None = strawberry.field(
        description="Stage to continue from, when the server allows the operation to continue."
    )
    fail_reason: str | None = strawberry.field(
        description="Reason to fail, when the server decides the state is ambiguous."
    )


@strawberry.input
class AgentStepInput:
    """A ``recordStep`` event without a parent: the parent is the operation's own."""

    operation_id: UUID
    lease_id: UUID
    key: str
    event: StepEvent
    name: str | None = strawberry.field(
        default=None,
        description="Required with STARTED when the step does not exist yet.",
    )
    kind: StepKind | None = None
    error: str | None = strawberry.field(
        default=None, description="Required with FAILED. Redacted by the server."
    )
    output: str | None = strawberry.field(
        default=None,
        description="Used with OUTPUT, and allowed with FAILED. Redacted by the server.",
    )
    output_truncated: bool = False
    occurred_at: datetime | None = strawberry.field(
        default=None,
        description="When the event happened, in the agent's clock. Defaults to the server's time.",
    )


@strawberry.input
class AgentChildTaskInput:
    operation_id: UUID
    lease_id: UUID
    step_id: UUID = strawberry.field(
        description="The hook step that starts the child task."
    )
    kind: AgentChildRequestKind
    components: list[str] | None = None
    target_version: str | None = None


@strawberry.type
class AgentChildTask:
    task_id: UUID | None
    started: bool = strawberry.field(
        description="False when the request changed nothing."
    )


@strawberry.type
class AgentOperationCredentials:
    access_key_id: str | None = strawberry.field(
        description="SYNC_BSL only: the storage location keys. Never stored on the operation."
    )
    secret_access_key: str | None
    env: list[JSON] | None = strawberry.field(
        description="RUN_JOB_COMMAND only: the job environment values."
    )


@strawberry.type(
    description=(
        "Material an operation needs that may hold user-provided values. Built "
        "from existing records on each request; never stored on the operation."
    )
)
class AgentOperationInput:
    instance: JSON | None = strawberry.field(
        description=(
            "Context of the instance the operation applies; the target for "
            "UPGRADE_INSTANCE."
        )
    )
    instance_sequence: int | None = strawberry.field(
        description=(
            "Sequence of the instance in ``instance``. The agent writes it on the "
            "StyrminDeployment, so a write never replaces a later instance."
        )
    )
    previous_instance: JSON | None = strawberry.field(
        description="UPGRADE_INSTANCE only: the instance active when the upgrade started."
    )
    actions_source: str | None = strawberry.field(
        description="Text of actions.py of the driver version, when the operation runs hooks."
    )
    velero_body: JSON | None = strawberry.field(
        description="VELERO_BACKUP and VELERO_RESTORE: the Velero object body."
    )
    counterpart_crd_body: JSON | None = strawberry.field(
        description="VELERO_RESTORE cross-target only: the counterpart StyrminDeployment body."
    )


@strawberry.type
class AgentDeploymentStatusTarget:
    id: UUID
    status: str
    active_instance_id: UUID | None


@strawberry.type
class AgentTaskState:
    id: UUID
    status: str
    error: str | None


@strawberry.type
class AgentQuery:
    @strawberry.field(
        description=(
            "Every live deployment, for the agent's status reporter. Replaces "
            "the agent's use of environments (issue #396)."
        ),
        extensions=[_agent_only()],
    )
    async def agent_deployments(
        self, info: strawberry.Info
    ) -> list[AgentDeploymentStatusTarget]:
        targets = await list_agent_deployments(info.context["uow"])
        return [
            AgentDeploymentStatusTarget(
                id=target.id,
                status=target.status.value,
                active_instance_id=target.active_instance_id,
            )
            for target in targets
        ]

    @strawberry.field(
        description=(
            "Read a task's state while a hook waits for a child task. Only "
            "tasks of the operation's deployment."
        ),
        extensions=[_agent_only()],
    )
    async def agent_task(
        self,
        operation_id: UUID,
        lease_id: UUID,
        task_id: UUID,
        info: strawberry.Info,
    ) -> AgentTaskState:
        task = await leases.get_task(
            operation_id, lease_id, task_id, info.context["uow"]
        )
        return AgentTaskState(
            id=task.id,
            status=task.status.value,
            error=task.message if task.status is TaskStatusEntity.FAILED else None,
        )

    @strawberry.field(
        description=(
            "Credentials of the running operation. Refused for kinds other "
            "than SYNC_BSL and RUN_JOB_COMMAND."
        ),
        extensions=[_agent_only()],
    )
    async def agent_operation_credentials(
        self, operation_id: UUID, lease_id: UUID, info: strawberry.Info
    ) -> AgentOperationCredentials:
        credentials = await get_operation_credentials(
            operation_id, lease_id, info.context["uow"]
        )
        return AgentOperationCredentials(
            access_key_id=credentials.access_key_id,
            secret_access_key=credentials.secret_access_key,
            env=credentials.env,
        )

    @strawberry.field(
        description="Input material of the running operation.",
        extensions=[_agent_only()],
    )
    async def agent_operation_input(
        self, operation_id: UUID, lease_id: UUID, info: strawberry.Info
    ) -> AgentOperationInput:
        built = await build_operation_input(operation_id, lease_id, info.context["uow"])
        return AgentOperationInput(
            instance=built.instance,
            instance_sequence=built.instance_sequence,
            previous_instance=built.previous_instance,
            actions_source=built.actions_source,
            velero_body=built.velero_body,
            counterpart_crd_body=built.counterpart_crd_body,
        )


@strawberry.type
class AgentMutation:
    @strawberry.mutation(
        description="Claims the oldest pending operations, with SELECT ... FOR UPDATE SKIP LOCKED.",
        extensions=[_agent_only()],
    )
    async def claim_agent_operations(
        self, input: ClaimAgentOperationsInput, info: strawberry.Info
    ) -> list[AgentOperationLease]:
        claimed = await leases.claim(
            input.top_level_capacity, input.holder, info.context["uow"]
        )
        return [AgentOperationLease.from_operation(operation) for operation in claimed]

    @strawberry.mutation(
        description="Extends the lease by 30 s. Refused once the lease has expired.",
        extensions=[_agent_only()],
    )
    async def renew_agent_operation_lease(
        self, operation_id: UUID, lease_id: UUID, info: strawberry.Info
    ) -> datetime:
        return await leases.renew(operation_id, lease_id, info.context["uow"])

    @strawberry.mutation(extensions=[_agent_only()])
    async def complete_agent_operation(
        self, input: AgentOperationOutcomeInput, info: strawberry.Info
    ) -> AgentOperationStatus:
        return await leases.complete(
            input.operation_id,
            input.lease_id,
            succeeded=input.succeeded,
            uow=info.context["uow"],
            result=input.result,
            error=input.error,
            error_code=input.error_code,
        )

    @strawberry.mutation(
        description="Write-ahead checkpoint. Returns when it is stored.",
        extensions=[_agent_only()],
    )
    async def record_agent_operation_checkpoint(
        self, input: AgentOperationCheckpointInput, info: strawberry.Info
    ) -> bool:
        await leases.record_checkpoint(
            input.operation_id, input.lease_id, input.checkpoint, info.context["uow"]
        )
        return True

    @strawberry.mutation(
        description=(
            "For a resumed operation: the agent reports what it sees and the "
            "server decides."
        ),
        extensions=[_agent_only()],
    )
    async def observe_agent_operation(
        self, input: AgentOperationObservationInput, info: strawberry.Info
    ) -> RecoveryDecision:
        decision = await leases.observe(
            input.operation_id, input.lease_id, dict(input.facts), info.context["uow"]
        )
        return RecoveryDecision(
            continue_from=decision.continue_from, fail_reason=decision.fail
        )

    @strawberry.mutation(
        description=(
            "Records a step on the operation's task, backup or restore and returns "
            "the step's id. The parent is taken from the operation, never from the "
            "input."
        ),
        extensions=[_agent_only()],
    )
    async def record_agent_operation_step(
        self, input: AgentStepInput, info: strawberry.Info
    ) -> UUID:
        return await leases.record_step(
            input.operation_id,
            input.lease_id,
            AgentStepRecord(
                key=input.key,
                event=StepEventEntity(input.event.value),
                name=input.name,
                kind=None if input.kind is None else StepKindEntity(input.kind.value),
                error=input.error,
                output=input.output,
                output_truncated=input.output_truncated,
                occurred_at=input.occurred_at,
            ),
            info.context["uow"],
        )

    @strawberry.mutation(
        description=(
            "Starts a child task for a hook's primitive. The deployment is the "
            "operation's own deployment, never an argument (FR-008)."
        ),
        extensions=[_agent_only()],
    )
    async def start_agent_child_task(
        self, input: AgentChildTaskInput, info: strawberry.Info
    ) -> AgentChildTask:
        started = await leases.start_child_task(
            input.operation_id,
            input.lease_id,
            step_id=input.step_id,
            kind=AgentChildRequestKindEntity(input.kind.value),
            uow=info.context["uow"],
            components=input.components,
            target_version=input.target_version,
        )
        return AgentChildTask(task_id=started.task_id, started=started.started)
