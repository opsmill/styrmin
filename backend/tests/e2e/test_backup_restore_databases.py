"""E2E tests for MariaDB and MongoDB backup and restore lifecycle.

These tests deploy the ``db-test`` driver which includes a FastAPI app
with MariaDB and MongoDB counter endpoints, then exercise the full
backup → modify → restore → verify cycle for both database engines, and
a backup taken while one database component is stopped (#560).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx
import kr8s.asyncio
import pytest
from kr8s.asyncio.objects import Pod as AsyncPod, Service as AsyncService
from styrmin_sdk import StyrminClient

from tests.e2e.conftest import _portforward, _wait_for_http
from tests.e2e.drivers import ResourceNotFound, ScenarioDriver
from tests.e2e.test_backup_restore import wait_for_pods_ready

pytestmark = [
    pytest.mark.shard_backup,
]

# The pod label of db-test's ``mariadb`` component (``driver/examples/db-test``).
MARIADB_POD_LABEL = {"app.kubernetes.io/name": "mariadb"}

# The start of the error of a database component whose backup volume Velero did not copy.
NO_DUMP_ERROR = "Velero copied no data of component mariadb:"

# A stop or start of one component of db-test, and the end of its pods.
COMPONENT_TASK_TIMEOUT_SECONDS = 300.0

_LOG = logging.getLogger(__name__)


@asynccontextmanager
async def portforward_db_test(
    kubeconfig_path: str,
    namespace: str,
) -> AsyncIterator[int]:
    """Port-forward the db-test service and yield the local port."""
    kr8s_api = await kr8s.asyncio.api(kubeconfig=kubeconfig_path)
    services: list[AsyncService] = [
        svc
        async for svc in AsyncService.list(namespace=namespace, api=kr8s_api)
        if isinstance(svc, AsyncService)
    ]
    db_test_svc = next(
        (
            svc
            for svc in services
            if "db-test" in svc.name
            and "mariadb" not in svc.name
            and "mongodb" not in svc.name
        ),
        None,
    )
    assert db_test_svc, (
        f"Could not find db-test service. Available: {[s.name for s in services]}"
    )

    async with _portforward(db_test_svc, remote_port=8000) as local_port:
        await _wait_for_http(
            f"http://localhost:{local_port}/health", timeout=60.0, interval=3.0
        )
        yield local_port


async def wait_for_no_pods(
    kubeconfig_path: str, namespace: str, labels: dict[str, str], timeout: float
) -> None:
    """Wait until no pod with *labels* exists in *namespace*, terminating ones included.

    Velero copies the volumes of a pod that is still running while it terminates.
    """
    kr8s_api = await kr8s.asyncio.api(kubeconfig=kubeconfig_path)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        names = [
            pod.name
            async for pod in AsyncPod.list(
                namespace=namespace, label_selector=labels, api=kr8s_api
            )
        ]
        if not names:
            return
        if loop.time() >= deadline:
            raise TimeoutError(
                f"Pods {names} in {namespace} still exist after {timeout}s"
            )
        await asyncio.sleep(3)


@pytest.mark.ci
async def test_mariadb_mongodb_backup_and_restore_lifecycle(
    scenario_driver: ScenarioDriver,
    deployed_db_test: dict,
    velero_ready: None,  # noqa: ARG001 — ensures Velero is up
) -> None:
    """Full lifecycle: write data -> backup -> modify -> restore -> verify for MariaDB + MongoDB."""
    instance_id = deployed_db_test["instance_id"]
    assert instance_id is not None, "Deployment should have an instance_id"
    namespace = deployed_db_test["namespace"]
    kubeconfig_path = deployed_db_test["kubeconfig_path"]

    # 1. Write test data (increment counters N times in both databases)
    async with portforward_db_test(kubeconfig_path, namespace) as port:
        async with httpx.AsyncClient() as http_client:
            for _ in range(5):
                await http_client.get(
                    f"http://localhost:{port}/mariadb/count", timeout=10
                )
                await http_client.get(
                    f"http://localhost:{port}/mongodb/count", timeout=10
                )
            # Read pre-backup values
            mariadb_resp = await http_client.get(
                f"http://localhost:{port}/mariadb/count", timeout=10
            )
            pre_backup_mariadb = mariadb_resp.json()["counter"]  # 6

            mongodb_resp = await http_client.get(
                f"http://localhost:{port}/mongodb/count", timeout=10
            )
            pre_backup_mongodb = mongodb_resp.json()["counter"]  # 6

    # 2. Create backup via scenario_driver, wait for completion
    created_backup = await scenario_driver.create_backup(instance_id=instance_id)
    assert created_backup.status in {"pending", "in_progress", "completed"}
    backup = await scenario_driver.wait_for_backup(
        backup_id=created_backup.id, max_wait=300
    )
    assert backup.status == "completed"

    # 3. Write more data (counters go higher)
    async with portforward_db_test(kubeconfig_path, namespace) as port:
        async with httpx.AsyncClient() as http_client:
            for _ in range(5):
                await http_client.get(
                    f"http://localhost:{port}/mariadb/count", timeout=10
                )
                await http_client.get(
                    f"http://localhost:{port}/mongodb/count", timeout=10
                )

    # 4. Restore from backup via scenario_driver; the server restores into the
    #    backup's deployment (#532).
    created_restore = await scenario_driver.create_restore(backup_id=backup.id)
    assert created_restore.status in {"pending", "in_progress", "completed"}
    restore = await scenario_driver.wait_for_restore(
        restore_id=created_restore.id, max_wait=600
    )
    assert restore.status == "completed"

    # 5. Wait for pods to recover, verify data restored
    await wait_for_pods_ready(kubeconfig_path, namespace)
    async with portforward_db_test(kubeconfig_path, namespace) as port:
        async with httpx.AsyncClient() as http_client:
            mariadb_resp = await http_client.get(
                f"http://localhost:{port}/mariadb/count", timeout=10
            )
            # Counter should be back near pre-backup value
            assert mariadb_resp.json()["counter"] == pre_backup_mariadb + 1

            mongodb_resp = await http_client.get(
                f"http://localhost:{port}/mongodb/count", timeout=10
            )
            assert mongodb_resp.json()["counter"] == pre_backup_mongodb + 1

    # 6. Delete backup and verify
    await scenario_driver.delete_backup(backup_id=backup.id)
    with pytest.raises(ResourceNotFound):
        await scenario_driver.get_backup(backup_id=backup.id)


@pytest.mark.ci
@pytest.mark.api_only(
    reason="Every action is a raw SDK or Kubernetes call and no dual-entrypoint "
    "driver method is invoked. Component tests in BackupRestoreSteps.test.tsx "
    "cover how a failed backup step and its error appear on the Backups tab, "
    "and test_mariadb_mongodb_backup_and_restore_lifecycle[ui-chromium] drives "
    "a backup of this deployment from the page; a [ui-chromium] variant would "
    "repeat the same GraphQL calls."
)
async def test_backup_with_a_stopped_database_component_fails(
    deployed_db_test: dict,
    session_scenario_driver: tuple[ScenarioDriver, StyrminClient],
    velero_ready: None,  # noqa: ARG001 — ensures Velero is up
) -> None:
    """A backup taken while ``mariadb`` is stopped holds no dump of it, so it fails (#560).

    Without a running pod, Velero runs no dump hook and copies no backup volume
    of the component, and still ends the backup ``Completed``. The backup's
    ``mariadb`` step and the backup fail with an error that names the component,
    and ``mongodb``, which runs, is backed up. ``styrminctl backups restore
    --last`` chooses from the completed backups only, so it never chooses this one.
    """
    _, client = session_scenario_driver
    deployment_id = deployed_db_test["deployment_id"]
    namespace = deployed_db_test["namespace"]
    kubeconfig_path = deployed_db_test["kubeconfig_path"]

    backup_id: str | None = None
    passed = False
    stop_task = await client.deployments.stop_components(deployment_id, ["mariadb"])
    try:
        stopped = await client.deployments.wait_for_task(
            stop_task.id, max_wait=COMPONENT_TASK_TIMEOUT_SECONDS
        )
        assert stopped.succeeded, f"Stop did not finish: {stopped}"
        await wait_for_no_pods(
            kubeconfig_path,
            namespace,
            MARIADB_POD_LABEL,
            timeout=COMPONENT_TASK_TIMEOUT_SECONDS,
        )

        # The lifecycle test's restore can give the deployment another instance.
        instance = (await client.deployments.get(deployment_id)).application_instance
        assert instance is not None, "Deployment should have an active instance"
        created_backup = await client.backups.create_backup(instance_id=instance.id)
        backup_id = created_backup.id
        backup = await client.backups.wait_for_backup(backup_id, max_wait=300)

        assert backup.status == "failed", (
            f"A backup without a dump of mariadb must fail, got {backup.status!r} "
            f"(error {backup.error_message!r})"
        )
        assert (backup.error_message or "").startswith(NO_DUMP_ERROR), (
            backup.error_message
        )
        steps = {step.key: step for step in backup.steps}
        mariadb_step = steps["backup:component:mariadb"]
        assert (mariadb_step.status, mariadb_step.error) == (
            "FAILED",
            backup.error_message,
        )
        assert steps["backup:component:mongodb"].status == "SUCCEEDED"

        completed = await client.backups.list_backups(
            deployment_id=deployment_id, status="completed"
        )
        assert backup.id not in {b.id for b in completed}, (
            "restore --last must not be able to choose a backup without a dump"
        )
        passed = True
    finally:
        # The deployment is shared with the other tests of the shard, so mariadb
        # must run again. A cleanup error is logged, and raised only when the test
        # passed, so that it does not replace the test's own failure.
        try:
            start_task = await client.deployments.start_components(
                deployment_id, ["mariadb"]
            )
            started = await client.deployments.wait_for_task(
                start_task.id, max_wait=COMPONENT_TASK_TIMEOUT_SECONDS
            )
            assert started.succeeded, f"Start did not finish: {started}"
            await wait_for_pods_ready(kubeconfig_path, namespace)
            if backup_id is not None:
                await client.backups.delete_backup(backup_id=backup_id)
        except Exception:
            _LOG.exception("Could not start mariadb again or delete the backup")
            if passed:
                raise
