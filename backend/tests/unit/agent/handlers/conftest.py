"""Run one agent operation through the operation loop with the registered handlers."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any, cast

import pytest

import styrmin_backend.agent.handlers  # noqa: F401 - registers the handlers
from styrmin_backend.agent.runtime.client import (
    AgentApiClient,
    AgentOperationLease,
)
from styrmin_backend.agent.runtime.loop import OperationLoop, registered_handlers
from styrmin_backend.domain.agent_operations import AgentOperationKind
from tests.helpers.agent_api import FakeAgentApi, make_lease

from .velero_fakes import FakeCluster, fake_velero_cluster


class OperationRun:
    """Claims one queued operation and runs it to its completion."""

    def __init__(self) -> None:
        self.api = FakeAgentApi()

    async def __call__(
        self, kind: AgentOperationKind, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._run(make_lease(kind, arguments=arguments))

    async def resume(
        self,
        kind: AgentOperationKind,
        arguments: dict[str, Any],
        checkpoint: str | None,
    ) -> dict[str, Any]:
        """Run the operation as a second attempt that stopped at ``checkpoint``."""
        return await self._run(
            make_lease(kind, arguments=arguments, attempt=2, checkpoint=checkpoint)
        )

    async def _run(self, lease: AgentOperationLease) -> dict[str, Any]:
        self.api.batches = [[lease]]
        loop = OperationLoop(
            cast(AgentApiClient, self.api),
            max_concurrent_operations=1,
            holder="agent-test",
            handlers=registered_handlers(),
        )
        tasks = await loop.claim_once()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
        (completion,) = self.api.completions
        return completion

    def step_events(self) -> list[tuple[str, str]]:
        return [(step["event"].name, step["key"]) for step in self.api.steps]


@pytest.fixture
def run_operation() -> OperationRun:
    return OperationRun()


@pytest.fixture
def cluster(run_operation: OperationRun) -> Iterator[FakeCluster]:
    """The Velero handlers on an in-memory cluster."""
    with fake_velero_cluster(run_operation.api) as fake:
        yield fake
