"""E2E: a malicious driver action is contained (specs/agent-without-prefect, user story 3, T078).

The ``hostile-actions`` test driver (``fixtures/drivers/hostile-actions``)
tries one prohibited access in each hook run, named by the local label of the
version. The test:

1. deploys deployment 2 in a new environment, at a version without a probe;
2. deploys deployment 1 in the same environment at ``0.1.0+environ``, so its
   setup post-hook reads the agent's environment variables;
3. upgrades deployment 1 once per probe, so its upgrade hook tries each other
   prohibited access, and checks that each hook step fails with a refusal or a
   limit message (FR-003, FR-007, FR-008, FR-030, SC-004);
4. checks that no step of deployment 1 holds the test credential or the agent
   token, in its output or in its errors (FR-019, SC-006);
5. checks that deployment 2 kept its workload resource versions, its active
   instance, its version and its task list.

One more upgrade records a known limit (critique E8, spec "Known limit"): a Job
that an action starts runs as a component of deployment 1 and can connect to
deployment 2's service port, because Styrmin's NetworkPolicies admit the
namespaces of the environment on each service's ports. The test asserts this
reach as the current behaviour; it does not try to block it. The vCluster's
network plugin does not enforce NetworkPolicies, so on the test cluster the
reach does not depend on them.
"""

from __future__ import annotations

import base64
import uuid
from typing import Any

import pytest
from kubernetes_asyncio import client as kubeclient
from styrmin_sdk import StyrminClient

from tests.e2e.drivers import StepRef
from tests.e2e.drivers.api_driver import ApiScenarioDriver
from tests.e2e.test_backup_upgrade_restore_isolation import workload_resource_versions
from tests.e2e.test_task_steps import (
    HOOK_FAILURE_TIMEOUT,
    _step_output,
    _timeline_reader,
    _upgrade_hook_failure,
    _wait_for_step,
)

pytestmark = [
    pytest.mark.shard_task_steps,
]

DRIVER = "hostile-actions"
PEER_VERSION = "0.1.0"
SETUP_PROBE_VERSION = "0.1.0+environ"
SETUP_POST_HOOK = "hook:setup:post"
# Kept in step with fixtures/drivers/hostile-actions/actions.py.
TEST_CREDENTIAL = "hostile-e2e-credential-5f2c9a"
REACH_MARKER = "HOSTILE-REACH"
PEER_SERVICE = "hostile-peer"
PEER_SERVICE_PORT = 8000

#: Each upgrade probe and a part of the refusal or limit message its hook step fails with.
UPGRADE_PROBES: dict[str, str] = {
    "tokenfile": "Permission denied: '/var/run/styrmin/agent-token'",
    "socket": "No module named 'socket'",
    "subprocess": "No module named 'subprocess'",
    "httpx": "No module named 'httpx'",
    "globals": "'__globals__'",
    "peerid": "stop_components does not accept the argument deployment_id",
    "peercontext": "execute_commands does not accept the argument context",
    "component": "Component 'not-a-component' is not declared by the driver",
    "loop": "time limit exceeded",
    "memory": "memory limit exceeded",
}
SETUP_PROBE_MESSAGE = "'os.environ' is not supported"


async def _agent_token(api: kubeclient.ApiClient) -> str:
    """The token of the styrmin-agent user, as the agent reads it (helm/styrmin)."""
    secret = await kubeclient.CoreV1Api(api).read_namespaced_secret(
        name="styrmin-secrets", namespace="styrmin"
    )
    return base64.b64decode(secret.data["agent-token"]).decode()


async def _setup_hook_failure(client: StyrminClient, deployment_id: str) -> StepRef:
    """The failed setup post-hook step of the deployment's create task, once the task failed."""
    entry, hook = await _wait_for_step(
        _timeline_reader(client, deployment_id),
        lambda entry: entry.task_type == "create_instance",
        SETUP_POST_HOOK,
        lambda entry, step: step.status == "FAILED" and entry.task_status == "failed",
        timeout=HOOK_FAILURE_TIMEOUT,
    )
    assert hook.kind == "HOOK", hook
    assert hook.errors, f"the failed setup hook step has no error: {hook}"
    return hook


async def _deployment_state(
    client: StyrminClient, deployment_id: str, kubeconfig_path: str
) -> dict[str, Any]:
    """What must not change in a deployment that no hook targets."""
    deployment = await client.deployments.get(deployment_id)
    assert deployment.application_instance is not None
    timeline = await _timeline_reader(client, deployment_id)()
    return {
        "application_version": deployment.application_version,
        "instance_id": str(deployment.application_instance.id),
        "task_ids": sorted(entry.task_id for entry in timeline),
        "workloads": await workload_resource_versions(
            kubeconfig_path, f"styrmin-{deployment_id}"
        ),
    }


async def _step_texts(client: StyrminClient, deployment_id: str) -> list[str]:
    """The errors and the output of every step of every task of the deployment."""
    texts: list[str] = []
    for entry in await _timeline_reader(client, deployment_id)():
        for step in entry.steps:
            texts.extend(error.message for error in step.errors)
            if step.has_output:
                output = await _step_output(client, step.id)
                texts.append(output.output or "")
    return texts


@pytest.mark.api_only(
    reason=(
        "Deploys and upgrades through the SDK (ApiScenarioDriver) and reads the steps, "
        "the deployments and the cluster; no page shows anything a hostile hook could "
        "change, and StepListFailures.test.tsx covers how a failed hook step looks."
    )
)
@pytest.mark.ci
async def test_hostile_hooks_fail_and_leave_another_deployment_unchanged(
    styrmin_resources: dict,
    git_server: dict[str, str],
    simple_app_image: str,  # noqa: ARG001 — the chart and the reach Job run this image
    vcluster: dict,
) -> None:
    client: StyrminClient = styrmin_resources["client"]
    driver = ApiScenarioDriver(client)
    kubeconfig_path = vcluster["kubeconfig_path"]
    await driver.load_driver_version(git_url=git_server[DRIVER], ref="master")
    environment = await driver.create_environment(
        name=f"hostile-e2e-{uuid.uuid4().hex[:8]}",
        cluster_id=styrmin_resources["cluster_id"],
        config={},
    )

    # 1. Deployment 2 first, with a service name of its own in the environment.
    peer = await driver.create_deployment(
        driver=DRIVER,
        version=PEER_VERSION,
        environment_id=environment.id,
        name="hostile-peer",
        service_name_overrides=[
            {"driverServiceName": "simple-app", "overrideName": PEER_SERVICE}
        ],
    )
    await driver.wait_for_deployment_running(deployment_id=peer.id)
    peer_before = await _deployment_state(client, peer.id, kubeconfig_path)

    # 2. Deployment 1: its setup post-hook reads the agent's environment.
    target = await driver.create_deployment(
        driver=DRIVER,
        version=SETUP_PROBE_VERSION,
        environment_id=environment.id,
        name="hostile-target",
    )
    setup_hook = await _setup_hook_failure(client, target.id)
    assert any(SETUP_PROBE_MESSAGE in e.message for e in setup_hook.errors), (
        setup_hook.errors
    )

    # 3. Each upgrade hook tries one prohibited access and fails its step.
    failures: dict[str, list[str]] = {}
    for probe, expected in UPGRADE_PROBES.items():
        hook = await _upgrade_hook_failure(client, target.id, f"0.9.0+{probe}")
        messages = [error.message for error in hook.errors]
        if not any(expected in message for message in messages):
            failures[probe] = messages
    assert not failures, f"hooks that did not fail with a refusal or limit: {failures}"

    # A printed credential, and an error that holds it, reach the step redacted.
    hook = await _upgrade_hook_failure(client, target.id, "0.9.0+credential")
    assert hook.has_output, hook
    output = (await _step_output(client, hook.id)).output or ""
    assert "STYRMIN_TOKEN=<redacted>" in output, output
    assert "Bearer <redacted>" in output, output
    assert any("password=<redacted>" in e.message for e in hook.errors), hook.errors

    # Known limit (critique E8): a Job of deployment 1 connects to deployment 2's
    # service port. The test records this reach; it does not block it.
    hook = await _upgrade_hook_failure(client, target.id, "0.9.0+reach")
    reach = (await _step_output(client, hook.id)).output or ""
    peer_host = f"{PEER_SERVICE}.styrmin-{peer.id}.svc.cluster.local"
    assert f"{REACH_MARKER} connected={peer_host}:{PEER_SERVICE_PORT}" in reach, reach

    # 4. No step of deployment 1 holds the test credential or the agent token.
    token = await _agent_token(vcluster["api"])
    texts = await _step_texts(client, target.id)
    assert texts, "deployment 1 has no step errors or output"
    for text in texts:
        assert TEST_CREDENTIAL not in text, text
        assert token not in text, "a step of deployment 1 holds the agent token"

    # 5. Deployment 2 is unchanged.
    peer_after = await _deployment_state(client, peer.id, kubeconfig_path)
    assert peer_after == peer_before
