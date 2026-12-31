"""Execute one agent operation with the registered handlers."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from styrmin_backend.domain.agent_operations import AgentOperationKind
from tests.helpers.agent_api import FakeAgentApi
from tests.helpers.agent_api import run_operation as execute

from .velero_fakes import FakeCluster, fake_velero_cluster


class OperationRun:
    """Executes operations against one in-memory agent API."""

    def __init__(self) -> None:
        self.api = FakeAgentApi()

    async def __call__(
        self, kind: AgentOperationKind, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        return await execute(self.api, kind, arguments)

    async def resume(
        self,
        kind: AgentOperationKind,
        arguments: dict[str, Any],
        checkpoint: str | None,
    ) -> dict[str, Any]:
        """Run the operation as a second attempt that stopped at ``checkpoint``."""
        return await execute(self.api, kind, arguments, attempt=2, stage=checkpoint)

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
