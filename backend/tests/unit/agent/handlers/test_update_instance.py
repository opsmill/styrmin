"""The ``update_instance`` handler (specs/agent-without-prefect T042).

The handler fetches the instance under its lease, writes the StyrminDeployment
with the instance's sequence and writes the service aliases, reading the
environment's services with the agent client and without Prefect.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from styrmin_backend.agent.runtime.client import AgentOperationInput
from styrmin_backend.agent.handlers import styrmin_deployment_write
from styrmin_backend.agent.handlers.styrmin_deployment_write import KeptInstance
from styrmin_backend.agent.tasks import service_aliases
from styrmin_backend.context.models.config import (
    ClusterConfig,
    DeploymentConfig,
    EnvironmentConfig,
    ResolvedConfig,
)
from styrmin_backend.context.models.contexts import (
    ApplicationContext,
    ClusterContext,
    DeploymentContext,
    EnvironmentContext,
    GlobalContext,
    InstanceContext,
)
from styrmin_backend.context.models.helm import ChartInfo, HelmInfo, RepositoryInfo
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.operator.config import ANNOTATION_INSTANCE_SEQUENCE

from .conftest import OperationRun

KIND = AgentOperationKind.UPDATE_INSTANCE
ENVIRONMENT_ID = str(uuid4())


def _context() -> GlobalContext:
    deployment_id = uuid4()
    return GlobalContext(
        cluster=ClusterContext(config=ClusterConfig()),
        environment=EnvironmentContext(name="env", config=EnvironmentConfig()),
        deployment=DeploymentContext(config=DeploymentConfig()),
        instance=InstanceContext(
            config=ResolvedConfig(),
            deployment_id=deployment_id,
            namespace=f"styrmin-{deployment_id}",
            release_reference=f"styrmin-{deployment_id}",
        ),
        app=ApplicationContext(
            name="test-app",
            version="1.0.0",
            helm=HelmInfo(
                chart=ChartInfo(
                    id=uuid4(), name="chart", version="0.1.0", values_template=""
                ),
                repository=RepositoryInfo(id=uuid4(), url="https://example.com"),
            ),
        ),
        labels={"environment_id": ENVIRONMENT_ID},
    )


class Cluster:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.kept: KeptInstance | None = None
        self.alias_writes: list[list[dict]] = []
        self.peer = str(uuid4())

    async def write(self, *, body: dict, namespace: str) -> KeptInstance | None:
        self.bodies.append(body)
        return self.kept

    async def write_aliases(self, aliases: list[dict], stale: Any = None) -> None:
        self.alias_writes.append(aliases)


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> Cluster:
    fake = Cluster()
    monkeypatch.setattr(
        styrmin_deployment_write, "apply_kubernetes_namespace", AsyncMock()
    )
    monkeypatch.setattr(
        styrmin_deployment_write, "apply_styrmin_deployment_crd", fake.write
    )
    monkeypatch.setattr(styrmin_deployment_write, "create_event", AsyncMock())
    monkeypatch.setattr(
        service_aliases, "find_stale_service_aliases", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(service_aliases, "write_service_aliases", fake.write_aliases)
    # The action token is not used: the services are read with the agent client.
    return fake


@pytest.fixture
def run(run_operation: OperationRun, cluster: Cluster) -> OperationRun:
    context = _context()
    run_operation.api.input_value = AgentOperationInput(
        instance=context.model_dump(mode="json"), instance_sequence=7
    )
    run_operation.api.services = {
        ENVIRONMENT_ID: [
            {"resolved_name": "intent", "deployment_id": cluster.peer},
        ]
    }
    return run_operation


async def test_writes_the_resource_and_the_aliases_as_steps(
    run: OperationRun, cluster: Cluster
) -> None:
    completion = await run(KIND, {"instance_id": str(uuid4())})

    assert completion == {**completion, "succeeded": True, "error": None}
    assert run.step_events() == [
        ("STARTED", "resource:styrmindeployment"),
        ("SUCCEEDED", "resource:styrmindeployment"),
        ("STARTED", "resource:service-aliases"),
        ("SUCCEEDED", "resource:service-aliases"),
    ]
    (body,) = cluster.bodies
    assert body["metadata"]["annotations"][ANNOTATION_INSTANCE_SEQUENCE] == "7"
    # The peer listed by the server gets an alias in this deployment's namespace.
    (aliases,) = cluster.alias_writes
    assert [alias["metadata"]["name"] for alias in aliases] == ["intent"]
    assert run.api.service_reads == [ENVIRONMENT_ID]


async def test_a_later_instance_on_the_resource_skips_the_aliases(
    run: OperationRun, cluster: Cluster
) -> None:
    cluster.kept = KeptInstance(instance_id="later", sequence=9, resource_uid="uid")

    completion = await run(KIND, {"instance_id": str(uuid4())})

    assert completion["succeeded"] is True
    assert run.step_events() == [
        ("STARTED", "resource:styrmindeployment"),
        ("OUTPUT", "resource:styrmindeployment"),
        ("SUCCEEDED", "resource:styrmindeployment"),
    ]
    assert cluster.alias_writes == []


async def test_a_missing_instance_fails_the_operation(
    run_operation: OperationRun, cluster: Cluster
) -> None:
    completion = await run_operation(KIND, {"instance_id": str(uuid4())})

    assert completion["succeeded"] is False
    assert completion["error_code"] == "INSTANCE_INPUT_MISSING"
    assert cluster.bodies == []


async def test_a_failed_service_read_falls_back_to_the_context(
    run: OperationRun, cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        run.api, "environment_services", AsyncMock(side_effect=RuntimeError("down"))
    )

    completion = await run(KIND, {"instance_id": str(uuid4())})

    assert completion["succeeded"] is True
    assert cluster.alias_writes == []
