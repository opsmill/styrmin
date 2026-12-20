"""What a handler receives to run one agent operation.

A handler gets the validated arguments, a step reporter bound to the
operation's lease, and calls for the material it fetches under the lease. The
credential values it fetches are added to the operation's known secrets, so
every error, step and log line written about the operation is redacted with
them (FR-019).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from styrmin_backend.agent.redaction import redact
from styrmin_backend.agent.runtime.client import (
    AgentApiClient,
    AgentOperationCredentials,
    AgentOperationInput,
    AgentOperationLease,
    RecoveryDecision,
)
from styrmin_backend.agent.steps.reporter import StepReporter


@dataclass
class OperationContext:
    """One claimed operation, as its handler sees it."""

    client: AgentApiClient
    lease: AgentOperationLease
    arguments: BaseModel
    reporter: StepReporter
    #: Credential values of this operation. Grows as the handler fetches credentials.
    known_secrets: set[str] = field(default_factory=set)

    @property
    def operation_id(self) -> UUID:
        return self.lease.operation_id

    @property
    def lease_id(self) -> UUID:
        return self.lease.lease_id

    def redact(self, text: str) -> str:
        """``text`` redacted with this operation's known credential values."""
        return redact(text, self.known_secrets)

    async def credentials(self) -> AgentOperationCredentials:
        """The operation's credentials; their values are redacted from then on."""
        found = await self.client.credentials(self.operation_id, self.lease_id)
        self.known_secrets.update(found.values())
        return found

    async def operation_input(self) -> AgentOperationInput:
        """The instance, hook source and bodies the operation needs, read under the lease."""
        return await self.client.operation_input(self.operation_id, self.lease_id)

    async def checkpoint(self, name: str) -> None:
        """Record checkpoint ``name`` before the work it names starts (research R5)."""
        await self.client.record_checkpoint(self.operation_id, self.lease_id, name)

    async def observe(self, facts: dict[str, Any]) -> RecoveryDecision:
        """Report what a resumed operation sees; the server decides how it goes on."""
        return await self.client.observe(self.operation_id, self.lease_id, facts)
