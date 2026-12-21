"""E2E: an upgrade hook runs commands as the previous and the target version (T067).

Agent without Prefect, user story 1 (FR-011 to FR-013, research R8). The
``previous-target`` test driver (``fixtures/drivers/previous-target``) renders
the simple-app chart with the image ``simple-app:<application version>``. Its
upgrade core hook:

1. runs a command as the ``server`` component of the previous version;
2. stops the server and applies the target version;
3. runs a command as the ``server`` component of the target version;
4. starts the server again.

Each command prints a marker, the image the hook read from the version's
component profile, and the version of the simple-app package installed in the
image the Job ran. The test upgrades a deployment from ``CREATE_VERSION`` (A)
to ``UPGRADE_VERSION`` (B) and checks that:

- the ``previous`` command ran in A's image and the ``target`` command in B's;
- the pre, core and post upgrade hook steps succeeded;
- the deployment runs at B, and its server pods run B's image.

The test is ``api_only``: it creates, upgrades and reads through the SDK and
the Kubernetes API; ``test_deploy_app`` covers the upgrade UI flow.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from kubernetes_asyncio import client as kubeclient
from styrmin_sdk import StyrminClient
from styrmin_sdk._queries import load_query
from styrmin_sdk.exceptions import StyrminError
from styrmin_sdk.graphql._generated import GetStepOutput
from styrmin_sdk.graphql._generated.enums import StepStatus, TaskResult

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from styrmin_sdk.graphql._generated.get_task import GetTaskTask

    from tests.e2e.drivers import ScenarioDriver

_LOG = logging.getLogger(__name__)

pytestmark = [
    pytest.mark.ci,
    pytest.mark.shard_infrahub,
    pytest.mark.api_only(
        reason="Upgrades and reads the hook steps through the SDK and the pods through "
        "the Kubernetes API; test_deploy_app covers the upgrade UI flow"
    ),
]

DRIVER_NAME = "previous-target"
CREATE_VERSION = "0.1.0"
UPGRADE_VERSION = "0.2.0"

# Kept in step with fixtures/drivers/previous-target/actions.py.
PRE_MARKER = "PREVIOUS-TARGET-MARKER pre_upgrade"
POST_MARKER = "PREVIOUS-TARGET-MARKER post_upgrade"
PREVIOUS_MARKER = "PREVIOUS-TARGET-PREVIOUS"
TARGET_MARKER = "PREVIOUS-TARGET-TARGET"

UPGRADE_PRE_HOOK = "hook:upgrade:pre"
UPGRADE_CORE_HOOK = "hook:upgrade:core"
UPGRADE_POST_HOOK = "hook:upgrade:post"

SERVER_SELECTOR = "app.kubernetes.io/name=simple-app"
TASK_TIMEOUT = 900.0
RUNNING_TIMEOUT = 600.0
POLL_INTERVAL = 5.0


def _describe(task: GetTaskTask) -> str:
    steps = ", ".join(
        f"{step.key}={step.status.value}" + (f" ({step.error})" if step.error else "")
        for step in task.steps
    )
    return f"task {task.id} ({task.type_}) result={task.result.value}: {steps}"


async def _wait_for_task_end(
    client: StyrminClient, task_id: str, timeout: float = TASK_TIMEOUT
) -> GetTaskTask:
    """Read the task until its result is no longer ``RUNNING``."""
    deadline = time.monotonic() + timeout
    while True:
        task = await client.tasks.get(task_id)
        if task.result != TaskResult.RUNNING:
            _LOG.info("Task ended: %s", _describe(task))
            return task
        if time.monotonic() >= deadline:
            raise AssertionError(f"Still running after {timeout}s: {_describe(task)}")
        await asyncio.sleep(POLL_INTERVAL)


async def _wait_for_running(
    client: StyrminClient, deployment_id: str, version: str
) -> None:
    deadline = time.monotonic() + RUNNING_TIMEOUT
    while True:
        deployment = await client.deployments.get(deployment_id)
        if deployment.status == "running" and deployment.application_version == version:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"Deployment {deployment_id} is not running at {version} after "
                f"{RUNNING_TIMEOUT}s: status={deployment.status} "
                f"version={deployment.application_version}"
            )
        await asyncio.sleep(POLL_INTERVAL)


async def _step_output(client: StyrminClient, step_id: object) -> str:
    raw = await client._transport.execute(  # type: ignore[attr-defined]
        load_query("get_step_output"), {"stepId": str(step_id)}
    )
    assert "errors" not in raw, raw
    step = GetStepOutput.model_validate(raw["data"]).step
    assert step is not None, f"step {step_id} is not readable"
    return step.output or ""


def _marker_line(output: str, marker: str) -> str:
    lines = [line for line in output.splitlines() if line.startswith(f"{marker} ")]
    assert len(lines) == 1, f"expected one {marker} line in the hook output:\n{output}"
    return lines[0]


@pytest.fixture(scope="module")
async def previous_target_deployment(
    styrmin_resources: dict,
    session_scenario_driver: tuple[ScenarioDriver, StyrminClient],
    git_server: dict[str, str],
    simple_app_image: str,  # noqa: ARG001 — version A runs this image
    simple_app_image_v2: str,  # noqa: ARG001 — version B runs this image
) -> AsyncGenerator[dict[str, Any], None]:
    """A running ``previous-target`` deployment at A, in an environment of its own."""
    driver, client = session_scenario_driver
    loaded = await driver.load_driver_version(
        git_url=git_server[DRIVER_NAME], ref="master"
    )
    environment = await driver.create_environment(
        name=f"previous-target-e2e-{uuid.uuid4().hex[:8]}",
        cluster_id=styrmin_resources["cluster_id"],
        config={},
    )
    create = await client.deployments.create(
        driver=DRIVER_NAME,
        version=CREATE_VERSION,
        environment_id=str(environment.id),
        name="previous-target",
        driver_version_id=str(loaded.id),
    )
    assert create.deployment_id is not None, create
    deployment_id = str(create.deployment_id)
    try:
        create_task = await _wait_for_task_end(client, str(create.id))
        assert create_task.result == TaskResult.SUCCEEDED, _describe(create_task)
        await _wait_for_running(client, deployment_id, CREATE_VERSION)
        yield {
            "client": client,
            "deployment_id": deployment_id,
            "driver_version_id": str(loaded.id),
            "namespace": f"styrmin-{deployment_id}",
        }
    finally:
        try:
            await client.deployments.delete(deployment_id)
        except StyrminError as exc:
            _LOG.warning("Could not delete deployment %s: %s", deployment_id, exc)


async def test_upgrade_hook_runs_commands_as_the_previous_and_the_target_version(
    previous_target_deployment: dict[str, Any],
    simple_app_image: str,
    simple_app_image_v2: str,
    vcluster: dict,
) -> None:
    client: StyrminClient = previous_target_deployment["client"]
    deployment_id = previous_target_deployment["deployment_id"]
    namespace = previous_target_deployment["namespace"]

    upgrade = await client.deployments.update_version(
        deployment_id,
        UPGRADE_VERSION,
        driver_version_id=previous_target_deployment["driver_version_id"],
    )
    assert upgrade is not None, f"the upgrade to {UPGRADE_VERSION} started no task"
    task = await _wait_for_task_end(client, str(upgrade.id))
    assert task.type_ == "upgrade_instance", _describe(task)
    assert task.result == TaskResult.SUCCEEDED, _describe(task)

    # The pre, core and post hook steps succeeded, in that order.
    steps = {step.key: step for step in task.steps}
    hook_keys = [UPGRADE_PRE_HOOK, UPGRADE_CORE_HOOK, UPGRADE_POST_HOOK]
    for key in hook_keys:
        assert key in steps, f"no {key} step: {_describe(task)}"
        assert steps[key].status == StepStatus.SUCCEEDED, _describe(task)
    assert [step.key for step in task.steps if step.key in hook_keys] == hook_keys
    pre_output = await _step_output(client, steps[UPGRADE_PRE_HOOK].id)
    assert f"{PRE_MARKER} {UPGRADE_VERSION}" in pre_output, pre_output
    post_output = await _step_output(client, steps[UPGRADE_POST_HOOK].id)
    assert f"{POST_MARKER} {UPGRADE_VERSION}" in post_output, post_output

    # The command of the previous version ran in A's image, the target's in B's.
    core_output = await _step_output(client, steps[UPGRADE_CORE_HOOK].id)
    _LOG.info("Output of %s:\n%s", UPGRADE_CORE_HOOK, core_output)
    previous_line = _marker_line(core_output, PREVIOUS_MARKER)
    target_line = _marker_line(core_output, TARGET_MARKER)
    assert previous_line.split()[1:] == [
        f"image={simple_app_image}",
        f"package={CREATE_VERSION}",
    ], previous_line
    assert target_line.split()[1:] == [
        f"image={simple_app_image_v2}",
        f"package={UPGRADE_VERSION}",
    ], target_line
    assert core_output.index(previous_line) < core_output.index(target_line)

    # The components run at B.
    await _wait_for_running(client, deployment_id, UPGRADE_VERSION)
    core = kubeclient.CoreV1Api(vcluster["api"])
    pods = await core.list_namespaced_pod(namespace, label_selector=SERVER_SELECTOR)
    running = [
        pod
        for pod in pods.items
        if pod.metadata.deletion_timestamp is None and pod.status.phase == "Running"
    ]
    assert running, f"no running server pod in {namespace}"
    for pod in running:
        images = {container.image for container in pod.spec.containers}
        assert simple_app_image_v2 in images, (pod.metadata.name, images)
