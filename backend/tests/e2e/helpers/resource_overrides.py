"""Cluster checks of a per-component resource override.

The ``simple-app`` example driver and the ``hook-job`` test driver deploy the same chart, and give
their ``server`` component the component container ``simple-app``. The chart requests ``50m`` of
CPU and ``128Mi`` of memory for it, and sets no limit. Its pre-upgrade hook Job, which
``hook-job`` turns on, carries the label of ``server`` too.
"""

from __future__ import annotations

from typing import Any

import pytest
from kubernetes_asyncio import client as kubeclient
from styrmin_sdk import StyrminClient
from styrmin_sdk.exceptions import OperationFailedError
from styrmin_sdk.graphql._generated.input_types import (
    ResourceRequirementsInput,
    ResourceSpecInput,
    SchedulingInput,
    UpdateEnvironmentInput,
)

from tests.e2e.drivers import ScenarioDriver
from tests.e2e.drivers.api_driver import ApiScenarioDriver, set_component_resources
from tests.e2e.helpers.workloads import (
    _wait_for_pod_template,
    container_spec,
    rolled_out,
)

#: The pre-upgrade Helm hook Job of the hook-job test driver (#435).
HOOK_JOB_LABEL_SELECTOR = "app.kubernetes.io/component=pre-upgrade-hook"

_SERVER_CONTAINER = "simple-app"
_SERVER_SELECTOR = "app.kubernetes.io/name=simple-app"
_DATABASE_SELECTOR = "app.kubernetes.io/name=postgresql"
_CHART_SERVER_REQUESTS = {"cpu": "50m", "memory": "128Mi"}
_CHART_HOOK_RESOURCES = {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {}}


def _resources(container: Any) -> dict[str, dict[str, str]]:
    """The requests and limits of one container of a rendered pod template."""
    return {
        side: dict(getattr(container.resources, side, None) or {})
        for side in ("requests", "limits")
    }


def server_resources(override: dict[str, Any]) -> dict[str, dict[str, str]]:
    """What ``server`` runs with when only ``override`` sets resources next to the chart."""
    return {
        "requests": {**_CHART_SERVER_REQUESTS, **override.get("requests", {})},
        "limits": dict(override.get("limits", {})),
    }


async def wait_for_server_resources(
    vcluster: dict, *, namespace: str, expected: dict[str, dict[str, str]]
) -> Any:
    """Wait until ``server`` has rolled out with ``expected`` on its component container."""
    return await _wait_for_pod_template(
        vcluster,
        namespace=namespace,
        label_selector=_SERVER_SELECTOR,
        predicate=lambda dep: (
            rolled_out(dep)
            and _resources(container_spec(dep, _SERVER_CONTAINER)) == expected
        ),
        description=f"server pods that run with {expected}",
    )


async def set_server_resource_override(
    client: StyrminClient,
    vcluster: dict,
    *,
    deployment_id: str,
    namespace: str,
    override: dict[str, Any],
) -> None:
    """Set the resource override of ``server`` and wait until its pods run with it.

    Written through the SDK under both entrypoints.
    """
    await set_component_resources(
        client, deployment_id=deployment_id, component="server", resources=override
    )
    await wait_for_server_resources(
        vcluster, namespace=namespace, expected=server_resources(override)
    )
    await ApiScenarioDriver(client).wait_for_deployment_running(
        deployment_id=deployment_id
    )


async def remove_server_resource_override(
    client: StyrminClient, *, deployment_id: str
) -> None:
    """Remove the resource override of ``server``, without waiting for its pods."""
    await set_component_resources(
        client, deployment_id=deployment_id, component="server", resources=None
    )


async def _hook_job(
    vcluster: dict, *, namespace: str
) -> tuple[str, dict[str, dict[str, str]]]:
    """The uid of the pre-upgrade hook Job and the resources of its container."""
    jobs = (
        await kubeclient.BatchV1Api(vcluster["api"]).list_namespaced_job(
            namespace=namespace, label_selector=HOOK_JOB_LABEL_SELECTOR
        )
    ).items
    assert len(jobs) == 1, [job.metadata.name for job in jobs]
    return jobs[0].metadata.uid, _resources(container_spec(jobs[0], "hook"))


async def _workload_state(
    vcluster: dict, *, namespace: str, label_selector: str
) -> tuple[int, set[str]]:
    """The generation of a component's workload and the uids of its pods, once rolled out.

    A changed pod template raises the generation as soon as Helm applies it, before any pod is
    replaced.
    """
    workload = await _wait_for_pod_template(
        vcluster,
        namespace=namespace,
        label_selector=label_selector,
        predicate=rolled_out,
        description=f"the workload {label_selector} to roll out",
    )
    pods = await kubeclient.CoreV1Api(vcluster["api"]).list_namespaced_pod(
        namespace=namespace, label_selector=label_selector
    )
    return workload.metadata.generation, {pod.metadata.uid for pod in pods.items}


async def _check_environment_cpu_request_is_refused(
    client: StyrminClient, vcluster: dict, *, environment_id: str, namespace: str
) -> None:
    """An environment CPU request above the CPU limit of the override saves nothing (035, FR-007)."""

    async def state() -> tuple[object, ...]:
        return (
            (await client.environments.get(environment_id)).config,
            await _workload_state(
                vcluster, namespace=namespace, label_selector=_SERVER_SELECTOR
            ),
            await _workload_state(
                vcluster, namespace=namespace, label_selector=_DATABASE_SELECTOR
            ),
        )

    before = await state()
    request_300m = ResourceRequirementsInput(requests=ResourceSpecInput(cpu="300m"))
    with pytest.raises(OperationFailedError) as refused:
        await client.environments.update(
            environment_id,
            UpdateEnvironmentInput(scheduling=SchedulingInput(resources=request_300m)),
        )
    assert refused.value.typename == "RESOURCE_REQUEST_EXCEEDS_LIMIT", refused.value
    assert {
        key: refused.value.extensions[key]
        for key in ("component_name", "request_source", "limit_source")
    } == {
        "component_name": "server",
        "request_source": "environment",
        "limit_source": "component",
    }
    assert await state() == before


async def check_server_resource_override(
    *,
    client: StyrminClient,
    scenario_driver: ScenarioDriver,
    vcluster: dict,
    environment_id: str,
    deployment_id: str,
    namespace: str,
    scheduling: dict[str, Any],
) -> None:
    """Set a resource override on ``server``, keep only limits, then remove it (035 US1, US2).

    While the override limits the CPU, an environment CPU request above that limit is refused.
    ``scheduling`` is what the last update of the deployment sent: it requests ``192Mi`` of memory
    and limits the CPU to ``500m``. Every update sends the whole config again.
    """

    async def update_and_wait(
        sent_scheduling: dict[str, Any],
        server: dict[str, Any],
        *,
        expected: dict[str, dict[str, str]],
    ) -> Any:
        await scenario_driver.update_deployment(
            deployment_id=deployment_id,
            config={"scheduling": sent_scheduling, "components": {"server": server}},
        )
        workload = await wait_for_server_resources(
            vcluster, namespace=namespace, expected=expected
        )
        await scenario_driver.wait_for_deployment_running(deployment_id=deployment_id)
        return workload

    database_before = await _workload_state(
        vcluster, namespace=namespace, label_selector=_DATABASE_SELECTOR
    )
    hook_uid, hook_resources = await _hook_job(vcluster, namespace=namespace)

    # The override is merged key by key over the values of the deployment.
    server_workload = await update_and_wait(
        scheduling,
        {"resources": {"requests": {"cpu": "60m"}, "limits": {"memory": "320Mi"}}},
        expected={
            "requests": {"cpu": "60m", "memory": "192Mi"},
            "limits": {"cpu": "500m", "memory": "320Mi"},
        },
    )
    [init_container] = server_workload.spec.template.spec.init_containers
    assert _resources(init_container) == {"requests": {}, "limits": {}}
    new_hook_uid, new_hook_resources = await _hook_job(vcluster, namespace=namespace)
    assert new_hook_uid != hook_uid, "the update did not run the hook again"
    assert new_hook_resources == hook_resources
    assert (
        await _workload_state(
            vcluster, namespace=namespace, label_selector=_DATABASE_SELECTOR
        )
        == database_before
    )

    view = await client.deployments.get_component_resources(deployment_id)
    [row] = view.component_resources
    assert (row.component, row.is_orphaned, row.is_applicable) == (
        "server",
        False,
        True,
    )
    [server_view] = [
        e for e in view.resolved_scheduling if e.component_name == "server"
    ]
    assert server_view.provenance["resources.requests.cpu"] == "component"
    assert server_view.provenance["resources.requests.memory"] == "deployment"

    # No level but the override sets a value: the chart keeps the other keys (FR-004).
    without_resources = {
        key: value for key, value in scheduling.items() if key != "resources"
    }
    limits = {"cpu": "250m", "memory": "512Mi"}
    await update_and_wait(
        without_resources,
        {"resources": {"limits": limits}},
        expected={"requests": _CHART_SERVER_REQUESTS, "limits": limits},
    )
    _, hook_resources = await _hook_job(vcluster, namespace=namespace)
    assert hook_resources == _CHART_HOOK_RESOURCES
    await _check_environment_cpu_request_is_refused(
        client, vcluster, environment_id=environment_id, namespace=namespace
    )

    # Removing the override leaves no value of it behind.
    await update_and_wait(
        without_resources,
        {},
        expected={"requests": _CHART_SERVER_REQUESTS, "limits": {}},
    )
    assert (
        await client.deployments.get_component_resources(deployment_id)
    ).component_resources == []
