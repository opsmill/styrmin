"""A step recorder that keeps each step write as the ``recordStep`` input it would send."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from styrmin_backend.agent.steps.reporter import StepRecorder
from styrmin_backend.domain.models import StepEvent, StepParent


def _parent_variables(parent: StepParent) -> dict[str, str]:
    ids = {
        "taskId": parent.task_id,
        "backupId": parent.backup_id,
        "restoreId": parent.restore_id,
    }
    return {name: str(value) for name, value in ids.items() if value is not None}


class FakeStepApi(StepRecorder):
    """Gives one id per step key and logs ``(event, key)`` into ``events``.

    Each write is kept in ``records`` in the form of a ``recordStep`` input:
    addressed by step id when known, else by parent and key.
    """

    def __init__(self, events: list[tuple[Any, ...]], parent: StepParent) -> None:
        self.events = events
        self.parent = parent
        self.ids: dict[str, UUID] = {}
        self.records: list[dict] = []

    @property
    def enabled(self) -> bool:
        return True

    async def _send(
        self,
        event: StepEvent,
        *,
        key: str | None = None,
        step_id: UUID | None = None,
        fields: dict[str, Any] | None = None,
        at: datetime | None = None,
    ) -> UUID | None:
        address = (
            {"stepId": str(step_id)}
            if step_id is not None
            else {**_parent_variables(self.parent), "key": key}
        )
        record = {
            **address,
            "event": event.name,
            "occurredAt": (at or datetime.now(UTC)).isoformat(),
            **(fields or {}),
        }
        self.records.append(record)
        if step_id is not None:
            step_key = next(k for k, v in self.ids.items() if v == step_id)
        else:
            assert key is not None
            step_key = key
            self.ids.setdefault(step_key, uuid4())
        self.events.append((event.name, step_key))
        return self.ids[step_key]

    def started(self, key: str) -> dict:
        return next(
            r for r in self.records if r["event"] == "STARTED" and r.get("key") == key
        )

    def failed(self, key: str) -> dict:
        return next(
            r
            for r in self.records
            if r["event"] == "FAILED"
            and (r.get("key") == key or r.get("stepId") == str(self.ids[key]))
        )

    def record(self, event: str, key: str) -> dict:
        """The ``event`` record of step ``key``, addressed by key or by step id."""
        return next(
            r
            for r in self.records
            if r["event"] == event
            and (r.get("key") == key or r.get("stepId") == str(self.ids.get(key)))
        )
