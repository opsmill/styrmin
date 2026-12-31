"""E2E: a workflow continues after the server pod was replaced.

An upgrade of a ``failing-actions`` deployment runs a migration Job in its
upgrade hook. While the Job runs, the test deletes the server pod at once, as a
node failure would. The new server pod executes the workflow again. The
workflow finds the agent operation that it already started and waits for it, so
the upgrade succeeds, and the agent ran the hook and its Job once.
"""

from __future__ import annotations

import asyncio
import json
import time
from uuid import uuid4

import pytest
from styrmin_sdk import StyrminClient

from tests.e2e.conftest import wait_for_ingress_teardown
from tests.e2e.helpers.agent_pod import (
    STYRMIN_NAMESPACE,
    agent_operations,
    kubectl,
    psql,
    workflow_runs,
)
from tests.e2e.test_backup_restore import SIMPLE_APP_VERSION

pytestmark = [
    pytest.mark.ci,
    pytest.mark.shard_general,
    pytest.mark.api_only(
        reason="Deletes the server pod and reads the runs from the database. The "
        "page shows the same task as in test_task_steps.py, which runs under "
        "ui-chromium."
    ),
]

SERVER_SELECTOR = "app.kubernetes.io/component=server,app.kubernetes.io/name=styrmin"
MIGRATE_VERSION = "0.9.0+migrate"
TASK_TIMEOUT_SECONDS = 600.0


def _action_jobs(kubeconfig_path: str, namespace: str) -> list[dict]:
    output = kubectl(
        kubeconfig_path,
        *("get", "jobs", "-n", namespace),
        *("-l", "styrmin.io/action-job=true", "-o", "json"),
    )
    return json.loads(output)["items"]


def _task_status(kubeconfig_path: str, task_id: str) -> str:
    ((status,),) = psql(
        kubeconfig_path, f"SELECT status FROM task WHERE id = '{task_id}'"
    )
    return status.upper()


async def test_an_upgrade_continues_after_the_server_was_replaced(
    styrmin_resources: dict,
    scenario_environment_id: str,
    git_server: dict[str, str],
    simple_app_image: str,  # noqa: ARG001 — the deployment and the Job run this image
    vcluster: dict,
) -> None:
    client: StyrminClient = styrmin_resources["client"]
    kubeconfig = vcluster["kubeconfig_path"]
    await client.drivers.load_version(git_server["failing-actions"], "master")
    suffix = uuid4().hex[:8]
    created = await client.deployments.create(
        driver="failing-actions",
        version=SIMPLE_APP_VERSION,
        environment_id=scenario_environment_id,
        name=f"server-restart-{suffix}",
        service_name_overrides=[
            {"driverServiceName": "simple-app", "overrideName": f"sr{suffix}"}
        ],
    )
    deployment_id = str(created.deployment_id)
    namespace = f"styrmin-{deployment_id}"
    try:
        waited = await client.deployments.wait_for_task(
            created.id, max_wait=TASK_TIMEOUT_SECONDS
        )
        assert waited.failure_reason is None, waited
        upgrade = await client.deployments.update_version(
            deployment_id, MIGRATE_VERSION
        )
        assert upgrade is not None
        task_id = str(upgrade.id)

        deadline = time.monotonic() + 300
        while not any(
            (job.get("status") or {}).get("active")
            for job in await asyncio.to_thread(_action_jobs, kubeconfig, namespace)
        ):
            assert time.monotonic() < deadline, "The migration Job did not start"
            await asyncio.sleep(1)

        await asyncio.to_thread(
            kubectl,
            kubeconfig,
            *("delete", "pod", "-n", STYRMIN_NAMESPACE, "-l", SERVER_SELECTOR),
            *("--grace-period=0", "--force"),
        )

        # The database shows the outcome also while the server does not answer.
        deadline = time.monotonic() + TASK_TIMEOUT_SECONDS
        while True:
            status = await asyncio.to_thread(_task_status, kubeconfig, task_id)
            if status in ("SUCCESS", "FAILED"):
                break
            assert time.monotonic() < deadline, f"The task is still {status}"
            await asyncio.sleep(2)
        assert status == "SUCCESS"

        (workflow,) = await asyncio.to_thread(
            workflow_runs,
            kubeconfig,
            f"task = 'apply_state' AND inputs->>'task_id' = '{task_id}'",
        )
        assert int(workflow["attempt"]) >= 2, "The new server did not execute it again"
        (operation,) = await asyncio.to_thread(
            agent_operations, kubeconfig, "task_id", task_id
        )
        assert (operation["state"], operation["attempt"]) == ("succeeded", "1")
        jobs = await asyncio.to_thread(_action_jobs, kubeconfig, namespace)
        assert len(jobs) == 1, "The migration ran more than once"
    finally:
        deleted = await client.deployments.delete(deployment_id)
        await client.deployments.wait_for_task(deleted.id, max_wait=300)
        # Deleting the environment's last application also removes its ingress
        # controller; wait for that, so the next test can deploy.
        await wait_for_ingress_teardown(client, scenario_environment_id)
