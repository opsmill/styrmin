"""A partially failed restore preserves namespace labels without marking the deployment ready."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import kr8s.asyncio
import pytest
from kr8s.asyncio.objects import Namespace as AsyncNamespace
from styrmin_sdk import StyrminClient

from tests.e2e.drivers import ScenarioDriver
from tests.e2e.test_backup_restore import (
    DEPLOYMENT_RUNNING_TIMEOUT_SECONDS,
    _wait_for_sdk_deployment_running,
)

pytestmark = [
    pytest.mark.shard_backup,
]


@pytest.fixture
async def blocker_deployment(
    session_scenario_driver: tuple[ScenarioDriver, StyrminClient],
    git_server: dict[str, str],
    styrmin_resources: dict,
) -> AsyncIterator[tuple[str, str, str]]:
    """Deploy in a separate environment because the restore deletes the namespace."""
    client: StyrminClient = styrmin_resources["client"]
    driver_name = "postgres-blocker"
    driver, _ = session_scenario_driver
    await driver.load_driver_version(git_url=git_server[driver_name], ref="master")
    suffix = uuid4().hex[:8]
    environment = await client.environments.create(
        name=f"{driver_name}-{suffix}",
        cluster_id=styrmin_resources["cluster_id"],
        config={},
    )
    try:
        await client.backup_storage_locations.assign(
            environment_id=environment.id, bsl_id=styrmin_resources["bsl_id"]
        )
        task = await client.deployments.create(
            driver=driver_name,
            version="0.1.0",
            environment_id=environment.id,
            name=f"{driver_name}-{suffix}",
        )
        assert task.deployment_id is not None, task
        deployment_id = str(task.deployment_id)
        instance_id = await _wait_for_sdk_deployment_running(
            client, deployment_id, timeout=DEPLOYMENT_RUNNING_TIMEOUT_SECONDS
        )
        yield str(environment.id), deployment_id, instance_id
    finally:
        await client.environments.delete(environment_id=environment.id)


@pytest.mark.ci
@pytest.mark.usefixtures("simple_app_image", "velero_ready")
@pytest.mark.api_only(
    reason="Namespace labels are visible only through the Kubernetes API."
)
async def test_partially_failed_restore_labels_namespace(
    styrmin_resources: dict,
    blocker_deployment: tuple[str, str, str],
    vcluster: dict,
) -> None:
    client: StyrminClient = styrmin_resources["client"]
    environment_id, deployment_id, instance_id = blocker_deployment
    created_backup = await client.backups.create_backup(instance_id=instance_id)
    backup = await client.backups.wait_for_backup(created_backup.id, max_wait=300)
    assert backup.status == "completed", backup

    created_restore = await client.backups.create_restore(backup_id=backup.id)
    restore = await client.backups.wait_for_restore(created_restore.id, max_wait=600)
    assert restore.status == "failed", restore
    assert restore.error_message is not None
    assert "PartiallyFailed" in restore.error_message, restore.error_message
    assert [(step.key, step.status.value) for step in restore.steps] == [
        ("restore:namespace", "SUCCEEDED"),
        ("restore:velero", "FAILED"),
    ], restore.steps

    api = await kr8s.asyncio.api(kubeconfig=vcluster["kubeconfig_path"])
    namespace = await AsyncNamespace.get(f"styrmin-{deployment_id}", api=api)
    assert namespace.labels["styrmin/environment_id"] == environment_id
    assert namespace.labels["styrmin/deployment_id"] == deployment_id

    failed = await client.deployments.get(deployment_id)
    assert failed.status == "failed", failed.status
