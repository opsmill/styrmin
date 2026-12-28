"""E2E: replace the agent pod while operations run (specs/agent-without-prefect, user story 4, T085).

Three deployments in the session's environment:

- deployment 1 runs the ``failing-actions`` test driver, whose upgrade to a
  version with the local label ``+migrate`` runs a migration Job of
  ``MIGRATE_SECONDS`` in the upgrade hook;
- deployments 2 and 3 run ``simple-app``, which Velero backs up.

The test:

1. deletes the agent pod while the migration Job of an upgrade of deployment 1
   runs. The operation fails with ``AGENT_LOST`` and the task and its hook step
   fail within 60 s, the steps that completed keep their result, the Job keeps
   running and the hook does not run again (SC-007, FR-025);
2. deletes the agent pod while the Velero Backup of deployment 2 runs. The
   backup resumes and completes with one Backup object (SC-008);
3. restores a backup of deployment 3 three times and stops the agent at a
   different stage each time: after the namespace was deleted, while the
   Velero Restore runs, and after the Restore completed. Each restore resumes
   and completes with one Restore object, without a second deletion of the
   namespace, and the backup's instance is the active instance (SC-008,
   FR-026, FR-027);
4. checks after every replacement that the new agent pod is a new pod that
   mounts no persistent volume (SC-002, FR-028);
5. kills the task-worker's flow run process while an upgrade of deployment 1
   waits on its operation. The task fails, the operation fails with
   ``PARENT_ENDED``, and the deployment stays reserved until the operation's
   lease expires (critique E10).

**Making the stages deterministic.** The test reads the operation's checkpoint
from the Styrmin database (``psql`` in the PostgreSQL pod) and holds the
cluster at the stage it needs, rather than sleeping:

- "after the namespace was deleted": a ConfigMap with a finalizer keeps the
  namespace terminating while the first attempt waits at checkpoint
  ``namespace_delete_requested``. Once the hold is the only finalizer left
  (the agent's operator has finalized the StyrminDeployment), the test scales
  the agent Deployment to 0, which deletes its pod, removes the finalizer,
  waits until the namespace is gone and scales the agent back to 1, so the
  namespace is gone and no Restore exists when the operation resumes;
- "while the Backup or Restore runs": Velero is scaled to 0 before the
  operation starts, so the Velero object stays in a non-terminal phase after
  checkpoint ``backup_created`` or ``restore_created``. Velero is scaled back
  to 1 once the resumed attempt runs;
- "after the Restore completed": the agent Deployment is scaled to 0 (which
  deletes its pod) at checkpoint ``restore_created``, Velero then completes the
  Restore, and the agent is scaled back to 1.

``test_worker_death_recovery.py`` kills the whole task-worker pod in
``shard_general`` with a probe flow, not an agent operation, so it is not
extended here: this test restarts the agent, which needs its own shard.
"""

from __future__ import annotations

import asyncio
import subprocess
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest
from kubernetes_asyncio import client as kubeclient
from kubernetes_asyncio.client import ApiException
from styrmin_sdk import StyrminClient

from tests.e2e.drivers import ScenarioDriver, StepRef, TimelineEntry
from tests.e2e.test_backup_restore import (
    COMPLETED_RESTORE_STEPS,
    DEPLOYMENT_RUNNING_TIMEOUT_SECONDS,
    FANOUT_RECONCILE_TIMEOUT_SECONDS,
    SIMPLE_APP_UPGRADED_VERSION,
    SIMPLE_APP_VERSION,
    wait_for_pods_ready,
)
from tests.e2e.test_task_steps import UPGRADE_HOOK, _timeline_reader, _wait_for_step

pytestmark = [
    pytest.mark.ci,
    pytest.mark.shard_agent_recovery,
    pytest.mark.api_only(
        reason="Deletes the agent pod and the task-worker's flow run process and "
        "reads agent operations from the database; the deployments, upgrades, "
        "backups and restores go through the SDK. The page shows the same task "
        "and steps, which test_task_steps.py covers under ui-chromium."
    ),
]

STYRMIN_NAMESPACE = "styrmin"
VELERO_NAMESPACE = "styrmin"
VELERO_DEPLOYMENT = "velero"
AGENT_SELECTOR = "app.kubernetes.io/component=agent"
TASK_WORKER_SELECTOR = "app.kubernetes.io/component=task-worker"
POSTGRES_POD = "styrmin-postgresql-0"
ACTION_JOB_SELECTOR = "styrmin.io/action-job=true"
HOLD_FINALIZER = "e2e.styrmin.io/hold"

# Kept in step with fixtures/drivers/failing-actions/actions.py.
MIGRATE_SECONDS = 150
MIGRATE_VERSION = "0.9.0+migrate"
SECOND_MIGRATE_VERSION = "0.9.1+migrate"

#: SC-007: the server reflects a lost agent within 60 s.
INTERRUPTION_DEADLINE_SECONDS = 60.0
#: The lease (30 s), the sweep (10 s) and a new pod's start.
RESUME_TIMEOUT_SECONDS = 180.0
#: The reservation repair runs on reservations older than 60 s, every 10 s.
RESERVATION_RELEASE_TIMEOUT_SECONDS = 150.0


# ---------------------------------------------------------------------------
# Cluster and database helpers
# ---------------------------------------------------------------------------


def _psql(kubeconfig_path: str, sql: str) -> list[list[str]]:
    """Run ``sql`` in the Styrmin database; one list of columns per row."""
    result = subprocess.run(
        [
            "kubectl",
            "--kubeconfig",
            kubeconfig_path,
            "exec",
            "-n",
            STYRMIN_NAMESPACE,
            POSTGRES_POD,
            "--",
            "sh",
            "-c",
            'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" psql -U "$POSTGRES_USER" '
            '-d "$POSTGRES_DATABASE" -At -F "|" -c "$0"',
            sql,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.split("|") for line in result.stdout.splitlines() if line]


async def _operations(
    kubeconfig_path: str, parent_column: str, parent_id: str
) -> list[dict[str, str]]:
    """The agent operations of a task, backup or restore, oldest first."""
    rows = await asyncio.to_thread(
        _psql,
        kubeconfig_path,
        "SELECT id, status, coalesce(checkpoint, ''), attempt, "
        "coalesce(error_code, ''), "
        "coalesce((lease_expires_at > now())::text, 'false') "
        f"FROM agentoperation WHERE {parent_column} = '{parent_id}' "
        "ORDER BY created_at",
    )
    return [
        {
            "id": row[0],
            "status": row[1].upper(),
            "checkpoint": row[2],
            "attempt": row[3],
            "error_code": row[4],
            "lease_unexpired": row[5],
        }
        for row in rows
    ]


async def _wait_for_operation(
    kubeconfig_path: str,
    parent_column: str,
    parent_id: str,
    done: Callable[[dict[str, str]], bool],
    *,
    timeout: float,
    what: str,
    interval: float = 0.5,
) -> dict[str, str]:
    """Poll the parent's single operation until ``done`` holds."""
    deadline = time.monotonic() + timeout
    last: list[dict[str, str]] = []
    while time.monotonic() < deadline:
        last = await _operations(kubeconfig_path, parent_column, parent_id)
        if len(last) == 1 and done(last[0]):
            return last[0]
        await asyncio.sleep(interval)
    raise AssertionError(f"{what} not reached within {timeout}s; operations: {last}")


async def _reservation(kubeconfig_path: str, deployment_id: str) -> list[list[str]]:
    return await asyncio.to_thread(
        _psql,
        kubeconfig_path,
        "SELECT holder_kind, holder_id FROM deploymentreservation "
        f"WHERE deployment_id = '{deployment_id}'",
    )


async def _agent_pods(core: kubeclient.CoreV1Api) -> list[Any]:
    pods = await core.list_namespaced_pod(
        STYRMIN_NAMESPACE, label_selector=AGENT_SELECTOR
    )
    return [pod for pod in pods.items if pod.metadata.deletion_timestamp is None]


def _ready(pod: Any) -> bool:
    return pod.status.phase == "Running" and any(
        condition.type == "Ready" and condition.status == "True"
        for condition in pod.status.conditions or []
    )


async def _the_agent_pod(core: kubeclient.CoreV1Api) -> Any:
    deadline = time.monotonic() + RESUME_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        ready = [pod for pod in await _agent_pods(core) if _ready(pod)]
        if len(ready) == 1:
            return ready[0]
        await asyncio.sleep(1)
    raise AssertionError("no single ready agent pod")


async def _delete_agent_pod(core: kubeclient.CoreV1Api) -> Any:
    """Delete the running agent pod at once, as a node failure would; returns it."""
    pod = await _the_agent_pod(core)
    await core.delete_namespaced_pod(
        pod.metadata.name,
        STYRMIN_NAMESPACE,
        grace_period_seconds=0,
        body=kubeclient.V1DeleteOptions(grace_period_seconds=0),
    )
    return pod


async def _new_agent_pod(core: kubeclient.CoreV1Api, old_pod: Any) -> Any:
    """Wait for the agent pod that replaces ``old_pod`` and check it carries no state.

    SC-002, FR-028: the new pod is a new pod, and none of its volumes is a
    persistent volume or a host path that could hold the old pod's state.
    """
    deadline = time.monotonic() + RESUME_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        pods = [
            pod
            for pod in await _agent_pods(core)
            if pod.metadata.uid != old_pod.metadata.uid and _ready(pod)
        ]
        if pods:
            (pod,) = pods
            for volume in pod.spec.volumes or []:
                assert volume.persistent_volume_claim is None, volume
                assert volume.host_path is None, volume
            return pod
        await asyncio.sleep(1)
    raise AssertionError(f"no agent pod replaced {old_pod.metadata.name}")


async def _agent_log(core: kubeclient.CoreV1Api, pod: Any) -> str:
    return await core.read_namespaced_pod_log(
        pod.metadata.name, STYRMIN_NAMESPACE, container="agent"
    )


async def _scale(apps: kubeclient.AppsV1Api, name: str, replicas: int) -> None:
    await apps.patch_namespaced_deployment_scale(
        name, STYRMIN_NAMESPACE, {"spec": {"replicas": replicas}}
    )


async def _agent_deployment_name(apps: kubeclient.AppsV1Api) -> str:
    deployments = await apps.list_namespaced_deployment(
        STYRMIN_NAMESPACE, label_selector=AGENT_SELECTOR
    )
    (deployment,) = deployments.items
    return deployment.metadata.name


async def _wait_for_no_pods(
    core: kubeclient.CoreV1Api, selector: str, timeout: float = 120.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pods = await core.list_namespaced_pod(
            STYRMIN_NAMESPACE, label_selector=selector
        )
        if not pods.items:
            return
        await asyncio.sleep(1)
    raise AssertionError(f"pods {selector} still exist after {timeout}s")


async def _scale_velero(
    apps: kubeclient.AppsV1Api, core: kubeclient.CoreV1Api, replicas: int
) -> None:
    await _scale(apps, VELERO_DEPLOYMENT, replicas)
    selector = "app.kubernetes.io/name=velero,name=velero"
    if replicas == 0:
        await _wait_for_no_pods(core, selector)
        return
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        pods = await core.list_namespaced_pod(
            STYRMIN_NAMESPACE, label_selector=selector
        )
        if any(_ready(pod) for pod in pods.items):
            return
        await asyncio.sleep(2)
    raise AssertionError("Velero did not come back")


async def _velero_objects(
    api: kubeclient.ApiClient, plural: str, label: str, value: str
) -> list[dict[str, Any]]:
    listed = await kubeclient.CustomObjectsApi(api).list_namespaced_custom_object(
        "velero.io", "v1", VELERO_NAMESPACE, plural, label_selector=f"{label}={value}"
    )
    return listed["items"]


async def _namespace(core: kubeclient.CoreV1Api, name: str) -> Any | None:
    try:
        return await core.read_namespace(name)
    except ApiException as exc:
        if exc.status == 404:
            return None
        raise


async def _wait(
    check: Callable[[], Awaitable[bool]], *, timeout: float, what: str
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await check():
            return
        await asyncio.sleep(1)
    raise AssertionError(f"{what} not reached within {timeout}s")


async def _action_jobs(batch: kubeclient.BatchV1Api, namespace: str) -> list[Any]:
    jobs = await batch.list_namespaced_job(
        namespace, label_selector=ACTION_JOB_SELECTOR
    )
    return list(jobs.items)


def _kill_flow_run_processes(kubeconfig_path: str, pod_name: str) -> str:
    """Kill every flow run process (``python -m prefect.engine``) of the task-worker pod.

    The worker process survives and reports the runs ``Crashed``, which runs
    their ``on_crashed`` hooks. Returns the killed process ids.
    """
    script = (
        "import os, signal\n"
        "marker = b'prefect.' + b'engine'\n"
        "killed = []\n"
        "for pid in os.listdir('/proc'):\n"
        "    if not pid.isdigit() or int(pid) == os.getpid():\n"
        "        continue\n"
        "    try:\n"
        "        cmdline = open('/proc/' + pid + '/cmdline', 'rb').read()\n"
        "    except OSError:\n"
        "        continue\n"
        "    if marker in cmdline:\n"
        "        os.kill(int(pid), signal.SIGKILL)\n"
        "        killed.append(pid)\n"
        "print(' '.join(killed))\n"
    )
    result = subprocess.run(
        [
            "kubectl",
            "--kubeconfig",
            kubeconfig_path,
            "exec",
            "-n",
            STYRMIN_NAMESPACE,
            pod_name,
            "--",
            "python",
            "-c",
            script,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _step(entry: TimelineEntry, key: str) -> StepRef:
    return next(step for step in entry.steps if step.key == key)


# ---------------------------------------------------------------------------
# The test
# ---------------------------------------------------------------------------


@pytest.mark.e2e
async def test_agent_replacement_recovery(
    styrmin_resources: dict,
    session_scenario_driver: tuple[ScenarioDriver, StyrminClient],
    git_server: dict[str, str],
    simple_app_image: str,  # noqa: ARG001 — the deployments and the Job run this image
    simple_app_image_v2: str,  # noqa: ARG001 — deployment 3 is upgraded to 0.2.0
    velero_ready: None,  # noqa: ARG001 — Velero runs before backups and restores
    vcluster: dict,
) -> None:
    driver, client = session_scenario_driver
    kubeconfig_path = vcluster["kubeconfig_path"]
    api: kubeclient.ApiClient = vcluster["api"]
    core = kubeclient.CoreV1Api(api)
    apps = kubeclient.AppsV1Api(api)
    batch = kubeclient.BatchV1Api(api)
    environment_id = styrmin_resources["environment_id"]
    agent_deployment = await _agent_deployment_name(apps)

    # -- Three deployments ----------------------------------------------------
    await driver.load_driver_version(
        git_url=git_server["failing-actions"], ref="master"
    )
    suffix = uuid4().hex[:6]
    created = []
    for index, driver_name in enumerate(
        ("failing-actions", "simple-app", "simple-app"), start=1
    ):
        created.append(
            await driver.create_deployment(
                driver=driver_name,
                version=SIMPLE_APP_VERSION,
                environment_id=environment_id,
                name=f"recovery-{index}-{suffix}",
                service_name_overrides=[
                    {
                        "driverServiceName": "simple-app",
                        "overrideName": f"rec{index}{suffix}",
                    }
                ],
            )
        )
    ids = [str(deployment.id) for deployment in created]
    namespaces = [f"styrmin-{deployment_id}" for deployment_id in ids]
    for deployment_id, namespace in zip(ids, namespaces, strict=True):
        await driver.wait_for_deployment_running(
            deployment_id=deployment_id, timeout=DEPLOYMENT_RUNNING_TIMEOUT_SECONDS
        )
        await wait_for_pods_ready(kubeconfig_path, namespace)
    deployment_1, deployment_2, deployment_3 = ids
    namespace_1, _, namespace_3 = namespaces

    try:
        await _hook_interrupted_by_agent_replacement(
            client, kubeconfig_path, core, batch, deployment_1, namespace_1
        )
        await _backup_resumed_after_agent_replacement(
            client, kubeconfig_path, api, core, apps, deployment_2
        )
        await _restores_resumed_at_each_stage(
            client,
            driver,
            kubeconfig_path,
            api,
            core,
            apps,
            agent_deployment,
            deployment_3,
            namespace_3,
        )
        await _task_worker_killed_while_an_operation_runs(
            client, kubeconfig_path, core, batch, deployment_1, namespace_1
        )
        # The server's decision for each resumed operation, for the evidence.
        server_log = subprocess.run(
            [
                "kubectl",
                "--kubeconfig",
                kubeconfig_path,
                "logs",
                "-n",
                STYRMIN_NAMESPACE,
                "deploy/styrmin-server",
            ],
            capture_output=True,
            text=True,
        ).stdout
        for line in server_log.splitlines():
            if "observed" in line or "agent_operation_lease_expired" in line:
                print(f"server: {line}")
    finally:
        # Leave Velero and the agent running for whatever runs next.
        await _scale(apps, VELERO_DEPLOYMENT, 1)
        await _scale(apps, agent_deployment, 1)


# ---------------------------------------------------------------------------
# 1. Interrupted hook (SC-007, FR-025)
# ---------------------------------------------------------------------------


async def _hook_interrupted_by_agent_replacement(
    client: StyrminClient,
    kubeconfig_path: str,
    core: kubeclient.CoreV1Api,
    batch: kubeclient.BatchV1Api,
    deployment_id: str,
    namespace: str,
) -> None:
    task = await client.deployments.update_version(deployment_id, MIGRATE_VERSION)
    assert task is not None
    task_id = str(task.id)
    read_timeline = _timeline_reader(client, deployment_id)

    # The hook step runs and its migration Job has a running pod.
    await _wait_for_step(
        read_timeline,
        lambda entry: entry.task_id == task_id,
        UPGRADE_HOOK,
        lambda _entry, step: step.status == "RUNNING",
        timeout=300,
        interval=1,
    )

    async def job_active() -> bool:
        jobs = await _action_jobs(batch, namespace)
        return len(jobs) == 1 and (jobs[0].status.active or 0) >= 1

    await _wait(job_active, timeout=120, what="a running migration Job")
    (job,) = await _action_jobs(batch, namespace)
    (before,) = [entry for entry in await read_timeline() if entry.task_id == task_id]
    succeeded_before = {step.key for step in before.steps if step.status == "SUCCEEDED"}
    assert succeeded_before, before.steps

    old_pod = await _delete_agent_pod(core)
    deleted_at = time.monotonic()

    operation = await _wait_for_operation(
        kubeconfig_path,
        "task_id",
        task_id,
        lambda op: op["status"] == "FAILED",
        timeout=INTERRUPTION_DEADLINE_SECONDS,
        what="the upgrade operation failing",
    )
    assert operation["error_code"] == "AGENT_LOST", operation
    assert operation["attempt"] == "1", operation

    entry, hook = await _wait_for_step(
        read_timeline,
        lambda entry: entry.task_id == task_id,
        UPGRADE_HOOK,
        lambda entry, step: step.status == "FAILED" and entry.task_status == "failed",
        timeout=INTERRUPTION_DEADLINE_SECONDS,
        interval=1,
    )
    elapsed = time.monotonic() - deleted_at
    assert elapsed <= INTERRUPTION_DEADLINE_SECONDS, (
        f"the task and the hook step failed {elapsed:.0f}s after the agent pod "
        "was deleted (SC-007 allows 60 s)"
    )
    assert hook.attempt_count == 1, hook
    # The steps that completed before the interruption keep their result.
    assert {
        step.key for step in entry.steps if step.status == "SUCCEEDED"
    } >= succeeded_before, entry.steps

    # The Job the hook started keeps running.
    running = await batch.read_namespaced_job(job.metadata.name, namespace)
    assert running.metadata.uid == job.metadata.uid
    assert (running.status.active or 0) >= 1, running.status

    await _new_agent_pod(core, old_pod)

    # The hook is not replayed: no second Job, no second operation, one attempt.
    async def job_done() -> bool:
        current = await batch.read_namespaced_job(job.metadata.name, namespace)
        return bool(current.status.succeeded)

    await _wait(
        job_done, timeout=MIGRATE_SECONDS + 120, what="the migration Job ending"
    )
    jobs = await _action_jobs(batch, namespace)
    assert [item.metadata.uid for item in jobs] == [job.metadata.uid], jobs
    operations = await _operations(kubeconfig_path, "task_id", task_id)
    assert len(operations) == 1 and operations[0]["attempt"] == "1", operations
    entries = [e for e in await read_timeline() if e.task_id == task_id]
    assert _step(entries[0], UPGRADE_HOOK).attempt_count == 1, entries


# ---------------------------------------------------------------------------
# 2. Backup resumed (SC-008)
# ---------------------------------------------------------------------------


async def _backup_resumed_after_agent_replacement(
    client: StyrminClient,
    kubeconfig_path: str,
    api: kubeclient.ApiClient,
    core: kubeclient.CoreV1Api,
    apps: kubeclient.AppsV1Api,
    deployment_id: str,
) -> None:
    deployment = await client.deployments.get(deployment_id)
    assert deployment.application_instance is not None
    await _scale_velero(apps, core, 0)
    backup = await client.backups.create_backup(
        instance_id=str(deployment.application_instance.id)
    )
    backup_id = str(backup.id)
    await _wait_for_operation(
        kubeconfig_path,
        "backup_id",
        backup_id,
        lambda op: op["checkpoint"] == "backup_created",
        timeout=180,
        what="checkpoint backup_created",
    )
    (velero_backup,) = await _velero_objects(
        api, "backups", "styrmin.io/backup-id", backup_id
    )
    assert (velero_backup.get("status") or {}).get("phase") in (None, "", "New")

    old_pod = await _delete_agent_pod(core)
    await _new_agent_pod(core, old_pod)
    await _wait_for_operation(
        kubeconfig_path,
        "backup_id",
        backup_id,
        lambda op: op["attempt"] == "2" and op["status"] == "RUNNING",
        timeout=RESUME_TIMEOUT_SECONDS,
        what="the backup resumed by the new agent",
    )
    await _scale_velero(apps, core, 1)

    completed = await client.backups.wait_for_backup(backup_id, max_wait=600)
    assert completed.status == "completed", completed
    backups = await _velero_objects(api, "backups", "styrmin.io/backup-id", backup_id)
    assert [item["metadata"]["uid"] for item in backups] == [
        velero_backup["metadata"]["uid"]
    ], "the resumed backup created a second Velero Backup"
    (operation,) = await _operations(kubeconfig_path, "backup_id", backup_id)
    assert operation["status"] == "SUCCEEDED" and operation["attempt"] == "2", operation


# ---------------------------------------------------------------------------
# 3. Restores resumed at three stages (SC-008, FR-026, FR-027)
# ---------------------------------------------------------------------------


async def _restores_resumed_at_each_stage(
    client: StyrminClient,
    driver: ScenarioDriver,
    kubeconfig_path: str,
    api: kubeclient.ApiClient,
    core: kubeclient.CoreV1Api,
    apps: kubeclient.AppsV1Api,
    agent_deployment: str,
    deployment_id: str,
    namespace: str,
) -> None:
    deployment = await client.deployments.get(deployment_id)
    assert deployment.application_instance is not None
    backed_up_instance_id = str(deployment.application_instance.id)
    backup = await client.backups.create_backup(instance_id=backed_up_instance_id)
    backup_id = str(backup.id)
    completed_backup = await client.backups.wait_for_backup(backup_id, max_wait=600)
    assert completed_backup.status == "completed", completed_backup

    # A later instance is active before the restores: each restore must
    # make the backup's instance active again.
    await client.deployments.update_version(deployment_id, SIMPLE_APP_UPGRADED_VERSION)
    await driver.wait_for_deployment_running(
        deployment_id=deployment_id, timeout=FANOUT_RECONCILE_TIMEOUT_SECONDS
    )
    upgraded = await client.deployments.get(deployment_id)
    assert upgraded.application_instance is not None
    assert str(upgraded.application_instance.id) != backed_up_instance_id

    deletion_line = f"Requested deletion of namespace {namespace}"
    skipped_line = f"Namespace {namespace} does not exist, skipping deletion"

    async def start_restore() -> str:
        restore = await client.backups.create_restore(backup_id=backup_id)
        return str(restore.id)

    async def finish(restore_id: str, agent_pod: Any) -> None:
        restore = await client.backups.wait_for_restore(restore_id, max_wait=900)
        assert restore.status == "completed", restore
        assert [(step.key, step.status.value) for step in restore.steps] == [
            (key, "SUCCEEDED") for key, _ in COMPLETED_RESTORE_STEPS
        ], restore.steps
        restores = await _velero_objects(
            api, "restores", "styrmin.io/restore-id", restore_id
        )
        assert len(restores) == 1, f"{len(restores)} Velero Restores for {restore_id}"
        (operation,) = await _operations(kubeconfig_path, "restore_id", restore_id)
        assert operation["status"] == "SUCCEEDED", operation
        assert operation["attempt"] == "2", operation
        # The resumed attempt never asked for the namespace's deletion (FR-027).
        log = await _agent_log(core, agent_pod)
        assert deletion_line not in log and skipped_line not in log, (
            "the resumed restore deleted the namespace again"
        )
        await driver.wait_for_deployment_running(
            deployment_id=deployment_id, timeout=FANOUT_RECONCILE_TIMEOUT_SECONDS
        )
        await wait_for_pods_ready(kubeconfig_path, namespace)
        restored = await client.deployments.get(deployment_id)
        assert restored.application_instance is not None
        assert str(restored.application_instance.id) == backed_up_instance_id

    # -- a. After the namespace was deleted ----------------------------------
    await core.create_namespaced_config_map(
        namespace,
        kubeclient.V1ConfigMap(
            metadata=kubeclient.V1ObjectMeta(
                name="e2e-hold", finalizers=[HOLD_FINALIZER]
            )
        ),
    )
    restore_id = await start_restore()
    await _wait_for_operation(
        kubeconfig_path,
        "restore_id",
        restore_id,
        lambda op: op["checkpoint"] == "namespace_delete_requested",
        timeout=180,
        what="checkpoint namespace_delete_requested",
    )

    async def terminating() -> bool:
        found = await _namespace(core, namespace)
        return found is not None and found.metadata.deletion_timestamp is not None

    await _wait(terminating, timeout=60, what="the namespace terminating")
    old_pod = await _the_agent_pod(core)
    assert deletion_line in await _agent_log(core, old_pod)

    async def only_the_hold_remains() -> bool:
        # The agent's operator must finalize the StyrminDeployment first: once
        # the agent is stopped, nothing else would.
        found = await _namespace(core, namespace)
        conditions = {
            condition.type: condition.message
            for condition in (found.status.conditions or [] if found else [])
        }
        return (
            conditions.get("NamespaceFinalizersRemaining")
            == f"Some content in the namespace has finalizers remaining: "
            f"{HOLD_FINALIZER} in 1 resource instances"
        )

    await _wait(
        only_the_hold_remains,
        timeout=300,
        what="every finalizer but the test's own released",
    )
    # Scaling the agent to 0 deletes its pod and keeps a new one from claiming
    # the operation before the namespace is gone.
    await _scale(apps, agent_deployment, 0)
    await _wait_for_no_pods(core, AGENT_SELECTOR)
    await core.patch_namespaced_config_map(
        "e2e-hold", namespace, {"metadata": {"finalizers": None}}
    )

    async def namespace_gone() -> bool:
        return await _namespace(core, namespace) is None

    await _wait(namespace_gone, timeout=300, what="the namespace gone")
    assert (
        await _velero_objects(api, "restores", "styrmin.io/restore-id", restore_id)
        == []
    )
    await _scale(apps, agent_deployment, 1)
    new_pod = await _new_agent_pod(core, old_pod)
    await finish(restore_id, new_pod)

    # -- b. While the Velero Restore runs ------------------------------------
    await _scale_velero(apps, core, 0)
    restore_id = await start_restore()
    await _wait_for_operation(
        kubeconfig_path,
        "restore_id",
        restore_id,
        lambda op: op["checkpoint"] == "restore_created",
        timeout=300,
        what="checkpoint restore_created",
    )
    (velero_restore,) = await _velero_objects(
        api, "restores", "styrmin.io/restore-id", restore_id
    )
    assert (velero_restore.get("status") or {}).get("phase") in (None, "", "New")
    old_pod = await _the_agent_pod(core)
    assert deletion_line in await _agent_log(core, old_pod)
    await _delete_agent_pod(core)
    new_pod = await _new_agent_pod(core, old_pod)
    await _wait_for_operation(
        kubeconfig_path,
        "restore_id",
        restore_id,
        lambda op: op["attempt"] == "2" and op["status"] == "RUNNING",
        timeout=RESUME_TIMEOUT_SECONDS,
        what="the restore resumed by the new agent",
    )
    await _scale_velero(apps, core, 1)
    await finish(restore_id, new_pod)

    # -- c. After the Velero Restore completed --------------------------------
    await _scale_velero(apps, core, 0)
    restore_id = await start_restore()
    await _wait_for_operation(
        kubeconfig_path,
        "restore_id",
        restore_id,
        lambda op: op["checkpoint"] == "restore_created",
        timeout=300,
        what="checkpoint restore_created",
    )
    old_pod = await _the_agent_pod(core)
    await _scale(apps, agent_deployment, 0)
    await _wait_for_no_pods(core, AGENT_SELECTOR)
    await _scale_velero(apps, core, 1)

    async def restore_completed() -> bool:
        found = await _velero_objects(
            api, "restores", "styrmin.io/restore-id", restore_id
        )
        return (
            len(found) == 1
            and (found[0].get("status") or {}).get("phase") == "Completed"
        )

    await _wait(restore_completed, timeout=600, what="the Velero Restore completing")
    recreated = await _namespace(core, namespace)
    assert recreated is not None, "Velero did not recreate the namespace"
    await _scale(apps, agent_deployment, 1)
    new_pod = await _new_agent_pod(core, old_pod)
    await finish(restore_id, new_pod)
    after = await _namespace(core, namespace)
    assert after is not None and after.metadata.uid == recreated.metadata.uid, (
        "the namespace Velero restored was deleted again after the resume"
    )


# ---------------------------------------------------------------------------
# 5. Task-worker killed while an operation runs (critique E10)
# ---------------------------------------------------------------------------


async def _task_worker_killed_while_an_operation_runs(
    client: StyrminClient,
    kubeconfig_path: str,
    core: kubeclient.CoreV1Api,
    batch: kubeclient.BatchV1Api,
    deployment_id: str,
    namespace: str,
) -> None:
    task = await client.deployments.update_version(
        deployment_id, SECOND_MIGRATE_VERSION
    )
    assert task is not None
    task_id = str(task.id)
    read_timeline = _timeline_reader(client, deployment_id)
    await _wait_for_step(
        read_timeline,
        lambda entry: entry.task_id == task_id,
        UPGRADE_HOOK,
        lambda _entry, step: step.status == "RUNNING",
        timeout=300,
        interval=1,
    )

    async def job_active() -> bool:
        jobs = await _action_jobs(batch, namespace)
        return any((job.status.active or 0) >= 1 for job in jobs)

    await _wait(job_active, timeout=120, what="a running migration Job")
    running = await _wait_for_operation(
        kubeconfig_path,
        "task_id",
        task_id,
        lambda op: op["status"] == "RUNNING",
        timeout=60,
        what="the upgrade operation running",
    )
    assert await _reservation(kubeconfig_path, deployment_id) == [["TASK", task_id]]

    workers = await core.list_namespaced_pod(
        STYRMIN_NAMESPACE, label_selector=TASK_WORKER_SELECTOR
    )
    killed = ""
    for worker in workers.items:
        killed += await asyncio.to_thread(
            _kill_flow_run_processes, kubeconfig_path, worker.metadata.name
        )
    assert killed, "no flow run process found in the task-worker"

    # The task fails, so its operation fails with PARENT_ENDED.
    await _wait_for_step(
        read_timeline,
        lambda entry: entry.task_id == task_id,
        UPGRADE_HOOK,
        lambda entry, step: entry.task_status == "failed" and step.status == "FAILED",
        timeout=120,
        interval=1,
    )
    operation = await _wait_for_operation(
        kubeconfig_path,
        "task_id",
        task_id,
        lambda op: op["status"] == "FAILED",
        timeout=30,
        what="the upgrade operation failing",
    )
    assert operation["id"] == running["id"]
    assert operation["error_code"] == "PARENT_ENDED", operation

    # The deployment stays reserved while the agent may still run the operation,
    # that is until the operation's former lease expires. The task failed a
    # few seconds after the kill and the agent renews every 10 s for 30 s, so
    # the lease has not expired yet.
    assert operation["lease_unexpired"] == "true", operation
    assert await _reservation(kubeconfig_path, deployment_id) == [["TASK", task_id]], (
        "the reservation was released while the operation could still run"
    )

    async def released() -> bool:
        return await _reservation(kubeconfig_path, deployment_id) == []

    await _wait(
        released,
        timeout=RESERVATION_RELEASE_TIMEOUT_SECONDS,
        what="the reservation released after the operation stopped",
    )
    (stopped,) = await _operations(kubeconfig_path, "task_id", task_id)
    assert stopped["lease_unexpired"] == "false", stopped
