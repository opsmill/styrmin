"""E2E coverage for the four SC-001 failure types of spec 019 (steps and failure causes).

One module-scoped deployment of the ``failing-actions`` test driver
(``fixtures/drivers/failing-actions``, served by the git-server fixture) hosts
every scenario, because failing the shared simple-app deployment would break
later tests of the shard. The driver's upgrade action chooses its failure from
the target version:

* ``RAISE_VERSION``: the action raises an error (the hook step fails with it);
* ``COMMAND_VERSION``: the action runs a command that prints two lines and
  exits with 3 (the hook step keeps the end of the output).

The prerequisites scenario fills a ``ResourceQuota`` so the operator cannot
re-create a network policy, the missing-namespace scenario (#313) deletes the
deployment's namespace before an update, the pod-status scenario (#574) adds a
pod that no node accepts, a pod whose init container fails and a pod whose
sidecar is not ready, and the HelmRelease scenario applies a manifest with
``apply(wait=True)`` whose image override cannot be pulled. The HelmRelease
scenario runs last in the module, because it leaves the deployment failed.

The first five tests are ``api_only``: they read the steps and pod statuses
through the SDK, and the frontend component tests (``StepListFailures.test.tsx``,
``PodRow.test.tsx``) cover how each failure looks on the page. The HelmRelease
test runs under both entrypoints.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncGenerator

import pytest
from kubernetes_asyncio import client as kubeclient
from kubernetes_asyncio.client.exceptions import ApiException
from styrmin_sdk import StyrminClient
from styrmin_sdk._queries import load_query
from styrmin_sdk.exceptions import StyrminError
from styrmin_sdk.graphql._generated import GetStepOutput, GetStepOutputStep
from styrmin_sdk.graphql._generated.enums import Role
from styrmin_sdk.models import EnvVarInput, ResolvedManifest, UpdateDeploymentInput

from tests.e2e.drivers.api_driver import ApiScenarioDriver

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from tests.e2e.drivers import ScenarioDriver, StepRef, TimelineEntry

pytestmark = [
    pytest.mark.shard_task_steps,
]

_LOG = logging.getLogger(__name__)

# Kept in step with fixtures/drivers/failing-actions/actions.py. PEP 440 local
# versions: the backend parses versions with ``packaging``, which rejects "0.9.0-raise".
BASE_VERSION = "0.1.0"
RAISE_VERSION = "0.9.0+raise"
COMMAND_VERSION = "0.9.0+command"
RAISE_MESSAGE = "failing-actions: the upgrade action raised on purpose"

UPGRADE_HOOK = "hook:upgrade:core"
RESOURCE_WRITE = "resource:styrmindeployment"
PREREQUISITES = "operator:prerequisites"
HELMRELEASE = "operator:helmrelease"

STYRMIN_MANAGED_SELECTOR = "app.kubernetes.io/managed-by=styrmin"
NETWORK_POLICY_COUNT = "count/networkpolicies.networking.k8s.io"
QUOTA_NAME = "task-steps-network-policies"

# An image in the reserved ``.invalid`` domain: every pull fails at once.
MISSING_IMAGE = "registry.invalid/styrmin-e2e/simple-app:missing"
# The kubelet reports ErrImagePull after each pull attempt and ImagePullBackOff while
# it waits for the next one; the readiness timeout can land on either.
IMAGE_PULL_REASONS = ("ImagePullBackOff", "ErrImagePull")

HOOK_FAILURE_TIMEOUT = 300.0
PREREQUISITE_ATTEMPTS_TIMEOUT = 240.0
# The operator's teardown and FluxCD's uninstall run before the namespace goes.
NAMESPACE_GONE_TIMEOUT = 180.0
# The update's task ends when the operator has rolled out the recreated deployment.
RECREATE_TIMEOUT = 300.0
# The operator's readiness timeout (210 s in the E2E values, so it fails before
# FluxCD's 4-minute timeout and rollback), its 5-second check, the agent report and
# the page refresh, with margin.
HELMRELEASE_FAILURE_BUDGET = 360.0
READ_ONLY_MATCH_TIMEOUT = 60.0
# FluxCD rolls the upgrade back at its timeout, about 30 s after the operator's
# readiness timeout, and then reconciles the rolled-back release again.
ROLLBACK_TIMEOUT = 240.0
# helm-controller v1.7.1 started the next upgrade attempt 11 to 15 s after each rollback
# (v1.6.5 reported the rolled-back release Ready about 10 s after it instead).
RETRY_TIMEOUT = 90.0
# Below uvicorn's 5-second keep-alive timeout, so a read never reuses a connection
# that the server closes at that moment.
POLL_INTERVAL = 3.0

# Three pods that #574's test adds to the deployment's namespace: one that no node
# accepts, one whose init container exits with an error, and one whose sidecar (an
# init container with `restartPolicy: Always`) fails its readiness probe.
NOT_SCHEDULED_POD = "e2e-574-not-scheduled"
INIT_FAILING_POD = "e2e-574-init-fails"
SIDECAR_NOT_READY_POD = "e2e-574-sidecar-not-ready"
# The kubelet restarts the init container after 10 s, and the agent reports every 5 s.
POD_CAUSES_TIMEOUT = 120.0
POD_DELETE_TIMEOUT = 60.0

CR_GROUP = "styrmin.io"
CR_VERSION = "v1alpha1"
CR_PLURAL = "styrmindeployments"
HR_GROUP = "helm.toolkit.fluxcd.io"
HR_VERSION = "v2"
HR_PLURAL = "helmreleases"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
async def failing_actions_deployment(
    styrmin_resources: dict,
    session_scenario_driver: tuple[ScenarioDriver, StyrminClient],
    git_server: dict[str, str],
    simple_app_image: str,  # noqa: ARG001 — the chart and the command Job run this image
    vcluster: dict,
) -> dict[str, Any]:
    """A running ``failing-actions`` deployment at 0.1.0 in an environment of its own."""
    driver, client = session_scenario_driver
    await driver.load_driver_version(
        git_url=git_server["failing-actions"], ref="master"
    )
    environment = await driver.create_environment(
        name=f"task-steps-e2e-{uuid.uuid4().hex[:8]}",
        cluster_id=styrmin_resources["cluster_id"],
        config={},
    )
    deployment = await driver.create_deployment(
        driver="failing-actions",
        version=BASE_VERSION,
        environment_id=environment.id,
        name="task-steps",
    )
    deployment = await driver.wait_for_deployment_running(deployment_id=deployment.id)
    return {
        "deployment_id": str(deployment.id),
        "environment_id": str(environment.id),
        "namespace": f"styrmin-{deployment.id}",
        "client": client,
        "api": vcluster["api"],
    }


@pytest.fixture
async def read_only_client(
    failing_actions_deployment: dict[str, Any],
    styrmin_deployment: str,
) -> AsyncGenerator[StyrminClient, None]:
    """An SDK client logged in as a new ``READ_ONLY`` user (SC-004)."""
    admin: StyrminClient = failing_actions_deployment["client"]
    suffix = uuid.uuid4().hex[:8]
    username = f"task-steps-reader-{suffix}"
    password = f"task-steps-pw-{suffix}"
    user = await admin.users.create(
        username=username,
        password=password,
        display_name=f"Task steps reader {suffix}",
        role=Role.READ_ONLY,
    )
    try:
        async with StyrminClient(server_address=styrmin_deployment) as anonymous:
            login = await anonymous.auth.login(username=username, password=password)
        async with StyrminClient(
            server_address=styrmin_deployment, token=login.token
        ) as reader:
            yield reader
    finally:
        try:
            await admin.users.delete(user.id)
        except StyrminError as exc:
            _LOG.warning("Could not delete the READ_ONLY user %s: %s", username, exc)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _wait_for_step(
    read_timeline: Callable[[], Awaitable[list[TimelineEntry]]],
    is_task: Callable[[TimelineEntry], bool],
    key: str,
    done: Callable[[TimelineEntry, StepRef], bool],
    *,
    timeout: float,
    interval: float = 3.0,
) -> tuple[TimelineEntry, StepRef]:
    """Read the timeline until the step ``key`` of the task that ``is_task`` picks is ``done``."""
    deadline = time.monotonic() + timeout
    seen: list[str] = []
    while True:
        for entry in await read_timeline():
            if not is_task(entry):
                continue
            step = next((step for step in entry.steps if step.key == key), None)
            if step is not None and done(entry, step):
                return entry, step
            seen = [f"result {entry.result}"] + [
                f"{s.key}={s.status} (attempts {s.attempt_count})" for s in entry.steps
            ]
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"step {key} not done within {timeout}s; the task: {seen or 'no task yet'}"
            )
        await asyncio.sleep(interval)


def _timeline_reader(
    client: StyrminClient, deployment_id: str
) -> Callable[[], Awaitable[list[TimelineEntry]]]:
    driver = ApiScenarioDriver(client)
    return lambda: driver.get_deployment_timeline(deployment_id=deployment_id)


async def _step_output(client: StyrminClient, step_id: str) -> GetStepOutputStep:
    raw = await client._transport.execute(
        load_query("get_step_output"), {"stepId": step_id}
    )
    assert "errors" not in raw, raw
    step = GetStepOutput.model_validate(raw["data"]).step
    assert step is not None, f"step {step_id} is not readable"
    return step


async def _upgrade_hook_failure(
    client: StyrminClient, deployment_id: str, version: str
) -> StepRef:
    """Upgrade through the SDK and return the upgrade's failed hook step once its task failed.

    The core hook runs before the upgrade writes the target to the cluster
    (specs/agent-without-prefect research R8), so after the failure the
    deployment stays ``failed`` and its pods keep running the previous version.
    The helper then upgrades back to ``BASE_VERSION``, so the next test of the
    module starts from a running deployment.
    """
    task = await client.deployments.update_version(deployment_id, version)
    assert task is not None, f"upgrade to {version} dispatched no task"
    entry, hook = await _wait_for_step(
        _timeline_reader(client, deployment_id),
        lambda entry: entry.task_id == str(task.id),
        UPGRADE_HOOK,
        lambda entry, step: (
            step.status == "FAILED"
            and entry.task_status == "failed"
            and entry.result != "RUNNING"
        ),
        timeout=HOOK_FAILURE_TIMEOUT,
    )
    assert entry.task_type == "upgrade_instance", entry
    assert entry.result == "FAILED", entry
    assert hook.name == "Run the upgrade hook", hook
    assert hook.kind == "HOOK", hook
    assert hook.attempt_count == 1, hook
    assert hook.errors, f"the failed hook step has no error: {hook}"

    back = await client.deployments.update_version(deployment_id, BASE_VERSION)
    assert back is not None, f"upgrade back to {BASE_VERSION} dispatched no task"
    done = await client.deployments.wait_for_task(
        back.id, max_wait=HOOK_FAILURE_TIMEOUT
    )
    assert done.succeeded, f"upgrade back to {BASE_VERSION} failed: {done}"
    await ApiScenarioDriver(client).wait_for_deployment_running(
        deployment_id=deployment_id
    )
    return hook


async def _wait_for_quota(core: kubeclient.CoreV1Api, namespace: str) -> None:
    """Wait until the quota controller has counted the network policies.

    Until then the quota admission rejects creations for an unknown status
    instead of for the exceeded count.
    """
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        quota = await core.read_namespaced_resource_quota(
            name=QUOTA_NAME, namespace=namespace
        )
        if quota.status is not None and NETWORK_POLICY_COUNT in (
            quota.status.used or {}
        ):
            return
        await asyncio.sleep(1.0)
    raise AssertionError(f"ResourceQuota {QUOTA_NAME} has no usage after 60s")


async def _wait_for_namespace_gone(core: kubeclient.CoreV1Api, namespace: str) -> None:
    deadline = time.monotonic() + NAMESPACE_GONE_TIMEOUT
    while True:
        try:
            await core.read_namespace(name=namespace)
        except ApiException as exc:
            if exc.status == 404:
                return
            raise
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"namespace {namespace} still exists after {NAMESPACE_GONE_TIMEOUT}s"
            )
        await asyncio.sleep(POLL_INTERVAL)


def _steps_by_task(timeline: list[TimelineEntry]) -> dict[str, tuple[StepRef, ...]]:
    return {entry.task_id: entry.steps for entry in timeline}


async def _styrmin_deployment_status(api: Any, namespace: str) -> dict[str, Any]:
    """The status of the deployment's StyrminDeployment, which is named after its namespace."""
    resource = await kubeclient.CustomObjectsApi(api).get_namespaced_custom_object(
        group=CR_GROUP,
        version=CR_VERSION,
        namespace=namespace,
        plural=CR_PLURAL,
        name=namespace,
    )
    return resource.get("status") or {}


def _is_true(status: dict[str, Any], condition_type: str) -> bool:
    return any(
        condition.get("type") == condition_type and condition.get("status") == "True"
        for condition in status.get("conditions") or ()
    )


async def _wait_for_rollback(api: Any, namespace: str) -> dict[str, Any]:
    """Wait until the operator records FluxCD's rollback; return the StyrminDeployment status."""
    deadline = time.monotonic() + ROLLBACK_TIMEOUT
    while True:
        status = await _styrmin_deployment_status(api, namespace)
        if _is_true(status, "HelmReleaseRemediated"):
            return status
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"FluxCD's rollback not recorded within {ROLLBACK_TIMEOUT}s: {status}"
            )
        await asyncio.sleep(3.0)


async def _helmrelease(api: Any, namespace: str) -> dict[str, Any]:
    """The deployment's HelmRelease, which is named after its namespace."""
    return await kubeclient.CustomObjectsApi(api).get_namespaced_custom_object(
        group=HR_GROUP,
        version=HR_VERSION,
        namespace=namespace,
        plural=HR_PLURAL,
        name=namespace,
    )


def _condition(status: dict[str, Any], condition_type: str) -> dict[str, Any]:
    return next(
        (
            condition
            for condition in status.get("conditions") or ()
            if condition.get("type") == condition_type
        ),
        {},
    )


async def _assert_failure_stays_while_fluxcd_retries(
    read_timeline: Callable[[], Awaitable[list[TimelineEntry]]],
    task_id: str,
    api: Any,
    namespace: str,
) -> dict[str, Any]:
    """Read the task, the StyrminDeployment and FluxCD until FluxCD tries the upgrade again.

    Until then FluxCD never reports the current generation Ready, and the task result and
    HelmRelease step stay FAILED and the display state stays Error on every read. Once the
    next attempt runs, FluxCD reports nothing new before its timeout. Returns the last
    StyrminDeployment status.
    """
    deadline = time.monotonic() + RETRY_TIMEOUT
    while True:
        entry = next(e for e in await read_timeline() if e.task_id == task_id)
        step = next(s for s in entry.steps if s.key == HELMRELEASE)
        assert step.status == "FAILED", step
        assert entry.result == "FAILED", entry
        status = await _styrmin_deployment_status(api, namespace)
        assert status.get("displayState") == "Error", status
        assert not _is_true(status, "HelmReleaseReady"), status
        helmrelease = await _helmrelease(api, namespace)
        flux_status = helmrelease.get("status") or {}
        ready = _condition(flux_status, "Ready")
        assert not (
            ready.get("status") == "True"
            and ready.get("observedGeneration") == helmrelease["metadata"]["generation"]
        ), flux_status
        remediated = _condition(flux_status, "Remediated")
        if (
            ready.get("reason") == "Progressing"
            and remediated.get("status") == "True"
            and ready.get("lastTransitionTime", "")
            >= remediated.get("lastTransitionTime", "")
        ):
            return status
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"FluxCD did not try the upgrade again within {RETRY_TIMEOUT}s: {flux_status}"
            )
        await asyncio.sleep(POLL_INTERVAL)


async def _manifest_with_image(
    client: StyrminClient, deployment: dict[str, Any], image: str
) -> ResolvedManifest:
    """The deployment's current state as an apply manifest, with ``image`` on the server component."""
    stored = await client.deployments.get(deployment["deployment_id"])
    environment = await client.environments.get(
        environment_id=deployment["environment_id"]
    )
    config = stored.config or {}
    # The manifest replaces the whole config, so it must carry every stored key.
    assert set(config) <= {"env_vars", "components"}, config
    env_vars = config.get("env_vars") or {}
    return ResolvedManifest(
        name=stored.name,
        driver="failing-actions",
        version=stored.application_version,
        environment=environment.name,
        config={
            "env_vars": [
                {"name": name, "value": value} for name, value in env_vars.items()
            ],
            "components": [{"name": "server", "image": image}],
        },
        source_path=Path("task-steps.yaml"),
    )


def _failure_cause_pods(image: str) -> list[dict[str, Any]]:
    """A pod that no node accepts, a pod whose init container exits with 3, and a pod
    whose sidecar fails its readiness probe."""
    container = {
        "name": "app",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "command": ["sh", "-c", "sleep 3600"],
    }
    return [
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": NOT_SCHEDULED_POD},
            "spec": {
                "nodeSelector": {"styrmin.io/e2e-missing-node": "true"},
                "containers": [container],
                "terminationGracePeriodSeconds": 0,
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": INIT_FAILING_POD},
            "spec": {
                "initContainers": [
                    {
                        "name": "fail",
                        "image": image,
                        "imagePullPolicy": "IfNotPresent",
                        "command": ["sh", "-c", "exit 3"],
                    }
                ],
                "containers": [container],
                "terminationGracePeriodSeconds": 0,
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": SIDECAR_NOT_READY_POD},
            "spec": {
                "initContainers": [
                    {
                        **container,
                        "name": "proxy",
                        "restartPolicy": "Always",
                        "readinessProbe": {
                            "exec": {"command": ["sh", "-c", "exit 1"]},
                            "periodSeconds": 2,
                        },
                    }
                ],
                "containers": [container],
                "terminationGracePeriodSeconds": 0,
            },
        },
    ]


def _entries(pod: Any, kind: str) -> list[dict[str, Any]]:
    return [e for e in pod.container_statuses or () if e.get("kind") == kind]


async def _delete_pods(
    core: kubeclient.CoreV1Api, namespace: str, names: list[str]
) -> None:
    """Delete the pods and wait until they are gone, so later tests do not list them."""
    for name in names:
        try:
            await core.delete_namespaced_pod(
                name=name, namespace=namespace, grace_period_seconds=0
            )
        except ApiException as exc:
            if exc.status != 404:
                raise
    deadline = time.monotonic() + POD_DELETE_TIMEOUT
    for name in names:
        while True:
            try:
                await core.read_namespaced_pod(name=name, namespace=namespace)
            except ApiException as exc:
                if exc.status == 404:
                    break
                raise
            if time.monotonic() >= deadline:
                raise AssertionError(f"pod {name} still exists in {namespace}")
            await asyncio.sleep(1.0)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.api_only(
    reason=(
        "Upgrades and reads the steps through the SDK; StepListFailures.test.tsx covers how "
        "a failed hook step looks on the page, so the [ui-chromium] variant adds no coverage."
    )
)
@pytest.mark.ci
async def test_hook_action_error_shows_failed_step(
    failing_actions_deployment: dict[str, Any],
) -> None:
    """SC-001 (a): the upgrade action raises; the hook step fails with the error (US2 scenario 5)."""
    client: StyrminClient = failing_actions_deployment["client"]
    hook = await _upgrade_hook_failure(
        client, failing_actions_deployment["deployment_id"], RAISE_VERSION
    )

    assert any(RAISE_MESSAGE in error.message for error in hook.errors), hook.errors
    assert not hook.has_output, hook


@pytest.mark.api_only(
    reason=(
        "Upgrades and reads the step output through the SDK; StepListFailures.test.tsx covers "
        "the output block on the page, so the [ui-chromium] variant adds no coverage."
    )
)
@pytest.mark.ci
async def test_command_output_on_failed_step(
    failing_actions_deployment: dict[str, Any],
) -> None:
    """SC-001 (b): a command run by the action exits with 3; the hook step keeps its output (US2 scenario 3)."""
    client: StyrminClient = failing_actions_deployment["client"]
    hook = await _upgrade_hook_failure(
        client, failing_actions_deployment["deployment_id"], COMMAND_VERSION
    )

    assert hook.has_output, f"the failed hook step has no output: {hook}"
    output = await _step_output(client, hook.id)
    assert output.output is not None
    assert "step-output-1" in output.output, output.output
    assert "step-output-2" in output.output, output.output
    assert not output.output_truncated, output


@pytest.mark.api_only(
    reason=(
        "Breaks a prerequisite with Kubernetes objects and reads the steps through the SDK; "
        "StepListFailures.test.tsx covers the attempts on the page."
    )
)
@pytest.mark.ci
async def test_prerequisite_failure_shows_attempts(
    failing_actions_deployment: dict[str, Any],
) -> None:
    """SC-001 (d): the operator cannot re-create a network policy; one step lists every attempt (US2 scenario 6).

    The quota allows exactly the network policies left after one is deleted, so the
    operator's re-creation fails, and its retry 30 seconds later fails again.
    """
    client: StyrminClient = failing_actions_deployment["client"]
    deployment_id = failing_actions_deployment["deployment_id"]
    namespace = failing_actions_deployment["namespace"]
    await ApiScenarioDriver(client).wait_for_deployment_running(
        deployment_id=deployment_id
    )

    networking = kubeclient.NetworkingV1Api(failing_actions_deployment["api"])
    core = kubeclient.CoreV1Api(failing_actions_deployment["api"])
    policies = (
        await networking.list_namespaced_network_policy(namespace=namespace)
    ).items
    styrmin_policies = (
        await networking.list_namespaced_network_policy(
            namespace=namespace, label_selector=STYRMIN_MANAGED_SELECTOR
        )
    ).items
    assert styrmin_policies, (
        f"no network policy of the operator in {namespace}: {[p.metadata.name for p in policies]}"
    )
    victim = styrmin_policies[0].metadata.name

    # The quota comes first, so the operator's drift check cannot re-create the policy.
    await core.create_namespaced_resource_quota(
        namespace=namespace,
        body=kubeclient.V1ResourceQuota(
            metadata=kubeclient.V1ObjectMeta(name=QUOTA_NAME),
            spec=kubeclient.V1ResourceQuotaSpec(
                hard={NETWORK_POLICY_COUNT: str(len(policies) - 1)}
            ),
        ),
    )
    try:
        await _wait_for_quota(core, namespace)
        await networking.delete_namespaced_network_policy(
            name=victim, namespace=namespace
        )

        task = await client.deployments.update(
            deployment_id,
            input=UpdateDeploymentInput(
                envVars=[EnvVarInput(name="TASK_STEPS_E2E", value="prerequisites")]
            ),
        )
        assert task is not None, "the update dispatched no task"
        entry, step = await _wait_for_step(
            _timeline_reader(client, deployment_id),
            lambda entry: entry.task_id == str(task.id),
            PREREQUISITES,
            lambda _, step: step.status == "FAILED" and step.attempt_count > 1,
            timeout=PREREQUISITE_ATTEMPTS_TIMEOUT,
        )
    finally:
        await core.delete_namespaced_resource_quota(
            name=QUOTA_NAME, namespace=namespace
        )

    assert entry.task_type == "update_instance", entry
    assert step.name == "Create network policies and secrets", step
    # The attempt count can be one above the operator's retries, so only require
    # errors from more than one attempt.
    assert len({error.attempt for error in step.errors}) > 1, step.errors
    for error in step.errors:
        assert "exceeded quota" in error.message, error
        assert QUOTA_NAME in error.message, error
    # The steps after the prerequisites wait for them.
    later = {
        s.key: s.status
        for s in entry.steps
        if s.key.startswith("operator:") and s.key != PREREQUISITES
    }
    assert set(later.values()) == {"PENDING"}, later


@pytest.mark.api_only(
    reason=(
        "Deletes the namespace with the Kubernetes API and updates through the SDK; "
        "the namespace write happens in the agent, so the page adds no coverage."
    )
)
@pytest.mark.ci
async def test_update_recreates_a_missing_namespace(
    failing_actions_deployment: dict[str, Any],
) -> None:
    """#313: an update of a deployment whose namespace does not exist creates it.

    Deleting the namespace leaves the deployment's instance in the database, as a
    create task that stopped before its namespace step does, so the update runs
    ``update_instance_crd``.
    """
    client: StyrminClient = failing_actions_deployment["client"]
    deployment_id = failing_actions_deployment["deployment_id"]
    namespace = failing_actions_deployment["namespace"]
    api = failing_actions_deployment["api"]
    driver = ApiScenarioDriver(client)
    await driver.wait_for_deployment_running(deployment_id=deployment_id)

    core = kubeclient.CoreV1Api(api)
    await core.delete_namespace(name=namespace)
    await _wait_for_namespace_gone(core, namespace)

    task = await client.deployments.update(
        deployment_id,
        input=UpdateDeploymentInput(
            envVars=[EnvVarInput(name="TASK_STEPS_E2E", value="missing-namespace")]
        ),
    )
    assert task is not None, "the update dispatched no task"
    entry, step = await _wait_for_step(
        _timeline_reader(client, deployment_id),
        lambda entry: entry.task_id == str(task.id),
        RESOURCE_WRITE,
        lambda entry, _: entry.result != "RUNNING",
        timeout=RECREATE_TIMEOUT,
    )

    assert entry.task_type == "update_instance", entry
    assert step.status == "SUCCEEDED", step
    assert entry.result == "SUCCEEDED", entry
    await core.read_namespace(name=namespace)
    assert (await _styrmin_deployment_status(api, namespace)).get("phase"), namespace
    await driver.wait_for_deployment_running(deployment_id=deployment_id)


@pytest.mark.api_only(
    reason=(
        "Creates pods with the Kubernetes API and reads the pod statuses through the SDK; "
        "PodRow.test.tsx covers how the Pods tab shows them, so the [ui-chromium] variant "
        "adds no coverage."
    )
)
@pytest.mark.ci
async def test_pod_statuses_name_scheduling_and_init_container_failures(
    failing_actions_deployment: dict[str, Any],
    simple_app_image: str,
) -> None:
    """#574: the stored pod statuses say why a pod is not scheduled and which init container fails.

    They also tell a sidecar apart from an init container. The agent reports every
    pod of the deployment's namespace, so the test adds three pods there and reads
    them back through the SDK, as the Pods tab and the failed step do. It deletes
    them before the HelmRelease test, whose step error lists the pods of the
    namespace.
    """
    client: StyrminClient = failing_actions_deployment["client"]
    deployment_id = failing_actions_deployment["deployment_id"]
    namespace = failing_actions_deployment["namespace"]
    core = kubeclient.CoreV1Api(failing_actions_deployment["api"])
    names = [NOT_SCHEDULED_POD, INIT_FAILING_POD, SIDECAR_NOT_READY_POD]
    try:
        # Inside the try, so a failed second creation still deletes the first pod.
        for pod in _failure_cause_pods(simple_app_image):
            await core.create_namespaced_pod(namespace=namespace, body=pod)
        deadline = time.monotonic() + POD_CAUSES_TIMEOUT
        while True:
            pods = {
                pod.pod_name: pod
                for pod in await client.deployments.get_pod_statuses(deployment_id)
            }
            not_scheduled = pods.get(NOT_SCHEDULED_POD)
            init_failing = pods.get(INIT_FAILING_POD)
            sidecar_pod = pods.get(SIDECAR_NOT_READY_POD)
            if (
                not_scheduled is not None
                and _entries(not_scheduled, "pod")
                and init_failing is not None
                and any(
                    e.get("restart_count", 0) >= 1
                    for e in _entries(init_failing, "init")
                )
                and sidecar_pod is not None
                and any(
                    e.get("state") == "running"
                    for e in _entries(sidecar_pod, "container")
                )
            ):
                break
            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"no failure causes in the pod statuses after {POD_CAUSES_TIMEOUT}s: "
                    f"{not_scheduled!r} {init_failing!r} {sidecar_pod!r}"
                )
            await asyncio.sleep(POLL_INTERVAL)
    finally:
        await _delete_pods(core, namespace, names)

    # The pod that no node accepts: the PodScheduled condition, its reason and message.
    assert not_scheduled.container_statuses[0]["kind"] == "pod", not_scheduled
    [scheduling] = _entries(not_scheduled, "pod")
    assert scheduling["name"] == "PodScheduled", scheduling
    assert scheduling["state"] == "waiting:Unschedulable", scheduling
    assert "node affinity/selector" in (scheduling["message"] or ""), scheduling
    assert _entries(not_scheduled, "container") == [], not_scheduled

    # The pod whose init container fails: the init container, before the container.
    kinds = [e.get("kind") for e in init_failing.container_statuses]
    assert kinds == ["init", "container"], init_failing
    [init] = _entries(init_failing, "init")
    assert init["name"] == "fail", init
    assert init["state"] in {
        "running",
        "terminated:Error",
        "waiting:CrashLoopBackOff",
    }, init
    # kubectl counts the init container's restarts while the pod initializes.
    assert init_failing.restart_count == init["restart_count"] >= 1, init_failing
    [app] = _entries(init_failing, "container")
    assert app["state"] == "waiting:PodInitializing", app

    # The pod whose sidecar fails its readiness probe: the sidecar is not an init
    # container, and the container started next to it.
    kinds = [e.get("kind") for e in sidecar_pod.container_statuses]
    assert kinds == ["sidecar", "container"], sidecar_pod
    [sidecar] = _entries(sidecar_pod, "sidecar")
    assert (sidecar["name"], sidecar["state"], sidecar["ready"]) == (
        "proxy",
        "running",
        False,
    ), sidecar
    [app] = _entries(sidecar_pod, "container")
    assert app["state"] == "running", app


@pytest.mark.ci
async def test_helmrelease_failure_shows_fluxcd_reason(
    scenario_driver: ScenarioDriver,
    failing_actions_deployment: dict[str, Any],
    read_only_client: StyrminClient,
) -> None:
    """SC-001 (c): FluxCD cannot roll out an image that does not exist (US2 scenario 1, SC-004, US5 scenario 3).

    Runs last in the module: it applies an image override that cannot be pulled with
    ``apply(wait=True)``. The HelmRelease step fails at the operator's readiness
    timeout with FluxCD's reason as its detail and the pods' ``ImagePullBackOff`` or
    ``ErrImagePull`` in its error, and the apply's ``failure_reason`` names that
    step. A ``READ_ONLY`` user then reads the same steps, errors and command output
    as the admin. After FluxCD's rollback, FluxCD tries the upgrade again instead of
    reporting the rolled-back release Ready, and the step, the task result and the
    deployment stay failed.
    """
    admin: StyrminClient = failing_actions_deployment["client"]
    deployment_id = failing_actions_deployment["deployment_id"]
    scenario_driver.attach_to_deployment(
        environment_id=failing_actions_deployment["environment_id"]
    )
    await scenario_driver.wait_for_deployment_running(deployment_id=deployment_id)
    admin_timeline = _timeline_reader(admin, deployment_id)
    earlier_tasks = {entry.task_id for entry in await admin_timeline()}

    manifest = await _manifest_with_image(
        admin, failing_actions_deployment, MISSING_IMAGE
    )
    started = time.monotonic()
    applying = asyncio.create_task(admin.deployments.apply(manifest, wait=True))
    try:
        entry, step = await _wait_for_step(
            lambda: scenario_driver.get_deployment_timeline(
                deployment_id=deployment_id
            ),
            lambda entry: (
                entry.task_type == "update_instance"
                and entry.task_id not in earlier_tasks
            ),
            HELMRELEASE,
            # The UI reads the result and the steps one after the other, so both must agree.
            lambda entry, step: step.status == "FAILED" and entry.result != "RUNNING",
            timeout=HELMRELEASE_FAILURE_BUDGET - (time.monotonic() - started),
            interval=POLL_INTERVAL,
        )
        outcome = await applying
    finally:
        applying.cancel()

    # US3 scenario 1: the HelmRelease failure fails the task whose flow succeeded.
    assert entry.result == "FAILED", entry
    assert step.name == "Install or upgrade the HelmRelease", step
    assert step.detail, f"the HelmRelease step has no FluxCD reason: {step}"
    assert any(
        reason in error.message
        for error in step.errors
        for reason in IMAGE_PULL_REASONS
    ), step.errors
    steps = {s.key: s.status for s in entry.steps}
    assert steps[PREREQUISITES] == "SUCCEEDED", steps

    # US5 scenario 3: the wait read the failed step when it saw the failure.
    assert outcome.action == "failed", outcome
    assert str(outcome.task_id) == entry.task_id, outcome
    # Errors are only ever appended, so the reason's error is in a later read.
    errors = next(
        s.errors
        for s in _steps_by_task(await admin_timeline())[entry.task_id]
        if s.id == step.id
    )
    assert outcome.failure_reason in {
        f'step "{step.name}" failed: {error.message}' for error in errors
    }, (outcome.failure_reason, errors)

    # SC-004: a READ_ONLY user reads the same steps, errors and output. A step can
    # change between two reads, so the views are read again until they match.
    reader_timeline = _timeline_reader(read_only_client, deployment_id)
    deadline = time.monotonic() + READ_ONLY_MATCH_TIMEOUT
    while True:
        expected = _steps_by_task(await admin_timeline())
        actual = _steps_by_task(await reader_timeline())
        if actual == expected or time.monotonic() >= deadline:
            break
        await asyncio.sleep(3.0)
    assert actual == expected, "the READ_ONLY user reads other steps than the admin"
    # Errors are only ever appended, so the reader sees the failure the driver saw.
    read = next(s for s in actual[entry.task_id] if s.id == step.id)
    assert read.errors[: len(step.errors)] == step.errors, read.errors
    for task_steps in expected.values():
        for with_output in (s for s in task_steps if s.has_output):
            assert await _step_output(
                read_only_client, with_output.id
            ) == await _step_output(admin, with_output.id)

    # FluxCD rolls the upgrade back and then tries it again, because the post-render
    # override is still not applied. The rollout stays failed.
    namespace = failing_actions_deployment["namespace"]
    api = failing_actions_deployment["api"]
    await _wait_for_rollback(api, namespace)
    cr_status = await _assert_failure_stays_while_fluxcd_retries(
        admin_timeline, entry.task_id, api, namespace
    )
    assert cr_status.get("phase") != "Ready", cr_status
    deployment = await admin.deployments.get(deployment_id)
    assert deployment.status == "failed", deployment.status
    # A reloaded page shows the empty timeline until its query returns, so read again.
    final, final_step = await _wait_for_step(
        lambda: scenario_driver.get_deployment_timeline(deployment_id=deployment_id),
        lambda e: e.task_id == entry.task_id,
        HELMRELEASE,
        lambda e, s: True,
        timeout=READ_ONLY_MATCH_TIMEOUT,
        interval=POLL_INTERVAL,
    )
    assert final.result == "FAILED", final
    assert final_step.status == "FAILED", final
