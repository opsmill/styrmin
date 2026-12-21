"""E2E: two upgrades whose hooks start child tasks complete with one free agent slot.

specs/agent-without-prefect T096 (FR-021 to FR-024, SC-009). With
``agent.maxConcurrentOperations=1`` the test:

1. creates two simple-app deployments and backs up the first;
2. starts the upgrade of both to 0.2.0 at once. The 0.2.0 hooks stop and start
   components, which start child tasks whose agent operations do not count
   toward the limit;
3. while the first upgrade runs, asks for a restore of the first deployment's
   backup and checks that it is refused with ``DEPLOYMENT_BUSY`` naming the
   upgrade task, and that no restore was recorded;
4. checks that both upgrades succeed, that their two top-level operations
   never ran at the same time, and that each hook's child operations ran while
   the slot was taken.

The agent setting is changed on the agent Deployment and put back at the end,
which replaces the agent pod twice. The test uses deployments of its own.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from uuid import uuid4

import pytest
from styrmin_sdk import StyrminClient
from styrmin_sdk.exceptions import StyrminAPIError

from tests.e2e.conftest import wait_for_ingress_teardown
from tests.e2e.drivers.api_driver import ApiScenarioDriver
from tests.e2e.helpers.agent_pod import agent_env, psql, set_agent_env
from tests.e2e.test_backup_restore import (
    FANOUT_RECONCILE_TIMEOUT_SECONDS,
    SIMPLE_APP_UPGRADED_VERSION,
    SIMPLE_APP_VERSION,
)

pytestmark = [
    pytest.mark.ci,
    pytest.mark.shard_apply,
    pytest.mark.api_only(
        reason="Changes the agent's capacity on its Deployment and reads agent "
        "operations from the database; the upgrades and the refused restore go "
        "through the SDK. The page shows a DEPLOYMENT_BUSY refusal with the server "
        "message, which the Vitest test DeploymentBusyMessage.test.tsx covers."
    ),
]

CAPACITY_SETTING = "STYRMIN_AGENT_MAX_CONCURRENT_OPERATIONS"


async def _create(client: StyrminClient, environment_id: str, name: str) -> str:
    task = await client.deployments.create(
        driver="simple-app",
        version=SIMPLE_APP_VERSION,
        environment_id=environment_id,
        name=name,
        service_name_overrides=[
            {"driverServiceName": "simple-app", "overrideName": name.replace("-", "")}
        ],
    )
    waited = await client.deployments.wait_for_task(
        task.id, max_wait=FANOUT_RECONCILE_TIMEOUT_SECONDS
    )
    assert waited.failure_reason is None, f"create of {name} failed: {waited}"
    return str(task.deployment_id)


def _operations(kubeconfig_path: str, deployment_ids: list[str]) -> list[dict]:
    """Agent operations of the deployments: task, kind, slot use, and times in epoch seconds."""
    ids = ", ".join(f"'{deployment_id}'" for deployment_id in deployment_ids)
    rows = psql(
        kubeconfig_path,
        "SELECT task_id, kind, counts_toward_capacity, status, "
        "extract(epoch FROM claimed_at), extract(epoch FROM finished_at) "
        "FROM agentoperation "
        f"WHERE deployment_id IN ({ids}) AND task_id IS NOT NULL ORDER BY created_at",
    )
    return [
        {
            "task_id": row[0],
            "kind": row[1].upper(),
            "counts": row[2] == "t",
            "status": row[3].upper(),
            "claimed_at": float(row[4]),
            "finished_at": float(row[5]),
        }
        for row in rows
    ]


async def test_two_upgrades_at_full_capacity_and_a_refused_restore(
    styrmin_resources: dict,
    scenario_environment_id: str,
    simple_app_image: str,  # noqa: ARG001 — builds the 0.1.0 image
    simple_app_image_v2: str,  # noqa: ARG001 — builds the 0.2.0 image
    velero_ready: None,  # noqa: ARG001 — Velero runs the backup
    vcluster: dict,
) -> None:
    client: StyrminClient = styrmin_resources["client"]
    kubeconfig_path = vcluster["kubeconfig_path"]
    suffix = uuid4().hex[:6]
    previous_capacity = agent_env(kubeconfig_path).get(CAPACITY_SETTING, "8")
    await asyncio.to_thread(set_agent_env, kubeconfig_path, CAPACITY_SETTING, "1")

    deployment_ids: list[str] = []
    backup_id: str | None = None
    try:
        first = await _create(client, scenario_environment_id, f"cap-a-{suffix}")
        deployment_ids.append(first)
        second = await _create(client, scenario_environment_id, f"cap-b-{suffix}")
        deployment_ids.append(second)

        deployment = await client.deployments.get(first)
        assert deployment.application_instance is not None
        backup = await client.backups.create_backup(
            instance_id=str(deployment.application_instance.id)
        )
        backup_id = str(backup.id)
        backup = await client.backups.wait_for_backup(backup_id, max_wait=300)
        assert backup.status == "completed", backup

        # 2. Both upgrades at once.
        first_upgrade = await client.deployments.update_version(
            first, SIMPLE_APP_UPGRADED_VERSION
        )
        second_upgrade = await client.deployments.update_version(
            second, SIMPLE_APP_UPGRADED_VERSION
        )
        assert first_upgrade is not None and second_upgrade is not None
        first_upgrade_id = str(first_upgrade.id)

        # 3. A restore of the first deployment while its upgrade runs.
        with pytest.raises(StyrminAPIError) as refused:
            await client.backups.create_restore(backup_id=backup_id)
        error = refused.value
        assert error.typename == "DEPLOYMENT_BUSY", error
        assert error.extensions["holder_kind"] == "task", error.extensions
        assert error.extensions["holder_id"] == first_upgrade_id, error.extensions
        assert error.extensions["work"] == "upgrade_instance", error.extensions
        assert first_upgrade_id in str(error) and "upgrade_instance" in str(error)
        assert await client.backups.list_restores(backup_id) == [], (
            "the refused restore should not be recorded"
        )

        # 4. Both upgrades complete, with their hooks' child tasks.
        for upgrade_id, deployment_id in (
            (first_upgrade_id, first),
            (str(second_upgrade.id), second),
        ):
            waited = await client.deployments.wait_for_task(
                upgrade_id, max_wait=FANOUT_RECONCILE_TIMEOUT_SECONDS
            )
            assert waited.failure_reason is None, (
                f"upgrade of {deployment_id} failed: {waited}"
            )
            upgraded = await client.deployments.get(deployment_id)
            assert upgraded.application_version == SIMPLE_APP_UPGRADED_VERSION

        driver = ApiScenarioDriver(client)
        child_task_ids: dict[str, set[str]] = {}
        for upgrade_id, deployment_id in (
            (first_upgrade_id, first),
            (str(second_upgrade.id), second),
        ):
            timeline = await driver.get_deployment_timeline(deployment_id=deployment_id)
            (upgrade_entry,) = [e for e in timeline if e.task_id == upgrade_id]
            started = {task.id for task in upgrade_entry.started_tasks}
            types = sorted(e.task_type for e in timeline if e.task_id in started)
            assert types == ["start_components", "stop_components"], timeline
            child_task_ids[upgrade_id] = started

        operations = await asyncio.to_thread(
            _operations, kubeconfig_path, deployment_ids
        )
        print("agent operations:")
        for operation in operations:
            print(operation)
        tops = {
            upgrade_id: next(
                op
                for op in operations
                if op["task_id"] == upgrade_id and op["kind"] == "UPGRADE_INSTANCE"
            )
            for upgrade_id in child_task_ids
        }
        assert all(op["counts"] and op["status"] == "SUCCEEDED" for op in tops.values())
        one, other = sorted(tops.values(), key=lambda op: op["claimed_at"])
        assert other["claimed_at"] >= one["finished_at"], (
            "with one slot, the second upgrade should start after the first ends: "
            f"{one} {other}"
        )
        for upgrade_id, children in child_task_ids.items():
            parent = tops[upgrade_id]
            child_operations = [op for op in operations if op["task_id"] in children]
            assert len(child_operations) == len(children), (children, operations)
            for child in child_operations:
                assert not child["counts"] and child["status"] == "SUCCEEDED", child
                assert parent["claimed_at"] <= child["claimed_at"], (parent, child)
                assert child["finished_at"] <= parent["finished_at"], (parent, child)
    finally:
        if backup_id is not None:
            with suppress(Exception):
                await client.backups.delete_backup(backup_id)
        delete_task_ids = []
        for deployment_id in deployment_ids:
            with suppress(Exception):
                deleted = await client.deployments.delete(deployment_id)
                delete_task_ids.append(deleted.id)
        for delete_task_id in delete_task_ids:
            with suppress(Exception):
                await client.deployments.wait_for_task(delete_task_id, max_wait=300)
        # Deleting the environment's last application also removes its ingress
        # controller; wait for that, so the next test can deploy.
        await wait_for_ingress_teardown(client, scenario_environment_id)
        await asyncio.to_thread(
            set_agent_env, kubeconfig_path, CAPACITY_SETTING, previous_capacity
        )
