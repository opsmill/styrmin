"""Run agent operations in tests without a server and without Stafett's worker.

:class:`FakeAgentApi` stands in for ``AgentApiClient`` and records what the
agent sends. :class:`FakeRun` stands in for the ``RunContext`` of Stafett: it
holds the attempt and the checkpoint, and records each child that a hook starts.
:func:`run_operation` executes one operation with the registered handlers.
"""

from __future__ import annotations

import traceback
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, cast
from unittest.mock import patch
from uuid import UUID, uuid4

from stafett import RunContext

import styrmin_backend.agent.handlers  # noqa: F401 - registers the handlers
from styrmin_backend.agent.runtime import context as context_module
from styrmin_backend.agent.runtime import worker
from styrmin_backend.agent.runtime.client import (
    AgentOperationCredentials,
    AgentOperationInput,
    LeaseLost,
)
from styrmin_backend.domain.agent_operations import (
    ARGUMENTS_MODELS,
    AgentOperationKind,
    HookPrimitiveKind,
    RecoveryDecision,
)
from styrmin_backend.domain.models import StepEvent, StepKind
from styrmin_backend.orchestration.dispatch import _CODED_MESSAGE


class FakeAgentApi:
    """Records what the agent sends; answers with what the test set."""

    def __init__(self) -> None:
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
        #: The key of each step this API recorded, by step id.
        self.step_keys: dict[UUID, str] = {}
        #: What the agent did, in order: ``<EVENT> <step key>`` for each step
        #: event and ``child <KIND>`` for each child run. Tests append their own
        #: entries, such as cluster writes.
        self.timeline: list[str] = []
        #: Each child run of a hook: kind, step key, components, version.
        self.child_requests: list[dict[str, Any]] = []
        #: The hook primitives that start no task.
        self.unstarted_child_kinds: set[str] = {"APPLY_TARGET_VERSION"}
        #: Called with the kind of each child task that starts, before it is answered.
        self.on_child_task: Callable[[str], None] | None = None
        #: The checkpoints the agent saved, in order.
        self.checkpoints: list[str] = []
        #: What a repeated operation observed in the cluster.
        self.observations: list[dict[str, Any]] = []
        #: How each repeated operation went on.
        self.decisions: list[RecoveryDecision] = []
        #: Replaces the decision of ``agent.runtime.recovery``.
        self.decision: RecoveryDecision | None = None

    def _check(self, operation_id: UUID) -> None:
        if operation_id in self.lost:
            raise LeaseLost(operation_id)

    async def record_step(
        self,
        operation_id: UUID,
        attempt: int,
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
                "attempt": attempt,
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

    async def credentials(
        self, operation_id: UUID, attempt: int
    ) -> AgentOperationCredentials:
        self._check(operation_id)
        return self.credential_values

    async def operation_input(
        self, operation_id: UUID, attempt: int
    ) -> AgentOperationInput:
        self._check(operation_id)
        return self.input_value

    async def environment_services(self, environment_id: str) -> list[dict[str, str]]:
        self.service_reads.append(environment_id)
        return self.services.get(environment_id, [])


class FakeRun:
    """The part of ``stafett.RunContext`` that the agent uses."""

    def __init__(
        self, api: FakeAgentApi, *, attempt: int = 1, stage: str | None = None
    ) -> None:
        self._api = api
        self.run_id = str(uuid4())
        self.attempt = attempt
        self.checkpoint = None if stage is None else {"stage": stage}

    async def save_checkpoint(self, checkpoint: dict[str, str]) -> None:
        self.checkpoint = checkpoint
        self._api.checkpoints.append(checkpoint["stage"])
        self._api.timeline.append(f"checkpoint {checkpoint['stage']}")

    async def run(
        self,
        task: object,  # noqa: ARG002
        *,
        key: str,  # noqa: ARG002
        step_id: UUID,
        kind: HookPrimitiveKind,
        components: list[str] | None = None,
        target_version: str | None = None,
    ) -> bool:
        """Execute a hook primitive; ``False`` when it starts no task."""
        self._api.child_requests.append(
            {
                "kind": kind.name,
                "step": self._api.step_keys.get(step_id),
                "components": components,
                "target_version": target_version,
            }
        )
        self._api.timeline.append(f"child {kind.name}")
        if kind.name in self._api.unstarted_child_kinds:
            return False
        if self._api.on_child_task is not None:
            self._api.on_child_task(kind.name)
        return True


async def run_operation(
    api: FakeAgentApi,
    kind: AgentOperationKind,
    arguments: dict[str, Any],
    *,
    attempt: int = 1,
    stage: str | None = None,
) -> dict[str, Any]:
    """Execute one operation and return its outcome.

    ``attempt`` 2 and ``stage`` repeat an operation that the agent did not
    finish, from the checkpoint it had saved.
    """

    @asynccontextmanager
    async def client() -> AsyncIterator[FakeAgentApi]:
        yield api

    decide = context_module.decide

    def observed(
        kind: AgentOperationKind,
        checkpoint: str | None,
        observation: Any,
        in_place: bool,
    ) -> RecoveryDecision:
        api.observations.append(observation.model_dump(mode="json", exclude={"kind"}))
        api.timeline.append("observe")
        decision = api.decision or decide(kind, checkpoint, observation, in_place)
        api.decisions.append(decision)
        return decision

    run = FakeRun(api, attempt=attempt, stage=stage)
    outcome: dict[str, Any] = {
        "operation_id": UUID(run.run_id),
        "succeeded": True,
        "result": None,
        "error": None,
        "error_code": None,
        #: What Stafett sends to the server about the error.
        "traceback": None,
    }
    with (
        patch.object(worker, "AgentApiClient", client),
        patch.object(context_module, "decide", observed),
    ):
        try:
            result = await worker.execute_operation(
                cast(RunContext[Any], run),
                kind,
                ARGUMENTS_MODELS[kind].model_validate(arguments),
            )
            outcome["result"] = result.model_dump(mode="json")
        except worker.AgentOperationError as exc:
            coded = _CODED_MESSAGE.fullmatch(str(exc))
            assert coded is not None
            outcome |= {
                "succeeded": False,
                "error_code": coded.group(1),
                "error": coded.group(2),
                "traceback": "".join(traceback.format_exception(exc)),
            }
    api.completions.append(outcome)
    return outcome
