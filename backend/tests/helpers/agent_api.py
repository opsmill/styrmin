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
    AgentOperationCredentials,
    AgentOperationInput,
    AgentOperationLease,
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
        return uuid4()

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

    async def observe(
        self, operation_id: UUID, lease_id: UUID, facts: dict[str, Any]
    ) -> RecoveryDecision:
        self._check(operation_id)
        return RecoveryDecision()
