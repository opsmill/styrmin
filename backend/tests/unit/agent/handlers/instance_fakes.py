"""A fake cluster and real Monty for the tests of the instance handlers that run hooks.

The hooks run in a real Monty pool with the real primitives. Only the cluster is
fake: the StyrminDeployment, the component profiles, the action Jobs and the
service aliases. Each write is added to the fake agent API's ``timeline``, next
to the step events and the child task requests, so a test reads the order of
everything the handler did.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from styrmin_backend.agent import profiles
from styrmin_backend.agent.actions import monty_host
from styrmin_backend.agent.actions.monty_host import MontyHost
from styrmin_backend.agent.profiles import ComponentProfile, InstanceProfile
from styrmin_backend.agent.service.kubernetes import job_logs, styrmin_deployment
from styrmin_backend.agent.service.kubernetes import primitives as kubernetes
from styrmin_backend.agent.service.kubernetes.job_logs import JobOutput
from styrmin_backend.agent.handlers import styrmin_deployment_write
from styrmin_backend.agent.handlers.styrmin_deployment_write import KeptInstance
from styrmin_backend.agent.tasks import service_aliases
from styrmin_backend.context.models.components import (
    ArbitrarySectionModel,
    ComponentContext,
    ComponentsContext,
    Identifier,
    LabelIdentifier,
)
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
from styrmin_backend.operator.config import ANNOTATION_INSTANCE_SEQUENCE
from styrmin_backend.services.exceptions import ComponentProfileNotReadyError
from tests.helpers.agent_api import FakeAgentApi

DEPLOYMENT_ID = uuid4()
NAMESPACE = f"styrmin-{DEPLOYMENT_ID}"
ENVIRONMENT_ID = str(uuid4())
IMAGE = "registry.example/app:{version}"


def make_context(
    version: str, instance_id: UUID, components: Sequence[str] = ("server",)
) -> GlobalContext:
    """The context of an instance of version ``version`` of the test deployment."""
    return GlobalContext(
        cluster=ClusterContext(config=ClusterConfig()),
        environment=EnvironmentContext(name="env", config=EnvironmentConfig()),
        deployment=DeploymentContext(config=DeploymentConfig()),
        instance=InstanceContext(
            config=ResolvedConfig(),
            id=instance_id,
            deployment_id=DEPLOYMENT_ID,
            namespace=NAMESPACE,
            release_reference=NAMESPACE,
        ),
        app=ApplicationContext(
            name="test-app",
            version=version,
            helm=HelmInfo(
                chart=ChartInfo(
                    id=uuid4(), name="chart", version="0.1.0", values_template=""
                ),
                repository=RepositoryInfo(id=uuid4(), url="https://example.com"),
            ),
        ),
        labels={"environment_id": ENVIRONMENT_ID, "team": "net"},
        parameters={"replicas": 2},
        components=ComponentsContext(
            root={
                name: ComponentContext(
                    name=name,
                    enabled=True,
                    config=ArbitrarySectionModel(
                        identifier=Identifier(
                            label=LabelIdentifier(root={"service": f"app-{name}"})
                        )
                    ),
                )
                for name in components
            }
        ),
    )


def make_profile(
    instance_id: UUID | str, version: str, components: Sequence[str] = ("server",)
) -> InstanceProfile:
    return InstanceProfile(
        instance_id=str(instance_id),
        captured_at=datetime.now(UTC),
        components={
            name: ComponentProfile(
                image=IMAGE.format(version=version),
                images=[IMAGE.format(version=version), "registry.example/proxy:1"],
                env=[{"name": "APP_VERSION", "value": version}],
                labels={"service": f"app-{name}", "instance": str(instance_id)},
            )
            for name in components
        },
    )


class FakeCluster:
    """The deployment namespace: its StyrminDeployment, profiles and Jobs."""

    def __init__(self, api: FakeAgentApi, target_version: str) -> None:
        self.api = api
        self.target_version = target_version
        #: The StyrminDeployment, as the agent and the child tasks wrote it.
        self.resource: dict[str, Any] | None = None
        self.profiles: dict[str, InstanceProfile] = {}
        self.captured: list[str] = []
        self.jobs: list[dict[str, Any]] = []
        self.status_resets: list[str] = []
        #: The instances the child tasks applied, in order.
        self.child_instances: list[str] = []
        self.next_sequence = 100

    # -- StyrminDeployment ---------------------------------------------------

    def holds(self, instance_id: UUID | str, version: str, sequence: int) -> None:
        self.resource = {
            "metadata": {
                "name": NAMESPACE,
                "annotations": {ANNOTATION_INSTANCE_SEQUENCE: str(sequence)},
            },
            "spec": {"instanceId": str(instance_id), "appVersion": version},
        }

    def _sequence(self) -> int:
        annotations = (self.resource or {}).get("metadata", {}).get("annotations", {})
        return int(annotations.get(ANNOTATION_INSTANCE_SEQUENCE, -1))

    async def write(self, *, body: dict, namespace: str) -> KeptInstance | None:
        sequence = int(body["metadata"]["annotations"][ANNOTATION_INSTANCE_SEQUENCE])
        instance_id = body["spec"]["instanceId"]
        if self._sequence() > sequence:
            self.api.timeline.append(f"write {instance_id} kept")
            return KeptInstance(
                instance_id=self.resource["spec"]["instanceId"],  # type: ignore[index]
                sequence=self._sequence(),
                resource_uid="uid",
            )
        self.api.timeline.append(f"write {instance_id}")
        self.holds(instance_id, body["spec"]["appVersion"], sequence)
        # The operator captures the profile once the release is ready.
        self.profiles.setdefault(
            instance_id, make_profile(instance_id, body["spec"]["appVersion"])
        )
        return None

    def apply_child(self, kind: str) -> None:
        """A child task applies a later instance of the deployment, at the target version."""
        instance_id = str(uuid4())
        self.child_instances.append(instance_id)
        self.next_sequence += 1
        self.holds(instance_id, self.target_version, self.next_sequence)
        self.profiles[instance_id] = make_profile(instance_id, self.target_version)
        self.api.timeline.append(f"applied {kind} {instance_id}")

    async def read_resource(self, *, name: str, namespace: str) -> dict | None:
        return self.resource

    async def reset_status(self, **kwargs: Any) -> None:
        self.status_resets.append(kwargs["reference"])

    # -- profiles ------------------------------------------------------------

    async def read_profile(
        self, instance_id: Any, namespace: str | None = None, **_: Any
    ) -> InstanceProfile | None:
        return self.profiles.get(str(instance_id))

    async def capture_profile(
        self, instance_id: Any, namespace: str, components: Any, **_: Any
    ) -> InstanceProfile:
        self.captured.append(str(instance_id))
        self.api.timeline.append(f"capture {instance_id}")
        profile = make_profile(instance_id, "live")
        self.profiles[str(instance_id)] = profile
        return profile

    async def wait_for_profile(
        self, instance_id: Any, timeout: float = 0, **_: Any
    ) -> InstanceProfile:
        found = self.profiles.get(str(instance_id))
        if found is None:
            raise ComponentProfileNotReadyError(f"no profile for {instance_id}")
        return found

    # -- Jobs ----------------------------------------------------------------

    async def run_job(
        self, *, namespace: str, body: dict, on_delete: Any = None
    ) -> None:
        container = body["spec"]["template"]["spec"]["containers"][0]
        self.jobs.append(body)
        self.api.timeline.append(
            f"job {container['image']} {' '.join(container['command'])}"
        )

    async def read_job_output(self, **_: Any) -> JobOutput:
        return JobOutput(text="job output\n", truncated=False)


@pytest.fixture
async def monty() -> AsyncIterator[MontyHost]:
    """A real Monty pool, as the agent starts it, with short limits."""
    host = MontyHost(
        max_processes=2, max_memory_mb=64, max_cpu_seconds=5, timeout_seconds=30
    )
    async with host:
        yield host


def install_cluster(
    monkeypatch: pytest.MonkeyPatch, cluster: FakeCluster, host: MontyHost
) -> None:
    """Point every cluster call of the handlers and the primitives at ``cluster``."""
    monkeypatch.setattr(
        styrmin_deployment_write, "apply_kubernetes_namespace", AsyncMock()
    )
    monkeypatch.setattr(
        styrmin_deployment_write, "apply_styrmin_deployment_crd", cluster.write
    )
    monkeypatch.setattr(styrmin_deployment_write, "create_event", AsyncMock())
    monkeypatch.setattr(
        service_aliases, "find_stale_service_aliases", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(service_aliases, "write_service_aliases", AsyncMock())
    monkeypatch.setattr(
        kubernetes, "patch_custom_resource_status", cluster.reset_status
    )
    monkeypatch.setattr(kubernetes, "run_job", cluster.run_job)
    monkeypatch.setattr(job_logs, "read_job_output_tail", cluster.read_job_output)
    monkeypatch.setattr(
        styrmin_deployment, "read_styrmin_deployment", cluster.read_resource
    )
    monkeypatch.setattr(profiles, "read_profile", cluster.read_profile)
    monkeypatch.setattr(profiles, "capture_profile", cluster.capture_profile)
    monkeypatch.setattr(profiles, "wait_for_profile", cluster.wait_for_profile)
    monkeypatch.setattr(profiles, "check_secret_references", AsyncMock())

    async def shared() -> MontyHost:
        return host

    monkeypatch.setattr(monty_host, "shared_monty_host", shared)
    cluster.api.on_child_task = cluster.apply_child
    # A peer in the environment, so each write of the aliases is a step.
    cluster.api.services = {
        ENVIRONMENT_ID: [{"resolved_name": "intent", "deployment_id": str(uuid4())}]
    }
