"""Cluster checks of a per-component resource override, for ``test_scheduling_end_to_end``.

The ``server`` component of the ``hook-job`` test driver has the component container
``simple-app``. The chart's pre-upgrade hook Job carries the label of ``server`` too. The chart
requests ``50m`` of CPU and ``128Mi`` of memory for the component container, and sets no limit.
"""

from __future__ import annotations

from typing import Any

from kubernetes_asyncio import client as kubeclient
from styrmin_sdk import StyrminClient

from tests.e2e.drivers import ScenarioDriver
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


async def _database_state(vcluster: dict, *, namespace: str) -> tuple[int, set[str]]:
    """The generation of the database StatefulSet and the uids of its pods, once rolled out.

    A changed pod template raises the generation as soon as Helm applies it, before any pod is
    replaced.
    """
    statefulset = await _wait_for_pod_template(
        vcluster,
        namespace=namespace,
        label_selector=_DATABASE_SELECTOR,
        predicate=rolled_out,
        description="the database StatefulSet to roll out",
    )
    pods = await kubeclient.CoreV1Api(vcluster["api"]).list_namespaced_pod(
        namespace=namespace, label_selector=_DATABASE_SELECTOR
    )
    return statefulset.metadata.generation, {pod.metadata.uid for pod in pods.items}


async def check_server_resource_override(
    *,
    client: StyrminClient,
    scenario_driver: ScenarioDriver,
    vcluster: dict,
    deployment_id: str,
    namespace: str,
    scheduling: dict[str, Any],
) -> None:
    """Set a resource override on ``server``, keep only a memory limit, then remove it (035 US1).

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
        workload = await _wait_for_pod_template(
            vcluster,
            namespace=namespace,
            label_selector=_SERVER_SELECTOR,
            predicate=lambda dep: (
                rolled_out(dep)
                and _resources(container_spec(dep, _SERVER_CONTAINER)) == expected
            ),
            description=f"server pods that run with {expected}",
        )
        await scenario_driver.wait_for_deployment_running(deployment_id=deployment_id)
        return workload

    database_before = await _database_state(vcluster, namespace=namespace)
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
    assert await _database_state(vcluster, namespace=namespace) == database_before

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
    await update_and_wait(
        without_resources,
        {"resources": {"limits": {"memory": "512Mi"}}},
        expected={"requests": _CHART_SERVER_REQUESTS, "limits": {"memory": "512Mi"}},
    )
    _, hook_resources = await _hook_job(vcluster, namespace=namespace)
    assert hook_resources == _CHART_HOOK_RESOURCES

    # Removing the override leaves no value of it behind.
    await update_and_wait(
        without_resources,
        {},
        expected={"requests": _CHART_SERVER_REQUESTS, "limits": {}},
    )
    assert (
        await client.deployments.get_component_resources(deployment_id)
    ).component_resources == []
