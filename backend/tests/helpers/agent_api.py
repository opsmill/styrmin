"""An in-memory agent API for tests of the agent's operation loop.

It stands in for ``AgentApiClient``: it hands out the leases a test queues,
and records every renewal, step and completion the agent sends.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from styrmin_backend.agent.runtime.client import (
    AgentChildTask,
    AgentOperationCredentials,
    AgentOperationInput,
    AgentOperationLease,
    AgentTaskState,
    LeaseLost,
    RecoveryDecision,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    AgentOperationStatus,
)
from styrmin_backend.domain.models import StepEvent, StepKind


def make_lease(
    kind: AgentOperationKind | None = AgentOperationKind.UPDATE_INSTANCE,
    *,
    arguments: dict[str, Any] | None = None,
    counts_toward_capacity: bool = True,
    kind_name: str | None = None,
    attempt: int = 1,
    checkpoint: str | None = None,
) -> AgentOperationLease:
    return AgentOperationLease(
        operation_id=uuid4(),
        lease_id=uuid4(),
        kind=kind,
        kind_name=kind_name or (kind.name if kind else "UNKNOWN"),
        deployment_id=uuid4(),
        arguments=({"instance_id": str(uuid4())} if arguments is None else arguments),
        lease_expires_at=datetime.now(UTC) + timedelta(seconds=30),
        counts_toward_capacity=counts_toward_capacity,
        attempt=attempt,
        checkpoint=checkpoint,
    )


class FakeAgentApi:
    """Records what the agent sends; answers with what the test queued."""

    def __init__(self) -> None:
        #: Each claim returns the next batch; an empty list when none is left.
        self.batches: list[list[AgentOperationLease]] = []
        #: The ``topLevelCapacity`` of each claim.
        self.capacities: list[int] = []
        self.renewals: list[UUID] = []
        self.completions: list[dict[str, Any]] = []
        self.steps: list[dict[str, Any]] = []
        self.lost: set[UUID] = set()
        self.credential_values = AgentOperationCredentials()
        #: What ``agentOperationInput`` returns.
        self.input_value = AgentOperationInput()
        #: The services ``environmentServices`` lists, by environment id.
        self.services: dict[str, list[dict[str, str]]] = {}
        #: The environment ids the agent read the services of.
        self.service_reads: list[str] = []
        #: Called before each renewal is answered.
        self.on_renew: Callable[[UUID], None] | None = None
        self.completed = asyncio.Event()
        #: The key of each step this API recorded, by step id.
        self.step_keys: dict[UUID, str] = {}
        #: What the agent did, in order: ``<EVENT> <step key>`` for each step
        #: event and ``child <KIND>`` for each child task request. Tests append
        #: their own entries, such as cluster writes.
        self.timeline: list[str] = []
        #: Each ``startAgentChildTask`` request: kind, step key, components, version.
        self.child_requests: list[dict[str, Any]] = []
        #: The child request kinds that start no task (``started=false``).
        self.unstarted_child_kinds: set[str] = {"APPLY_TARGET_VERSION"}
        #: Called with the kind of each child task that starts, before it is answered.
        self.on_child_task: Callable[[str], None] | None = None
        #: The status ``agentTask`` returns for every task.
        self.task_status = "success"
        self.task_error: str | None = None
        #: The checkpoints the agent recorded, in order.
        self.checkpoints: list[str] = []
        #: The facts of each ``observeAgentOperation`` request.
        self.observations: list[dict[str, Any]] = []
        #: What ``observeAgentOperation`` answers.
        self.decision = RecoveryDecision()
        #: Raised by every renewal when set (the server cannot be reached).
        self.renew_error: Exception | None = None
        #: Raised, first to last, by the next completions.
        self.complete_errors: list[Exception] = []
        #: Raised, first to last, by the next checkpoints.
        self.checkpoint_errors: list[Exception] = []
        #: Every completion request, including the ones that raised.
        self.complete_calls = 0
        self.checkpoint_calls = 0

    def _check(self, operation_id: UUID) -> None:
        if operation_id in self.lost:
            raise LeaseLost(operation_id)

    async def claim(
        self, top_level_capacity: int, holder: str
    ) -> list[AgentOperationLease]:
        self.capacities.append(top_level_capacity)
        return self.batches.pop(0) if self.batches else []

    async def renew(self, operation_id: UUID, lease_id: UUID) -> datetime:
        if self.on_renew is not None:
            self.on_renew(operation_id)
        self._check(operation_id)
        if self.renew_error is not None:
            raise self.renew_error
        self.renewals.append(operation_id)
        return datetime.now(UTC) + timedelta(seconds=30)

    async def complete(
        self,
        operation_id: UUID,
        lease_id: UUID,
        *,
        succeeded: bool,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        error_code: str | None = None,
    ) -> AgentOperationStatus:
        self._check(operation_id)
        self.complete_calls += 1
        if self.complete_errors:
            raise self.complete_errors.pop(0)
        self.completions.append(
            {
                "operation_id": operation_id,
                "succeeded": succeeded,
                "result": result,
                "error": error,
                "error_code": error_code,
            }
        )
        self.completed.set()
        return (
            AgentOperationStatus.SUCCEEDED if succeeded else AgentOperationStatus.FAILED
        )

    async def record_step(
        self,
        operation_id: UUID,
        lease_id: UUID,
        *,
        key: str,
        event: StepEvent,
        name: str | None = None,
        kind: StepKind | None = None,
        error: str | None = None,
        output: str | None = None,
        output_truncated: bool = False,
        occurred_at: datetime | None = None,
    ) -> UUID:
        self._check(operation_id)
        self.steps.append(
            {
                "operation_id": operation_id,
                "key": key,
                "event": event,
                "error": error,
                "output": output,
            }
        )
        self.timeline.append(f"{event.name} {key}")
        step_id = uuid4()
        self.step_keys[step_id] = key
        return step_id

    async def start_child_task(
        self,
        operation_id: UUID,
        lease_id: UUID,
        *,
        step_id: UUID,
        kind: str,
        components: list[str] | None = None,
        target_version: str | None = None,
    ) -> AgentChildTask:
        self._check(operation_id)
        self.child_requests.append(
            {
                "kind": kind,
                "step": self.step_keys.get(step_id),
                "components": components,
                "target_version": target_version,
            }
        )
        self.timeline.append(f"child {kind}")
        if kind in self.unstarted_child_kinds:
            return AgentChildTask(task_id=None, started=False)
        if self.on_child_task is not None:
            self.on_child_task(kind)
        return AgentChildTask(task_id=uuid4(), started=True)

    async def get_task(
        self, operation_id: UUID, lease_id: UUID, task_id: UUID
    ) -> AgentTaskState:
        self._check(operation_id)
        return AgentTaskState(
            id=task_id, status=self.task_status, error=self.task_error
        )

    async def credentials(
        self, operation_id: UUID, lease_id: UUID
    ) -> AgentOperationCredentials:
        self._check(operation_id)
        return self.credential_values

    async def operation_input(
        self, operation_id: UUID, lease_id: UUID
    ) -> AgentOperationInput:
        self._check(operation_id)
        return self.input_value

    async def environment_services(self, environment_id: str) -> list[dict[str, str]]:
        self.service_reads.append(environment_id)
        return self.services.get(environment_id, [])

    async def record_checkpoint(
        self, operation_id: UUID, lease_id: UUID, checkpoint: str
    ) -> None:
        self._check(operation_id)
        self.checkpoint_calls += 1
        if self.checkpoint_errors:
            raise self.checkpoint_errors.pop(0)
        self.checkpoints.append(checkpoint)
        self.timeline.append(f"checkpoint {checkpoint}")

    async def observe(
        self, operation_id: UUID, lease_id: UUID, facts: dict[str, Any]
    ) -> RecoveryDecision:
        self._check(operation_id)
        self.observations.append(facts)
        self.timeline.append("observe")
        return self.decision
