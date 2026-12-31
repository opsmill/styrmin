"""E2E: back up, upgrade and restore one deployment without changing another.

specs/agent-without-prefect, user story 2 (T074). The backup and the restore
run as ``velero_backup`` and ``velero_restore`` agent operations. The test:

1. deploys a second simple-app deployment next to ``deployed_simple_app`` in
   the session's environment and writes known data to the first one at 0.1.0;
2. backs up the first deployment, upgrades it to 0.2.0 and restores the backup;
3. checks that the data reads back, that the version is 0.1.0 again and that
   the active instance is the instance the backup was taken of;
4. checks that the second deployment's Deployments and StatefulSets kept their
   resource versions and that its active instance did not change.

It reuses the session's ``deployed_simple_app`` as the first deployment
(``dev/guides/e2e-deployment-sharing.md``) and leaves it at 0.1.0, as the
fixture deployed it.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from uuid import uuid4

import httpx
import pytest
from styrmin_sdk import StyrminClient
from styrmin_sdk.exceptions import ResourceNotFoundError

from tests.e2e.drivers import ScenarioDriver
from tests.e2e.test_backup_restore import (
    COMPLETED_RESTORE_STEPS,
    DEPLOYMENT_RUNNING_TIMEOUT_SECONDS,
    FANOUT_RECONCILE_TIMEOUT_SECONDS,
    SIMPLE_APP_UPGRADED_VERSION,
    SIMPLE_APP_VERSION,
    portforward_simple_app,
    served_simple_app_version,
    wait_for_pods_ready,
)


async def workload_resource_versions(
    kubeconfig_path: str, namespace: str
) -> dict[str, str]:
    """``kind/name`` to ``metadata.resourceVersion`` of every Deployment and StatefulSet."""
    from kubernetes_asyncio import client as kubeclient
    from kubernetes_asyncio import config as k8s_config

    await k8s_config.load_config(config_file=kubeconfig_path)
    api_client = kubeclient.ApiClient()
    try:
        apps_api = kubeclient.AppsV1Api(api_client)
        deployments = await apps_api.list_namespaced_deployment(namespace=namespace)
        stateful_sets = await apps_api.list_namespaced_stateful_set(namespace=namespace)
        versions = {
            f"Deployment/{item.metadata.name}": item.metadata.resource_version
            for item in deployments.items
        }
        versions.update(
            {
                f"StatefulSet/{item.metadata.name}": item.metadata.resource_version
                for item in stateful_sets.items
            }
        )
        return versions
    finally:
        await api_client.close()


async def read_counter(kubeconfig_path: str, namespace: str, increments: int) -> int:
    """Increase the simple app's counter ``increments`` times, then return it."""
    async with portforward_simple_app(kubeconfig_path, namespace) as port:
        async with httpx.AsyncClient() as http_client:
            for _ in range(increments):
                await http_client.get(f"http://localhost:{port}/count", timeout=10)
            response = await http_client.get(
                f"http://localhost:{port}/count", timeout=10
            )
            return response.json()["counter"]


async def wait_for_deployment_gone(
    client: StyrminClient, deployment_id: str, timeout: float = 300.0
) -> None:
    """Poll until the API no longer lists the deployment."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        try:
            await client.deployments.get(deployment_id)
        except ResourceNotFoundError:
            return
        await asyncio.sleep(3)
    raise AssertionError(f"Deployment {deployment_id} still exists after {timeout}s")


@pytest.mark.ci
@pytest.mark.shard_backup
@pytest.mark.api_only(
    reason="Checks that a backup, an upgrade and a restore of one deployment "
    "leave another deployment unchanged, which the API and the cluster show. "
    "test_backup_and_restore_lifecycle[ui-chromium] drives the same backup, "
    "upgrade and restore from the page."
)
async def test_backup_upgrade_restore_leaves_another_deployment_unchanged(
    scenario_driver: ScenarioDriver,
    scenario_environment_id: str,
    styrmin_resources: dict,
    deployed_simple_app: dict,
    simple_app_image_v2: str,  # noqa: ARG001 — ensures the 0.2.0 image is built
    velero_ready: None,  # noqa: ARG001 — ensures Velero is up before backup/restore
    vcluster: dict,
) -> None:
    client: StyrminClient = styrmin_resources["client"]
    kubeconfig_path = vcluster["kubeconfig_path"]
    deployment_id = deployed_simple_app["deployment_id"]
    namespace = deployed_simple_app["namespace"]

    # The shared environment needs unique service names, hence the override.
    suffix = uuid4().hex[:8]
    other = await scenario_driver.create_deployment(
        driver="simple-app",
        version=SIMPLE_APP_VERSION,
        environment_id=scenario_environment_id,
        name=f"isolation-{suffix}",
        service_name_overrides=[
            {"driverServiceName": "simple-app", "overrideName": f"iso{suffix}"}
        ],
    )
    other_id = other.id
    other_namespace = f"styrmin-{other_id}"
    backup_id: str | None = None
    upgraded = False
    try:
        other_running = await scenario_driver.wait_for_deployment_running(
            deployment_id=other_id, timeout=DEPLOYMENT_RUNNING_TIMEOUT_SECONDS
        )
        await wait_for_pods_ready(kubeconfig_path, other_namespace)
        await scenario_driver.wait_for_deployment_running(deployment_id=deployment_id)
        await wait_for_pods_ready(kubeconfig_path, namespace)

        deployment = await client.deployments.get(deployment_id)
        assert deployment.application_version == SIMPLE_APP_VERSION, deployment
        assert deployment.application_instance is not None
        backed_up_instance_id = str(deployment.application_instance.id)

        # 1. Known data in the first deployment at 0.1.0.
        pre_backup_count = await read_counter(kubeconfig_path, namespace, 5)

        # The second deployment as it stands before the backup.
        other_versions = await workload_resource_versions(
            kubeconfig_path, other_namespace
        )
        assert other_versions, f"no workloads in {other_namespace}"
        assert other_running.instance_id is not None

        # 2. Back up, upgrade to 0.2.0, restore.
        created_backup = await client.backups.create_backup(
            instance_id=backed_up_instance_id
        )
        backup_id = created_backup.id
        backup = await client.backups.wait_for_backup(backup_id, max_wait=180)
        assert backup.status == "completed", backup

        await scenario_driver.upgrade_deployment(
            deployment_id=deployment_id, version=SIMPLE_APP_UPGRADED_VERSION
        )
        upgraded = True
        await scenario_driver.wait_for_deployment_running(
            deployment_id=deployment_id, timeout=FANOUT_RECONCILE_TIMEOUT_SECONDS
        )
        await wait_for_pods_ready(kubeconfig_path, namespace)
        assert (
            await served_simple_app_version(
                kubeconfig_path, namespace, expected=SIMPLE_APP_UPGRADED_VERSION
            )
            == SIMPLE_APP_UPGRADED_VERSION
        )
        await read_counter(kubeconfig_path, namespace, 3)

        created_restore = await client.backups.create_restore(backup_id=backup_id)
        restore = await client.backups.wait_for_restore(
            created_restore.id, max_wait=300
        )
        assert restore.status == "completed", restore
        assert [(step.key, step.name, step.status.value) for step in restore.steps] == [
            (key, name, "SUCCEEDED") for key, name in COMPLETED_RESTORE_STEPS
        ], restore.steps
        upgraded = False

        # 3. The data, the version and the active instance are the backup's.
        await wait_for_pods_ready(kubeconfig_path, namespace)
        assert await read_counter(kubeconfig_path, namespace, 0) == pre_backup_count + 1
        assert (
            await served_simple_app_version(
                kubeconfig_path, namespace, expected=SIMPLE_APP_VERSION
            )
            == SIMPLE_APP_VERSION
        )
        restored = await client.deployments.get(deployment_id)
        assert restored.application_version == SIMPLE_APP_VERSION, restored
        assert restored.application_instance is not None
        assert str(restored.application_instance.id) == backed_up_instance_id, (
            "The restore should make the backup's instance the active instance"
        )

        # 4. The second deployment did not change.
        assert (
            await workload_resource_versions(kubeconfig_path, other_namespace)
            == other_versions
        ), "The second deployment's workloads changed during the first one's restore"
        other_after = await client.deployments.get(other_id)
        assert other_after.status == "running", other_after
        assert other_after.application_instance is not None
        assert str(other_after.application_instance.id) == other_running.instance_id
    finally:
        # The first deployment is session-shared: put it back at 0.1.0 when the
        # restore did not, so the sibling backup tests find it as deployed.
        if upgraded:
            with suppress(Exception):
                await scenario_driver.upgrade_deployment(
                    deployment_id=deployment_id, version=SIMPLE_APP_VERSION
                )
                await scenario_driver.wait_for_deployment_running(
                    deployment_id=deployment_id,
                    timeout=FANOUT_RECONCILE_TIMEOUT_SECONDS,
                )
        if backup_id is not None:
            with suppress(Exception):
                await client.backups.delete_backup(backup_id)
        # Wait until the second deployment is gone: an environment change by
        # the next test would otherwise give it a new instance while the
        # operator tears it down, and bring it back.
        with suppress(Exception):
            await client.deployments.delete(other_id)
            await wait_for_deployment_gone(client, other_id)
