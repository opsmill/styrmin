"""E2E: every kind of agent work succeeds, and the agent runs without the server's code.

The test:

1. checks that the agent's modules import neither the server's workflows nor a
   database driver in the agent image, and that the agent chart's
   NetworkPolicy is installed;
2. runs a create, an update, a backup, an upgrade whose hooks stop and start
   components, a runJob, a restore and a storage location change, and checks
   that each one succeeds;
3. checks that the agent container did not restart.

The Job of a runJob task names the cluster's runtime class and needs a Neo4j
pod on the same node (its shape is built for Infrahub). For the runJob step,
the test creates the RuntimeClass ``default`` when the cluster has none and a
stand-in pod with the Neo4j label, and removes both afterwards.

The test creates its own deployment, environment and storage location and
deletes them, so it leaves the session's shared deployment as it was.
"""

from __future__ import annotations

import json
from contextlib import suppress
from uuid import uuid4

import pytest
from styrmin_sdk import StyrminClient
from styrmin_sdk.models import EnvVarInput, UpdateDeploymentInput

from tests.e2e.conftest import wait_for_ingress_teardown
from tests.e2e.drivers.api_driver import ApiScenarioDriver
from tests.e2e.helpers.agent_pod import (
    AGENT_CONTAINER,
    STYRMIN_NAMESPACE,
    agent_exec,
    agent_pod_name,
    kubectl,
)
from tests.e2e.test_backup_restore import (
    COMPLETED_RESTORE_STEPS,
    FANOUT_RECONCILE_TIMEOUT_SECONDS,
    SIMPLE_APP_UPGRADED_VERSION,
    SIMPLE_APP_VERSION,
    wait_for_bsl_cluster_objects,
    wait_for_pods_ready,
)

pytestmark = [
    pytest.mark.ci,
    pytest.mark.shard_general,
    pytest.mark.api_only(
        reason="The test covers what the agent does for each kind of work, which "
        "does not depend on how a request reaches the server. The UI flows of "
        "create, upgrade, backup and restore are covered by test_deploy_app.py "
        "and test_backup_restore.py under ui-chromium."
    ),
]

#: Each wait on one piece of agent work.
TASK_TIMEOUT_SECONDS = FANOUT_RECONCILE_TIMEOUT_SECONDS
#: What ``styrmin agent start`` imports.
AGENT_MODULES = (
    "styrmin_backend.cli.agent",
    "styrmin_backend.entrypoint.combined",
    "styrmin_backend.agent.handlers",
    "styrmin_backend.agent.actions.monty_host",
)
#: Probe run in the agent container: the modules of the server that the agent loads.
_AGENT_PROBE = """
import importlib, json, sys
SERVER_ONLY = ("styrmin_backend.workflows", "asyncpg", "aiosqlite", "prefect")
for name in sys.argv[1:]:
    importlib.import_module(name)
print(json.dumps(sorted(
    m for m in sys.modules if m in SERVER_ONLY or m.startswith(tuple(f"{s}." for s in SERVER_ONLY))
)))
"""


#: The Job of a runJob task names the cluster's runtime class ("default" unless the
#: cluster sets another) and requires a pod with this label on the same node: the
#: Job's shape is built for Infrahub, whose Neo4j pod carries it. The simple-app
#: deployment has neither, so the test provides both for the runJob step.
NEO4J_POD_LABEL = {"helm.neo4j.com/pod_category": "neo4j-instance"}
NEO4J_STAND_IN = "e2e-neo4j-stand-in"


def _runtime_class_manifest() -> dict:
    return {
        "apiVersion": "node.k8s.io/v1",
        "kind": "RuntimeClass",
        "metadata": {"name": "default"},
        "handler": "runc",
    }


def _neo4j_stand_in_manifest(namespace: str, image: str) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": NEO4J_STAND_IN,
            "namespace": namespace,
            "labels": NEO4J_POD_LABEL,
        },
        "spec": {
            "containers": [
                {
                    "name": "sleep",
                    "image": image,
                    "imagePullPolicy": "IfNotPresent",
                    "command": ["sleep", "3600"],
                }
            ]
        },
    }


async def _succeeded(client: StyrminClient, task_id: str, what: str) -> None:
    waited = await client.deployments.wait_for_task(
        task_id, max_wait=TASK_TIMEOUT_SECONDS
    )
    assert waited.failure_reason is None, f"{what} failed: {waited}"
    assert waited.task_result.value == "SUCCEEDED", f"{what}: {waited}"


async def test_every_kind_of_agent_work_succeeds(
    styrmin_resources: dict,
    scenario_environment_id: str,
    simple_app_image: str,  # noqa: ARG001 — builds the 0.1.0 image
    simple_app_image_v2: str,  # noqa: ARG001 — builds the 0.2.0 image
    velero_ready: None,  # noqa: ARG001 — Velero runs the backup and restore
    vcluster: dict,
) -> None:
    client: StyrminClient = styrmin_resources["client"]
    kubeconfig_path = vcluster["kubeconfig_path"]
    suffix = uuid4().hex[:8]

    # 1. The agent's modules and its NetworkPolicy.
    pod = agent_pod_name(kubeconfig_path)
    pod_spec = json.loads(
        kubectl(
            kubeconfig_path, "get", "pod", "-n", STYRMIN_NAMESPACE, pod, "-o", "json"
        )
    )
    agent_image = next(
        c["image"]
        for c in pod_spec["spec"]["containers"]
        if c["name"] == AGENT_CONTAINER
    )
    chart_policies = json.loads(
        kubectl(
            kubeconfig_path,
            "get",
            "networkpolicy",
            "-n",
            STYRMIN_NAMESPACE,
            "-l",
            "app.kubernetes.io/component=agent",
            "-o",
            "json",
        )
    )["items"]
    assert len(chart_policies) == 1, "the agent chart's NetworkPolicy is missing"
    loaded = json.loads(
        agent_exec(kubeconfig_path, pod, "python", "-c", _AGENT_PROBE, *AGENT_MODULES)
    )
    assert loaded == [], f"the agent loads code of the server: {loaded}"

    restarts_before = pod_spec["status"]["containerStatuses"][0]["restartCount"]
    deployment_id: str | None = None
    backup_id: str | None = None
    environment_id: str | None = None
    bsl_id: str | None = None
    created_runtime_class = False
    try:
        # 2a. Create.
        created = await client.deployments.create(
            driver="simple-app",
            version=SIMPLE_APP_VERSION,
            environment_id=scenario_environment_id,
            name=f"agent-work-{suffix}",
            service_name_overrides=[
                {"driverServiceName": "simple-app", "overrideName": f"aw{suffix}"}
            ],
        )
        deployment_id = str(created.deployment_id)
        namespace = f"styrmin-{deployment_id}"
        await _succeeded(client, str(created.id), "create")
        await wait_for_pods_ready(kubeconfig_path, namespace)

        # 2b. Update.
        updated = await client.deployments.update(
            deployment_id,
            input=UpdateDeploymentInput(
                envVars=[EnvVarInput(name="E2E_AGENT_WORK", value=suffix)]
            ),
        )
        assert updated is not None, "the update changed nothing"
        await _succeeded(client, str(updated.id), "update")

        # 2c. Backup of the 0.1.0 instance, before the upgrade.
        deployment = await client.deployments.get(deployment_id)
        assert deployment.application_instance is not None
        backup = await client.backups.create_backup(
            instance_id=str(deployment.application_instance.id)
        )
        backup_id = str(backup.id)
        backup = await client.backups.wait_for_backup(backup_id, max_wait=300)
        assert backup.status == "completed", backup

        # 2d. Upgrade: the 0.2.0 hooks stop and start components.
        upgrade = await client.deployments.update_version(
            deployment_id, SIMPLE_APP_UPGRADED_VERSION
        )
        assert upgrade is not None, "the upgrade changed nothing"
        await _succeeded(client, str(upgrade.id), "upgrade")
        timeline = await ApiScenarioDriver(client).get_deployment_timeline(
            deployment_id=deployment_id
        )
        child_types = {
            entry.task_type
            for entry in timeline
            if entry.task_type in ("stop_components", "start_components")
        }
        assert child_types == {"stop_components", "start_components"}, timeline

        # 2e. runJob, with the runtime class and the Neo4j stand-in its Job needs.
        if not kubectl(
            kubeconfig_path, "get", "runtimeclass", "default", "--ignore-not-found"
        ).strip():
            kubectl(
                kubeconfig_path,
                "apply",
                "-f",
                "-",
                stdin=json.dumps(_runtime_class_manifest()),
            )
            created_runtime_class = True
        kubectl(
            kubeconfig_path,
            "apply",
            "-f",
            "-",
            stdin=json.dumps(_neo4j_stand_in_manifest(namespace, agent_image)),
        )
        job = await client.deployments.run_job(
            deployment_id,
            image=agent_image,
            commands=["sh", "-c", "echo e2e-agent-work"],
            env=[],
        )
        await _succeeded(client, str(job.id), "runJob")
        kubectl(
            kubeconfig_path,
            "delete",
            "pod",
            "-n",
            namespace,
            NEO4J_STAND_IN,
            "--wait=false",
        )

        # 2f. Restore of the 0.1.0 backup.
        restore = await client.backups.create_restore(backup_id=backup_id)
        restore = await client.backups.wait_for_restore(str(restore.id), max_wait=300)
        assert restore.status == "completed", restore
        assert [(s.key, s.status.value) for s in restore.steps] == [
            (key, "SUCCEEDED") for key, _name in COMPLETED_RESTORE_STEPS
        ], restore.steps

        # 2g. Storage location change: assign, change the keys, unassign.
        environment = await client.environments.create(
            name=f"agent-work-bsl-{suffix}",
            cluster_id=styrmin_resources["cluster_id"],
            config={},
        )
        environment_id = str(environment.id)
        bsl = await client.backup_storage_locations.create(
            name=f"agent-work-{suffix}",
            endpoint="http://garage.styrmin.svc:3900",
            bucket=f"velero-agent-work-{suffix}",
            region="garage",
            access_key_id="GKagentworkbeforechange",
            secret_access_key="agent-work-before",
        )
        bsl_id = str(bsl.id)
        await client.backup_storage_locations.assign(
            environment_id=environment_id, bsl_id=bsl_id
        )
        await wait_for_bsl_cluster_objects(
            kubeconfig_path,
            bsl_id,
            lambda bsls, secrets: (
                bool(bsls)
                and any("GKagentworkbeforechange" in c for c in secrets.values())
            ),
            "Assigning the location should create its cluster objects",
        )
        await client.backup_storage_locations.update(
            bsl_id,
            access_key_id="GKagentworkafterchange",
            secret_access_key="agent-work-after",
        )
        await wait_for_bsl_cluster_objects(
            kubeconfig_path,
            bsl_id,
            lambda _bsls, secrets: (
                bool(secrets)
                and all("GKagentworkafterchange" in c for c in secrets.values())
            ),
            "Changing the keys should reach the location's Secret",
        )
        await client.backup_storage_locations.unassign(environment_id=environment_id)
        await wait_for_bsl_cluster_objects(
            kubeconfig_path,
            bsl_id,
            lambda bsls, secrets: not bsls and not secrets,
            "Unassigning the location should remove its cluster objects",
        )
    finally:
        if backup_id is not None:
            with suppress(Exception):
                await client.backups.delete_backup(backup_id)
        if created_runtime_class:
            with suppress(Exception):
                kubectl(kubeconfig_path, "delete", "runtimeclass", "default")
        if environment_id is not None:
            with suppress(Exception):
                await client.backup_storage_locations.unassign(
                    environment_id=environment_id
                )
            with suppress(Exception):
                await client.environments.delete(environment_id=environment_id)
        if bsl_id is not None:
            with suppress(Exception):
                await client.backup_storage_locations.delete(bsl_id)
        if deployment_id is not None:
            with suppress(Exception):
                deleted = await client.deployments.delete(deployment_id)
                await client.deployments.wait_for_task(deleted.id, max_wait=300)
            # Deleting the environment's last application also removes its
            # ingress controller; wait for that, so the next test can deploy.
            await wait_for_ingress_teardown(client, scenario_environment_id)

    after = json.loads(
        kubectl(
            kubeconfig_path, "get", "pod", "-n", STYRMIN_NAMESPACE, pod, "-o", "json"
        )
    )
    assert after["status"]["containerStatuses"][0]["restartCount"] == restarts_before, (
        "the agent container restarted during the test"
    )
