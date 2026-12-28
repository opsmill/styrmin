"""The agent API: the queries and mutations only the ``styrmin-agent`` user calls.

See ``specs/035-stafett-orchestration/contracts/agent-api.md``. Every field
requires ``RequiresRole(READ_ONLY)`` and ``IsAgentServiceAccount``; the protocol
header is checked when the request context is built. Every field that takes an
operation id and an attempt is refused with ``AGENT_LEASE_INVALID`` unless the
agent executes that attempt (FR-018). The agent receives its operations through
the Stafett worker API at ``/stafett``, not here.

``Query`` and ``Mutation`` inherit the fields of ``AgentQuery`` and
``AgentMutation``.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import strawberry
from strawberry.permission import PermissionExtension

from styrmin_backend.api.auth.permissions import IsAgentServiceAccount, RequiresRole
from styrmin_backend.api.definitions.step.model import StepEvent, StepKind
from styrmin_backend.api.scalars import JSON
from styrmin_backend.db.models import Role
from styrmin_backend.domain.models import StepEvent as StepEventEntity
from styrmin_backend.domain.models import StepKind as StepKindEntity
from styrmin_backend.services.agent_operations import leases
from styrmin_backend.services.agent_operations.credentials import (
    get_operation_credentials,
)
from styrmin_backend.services.agent_operations.inputs import build_operation_input
from styrmin_backend.services.agent_operations.leases import AgentStepRecord
from styrmin_backend.services.agent_operations.status_targets import (
    list_agent_deployments,
)


def _agent_only() -> PermissionExtension:
    return PermissionExtension([RequiresRole(Role.READ_ONLY), IsAgentServiceAccount()])


@strawberry.input
class AgentStepInput:
    """A ``recordStep`` event without a parent: the parent is the operation's own."""

    operation_id: UUID
    attempt: int = strawberry.field(
        description="The attempt of the operation that the agent executes."
    )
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
            "Credentials of the running operation. Refused for kinds other "
            "than SYNC_BSL and RUN_JOB_COMMAND."
        ),
        extensions=[_agent_only()],
    )
    async def agent_operation_credentials(
        self, operation_id: UUID, attempt: int, info: strawberry.Info
    ) -> AgentOperationCredentials:
        credentials = await get_operation_credentials(
            operation_id, attempt, info.context["uow"]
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
        self, operation_id: UUID, attempt: int, info: strawberry.Info
    ) -> AgentOperationInput:
        built = await build_operation_input(operation_id, attempt, info.context["uow"])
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
            input.attempt,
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
