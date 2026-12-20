"""Record the steps of an agent operation through ``recordAgentOperationStep``.

``StepReporter`` writes the steps of one agent operation, under the operation's
lease, with the agent identity. The server takes the step parent (task, backup
or restore) from the operation, never from the agent. A failed write logs a
warning and never fails the work (019 research D2), except a lost lease: then
the reporter raises :class:`~styrmin_backend.agent.runtime.client.LeaseLost`
and writes nothing more (FR-018).

``StepRecorder`` is the interface shared with ``LegacyStepReporter``, which
the Prefect flows still on the user work pool use until they are removed
(T086).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from loguru import logger

from styrmin_backend.agent.redaction import redact
from styrmin_backend.agent.runtime.client import LeaseLost
from styrmin_backend.domain.models import StepEvent, StepKind

if TYPE_CHECKING:
    from styrmin_backend.agent.runtime.client import AgentApiClient


class StepReportError(Exception):
    """The API answered a step write with GraphQL errors."""


@dataclass
class ReportedStep:
    """A step opened by ``StepRecorder.step``."""

    key: str
    #: The server's id for the step; None in no-op mode or when the write failed.
    id: UUID | None = None


def format_exception(exc: BaseException) -> str:
    """``<type name>: <message>``, the form the steps of Prefect flows recorded."""
    return f"{type(exc).__name__}: {exc}"


class StepRecorder(ABC):
    """Writes step events for one parent. Subclasses choose how an event is sent."""

    @property
    @abstractmethod
    def enabled(self) -> bool:
        """False when the recorder writes nothing."""

    @abstractmethod
    async def _send(
        self,
        event: StepEvent,
        *,
        key: str | None = None,
        step_id: UUID | None = None,
        fields: dict[str, Any] | None = None,
        at: datetime | None = None,
    ) -> UUID | None:
        """Send one event; returns the step id, or None when it was not written."""

    @asynccontextmanager
    async def step(
        self, key: str, name: str, kind: StepKind
    ) -> AsyncIterator[ReportedStep]:
        """Record the block as a step: started, then succeeded, or failed and re-raised."""
        step = ReportedStep(key=key)
        step.id = await self.start_step(key, name, kind)
        try:
            yield step
        except Exception as exc:
            await self._send(
                StepEvent.FAILED,
                key=key,
                step_id=step.id,
                fields={"error": format_exception(exc)},
            )
            raise
        await self._send(StepEvent.SUCCEEDED, key=key, step_id=step.id)

    async def start_step(
        self, key: str, name: str, kind: StepKind, *, at: datetime | None = None
    ) -> UUID | None:
        """Record ``STARTED`` for a step of this parent; returns its id, or None when not written."""
        return await self._send(
            StepEvent.STARTED,
            key=key,
            fields={"name": name, "kind": kind.name},
            at=at,
        )

    async def succeed_step(
        self, key: str, *, at: datetime | None = None
    ) -> UUID | None:
        """Record ``SUCCEEDED`` for a step of this parent that was opened earlier."""
        return await self._send(StepEvent.SUCCEEDED, key=key, at=at)

    async def record_output(
        self, step_id: UUID | None, output: str, truncated: bool
    ) -> None:
        """Store the end of a command's output on a step (``OUTPUT``)."""
        if step_id is None:
            logger.info("Command output not recorded: no step to record it on")
            return
        await self._send(
            StepEvent.OUTPUT,
            step_id=step_id,
            fields={"output": output, "outputTruncated": truncated},
        )

    async def fail_step(
        self,
        key: str,
        error: str,
        output: str | None = None,
        *,
        output_truncated: bool = False,
        at: datetime | None = None,
    ) -> UUID | None:
        """Record ``FAILED`` for a step of this parent that was opened earlier."""
        fields: dict[str, Any] = {"error": error}
        if output is not None:
            fields |= {"output": output, "outputTruncated": output_truncated}
        return await self._send(StepEvent.FAILED, key=key, fields=fields, at=at)


class StepReporter(StepRecorder):
    """Writes the steps of one agent operation under its lease.

    ``known_secrets`` is the live collection of the operation's credential
    values; every error and output is redacted with it before it is sent
    (FR-019). The collection may grow while the operation runs.
    """

    def __init__(
        self,
        client: AgentApiClient,
        operation_id: UUID,
        lease_id: UUID,
        *,
        known_secrets: Collection[str] = (),
    ) -> None:
        self._client = client
        self.operation_id = operation_id
        self.lease_id = lease_id
        self._known_secrets = known_secrets
        self._lease_lost = False
        #: The key of each step this reporter wrote, by step id.
        self._keys: dict[UUID, str] = {}

    @property
    def enabled(self) -> bool:
        return not self._lease_lost

    async def _send(
        self,
        event: StepEvent,
        *,
        key: str | None = None,
        step_id: UUID | None = None,
        fields: dict[str, Any] | None = None,
        at: datetime | None = None,
    ) -> UUID | None:
        if self._lease_lost:
            return None
        if not key and step_id is not None:
            key = self._keys.get(step_id)
        if not key:
            logger.warning(
                "Could not record {} for step {}: the agent API addresses steps by key",
                event.name,
                step_id,
            )
            return None
        fields = fields or {}
        kind = fields.get("kind")
        try:
            recorded = await self._client.record_step(
                self.operation_id,
                self.lease_id,
                key=key,
                event=event,
                name=fields.get("name"),
                kind=StepKind[kind] if kind else None,
                error=self._redact(fields.get("error")),
                output=self._redact(fields.get("output")),
                output_truncated=bool(fields.get("outputTruncated", False)),
                occurred_at=at or datetime.now(UTC),
            )
        except LeaseLost:
            self._lease_lost = True
            raise
        except Exception as exc:  # noqa: BLE001 - a step write never fails the work (D2)
            logger.warning(
                "Could not record {} for step {}: {}",
                event.name,
                key,
                self._redact(str(exc)),
            )
            return None
        self._keys[recorded] = key
        return recorded

    def _redact(self, text: str | None) -> str | None:
        return None if text is None else redact(text, self._known_secrets)
