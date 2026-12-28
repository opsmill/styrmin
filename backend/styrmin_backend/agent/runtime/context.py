"""What a handler receives to run one agent operation.

A handler gets the validated arguments, a step reporter bound to the
operation's lease, and calls for the material it fetches under the lease. The
credential values it fetches are added to the operation's known secrets, so
every error, step and log line written about the operation is redacted with
them (FR-019).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from stafett import RunContext

from styrmin_backend.agent.redaction import redact
from styrmin_backend.agent.runtime.client import (
    AgentApiClient,
    AgentOperationCredentials,
    AgentOperationInput,
)
from styrmin_backend.agent.runtime.recovery import decide
from styrmin_backend.agent.steps.reporter import StepReporter
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RecoveryDecision,
    RecoveryObservation,
    VeleroRestoreArguments,
)

logger = logging.getLogger(__name__)


@dataclass
class OperationContext:
    """One agent operation, as its handler sees it."""

    client: AgentApiClient
    run: RunContext[Any]
    kind: AgentOperationKind
    arguments: BaseModel
    reporter: StepReporter
    #: Credential values of this operation. Grows as the handler fetches credentials.
    known_secrets: set[str] = field(default_factory=set)

    @property
    def operation_id(self) -> UUID:
        return UUID(self.run.run_id)

    @property
    def attempt(self) -> int:
        """1, and one more each time the operation is executed again after the agent was lost."""
        return self.run.attempt

    def redact(self, text: str) -> str:
        """``text`` redacted with this operation's known credential values."""
        return redact(text, self.known_secrets)

    async def credentials(self) -> AgentOperationCredentials:
        """The operation's credentials; their values are redacted from then on."""
        found = await self.client.credentials(self.operation_id, self.attempt)
        self.known_secrets.update(found.values())
        return found

    async def operation_input(self) -> AgentOperationInput:
        """The instance, hook source and bodies the operation needs, read under the lease."""
        return await self.client.operation_input(self.operation_id, self.attempt)

    async def checkpoint(self, name: str) -> None:
        """Save checkpoint ``name`` before the work it names starts (research R5).

        Returns when the server stored it. A short server outage is retried
        while the lease lasts.
        """
        await self.run.save_checkpoint({"stage": name})

    def observe(self, observation: RecoveryObservation) -> RecoveryDecision:
        """How a repeated operation goes on, from its checkpoint and what the cluster holds."""
        checkpoint = (self.run.checkpoint or {}).get("stage")
        in_place = (
            not isinstance(self.arguments, VeleroRestoreArguments)
            or self.arguments.in_place
        )
        decision = decide(self.kind, checkpoint, observation, in_place)
        logger.info(
            "Operation %s (%s) attempt %d at checkpoint %s observed %s: %s",
            self.operation_id,
            self.kind.value,
            self.attempt,
            checkpoint,
            observation.model_dump(mode="json"),
            decision.continue_from or f"fail: {decision.fail}",
        )
        return decision
