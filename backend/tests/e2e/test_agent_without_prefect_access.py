"""E2E: every kind of agent work succeeds while the agent cannot reach Prefect.

specs/agent-without-prefect T094 (FR-001, FR-002, SC-001). The test:

1. installs a NetworkPolicy that lets the agent pod open connections to any
   address except the Prefect server. The agent chart's own NetworkPolicy has
   no rule for Prefect either, so on a cluster that enforces NetworkPolicies
   the agent cannot reach Prefect at all;
2. checks that the agent container has no Prefect setting and that the agent's
   modules import no Prefect code in the agent image;
3. reads the agent pod's TCP sockets every second while it runs a create, an
   update, an upgrade whose hooks stop and start components, a runJob, a
   backup, a restore and a storage location change, and checks that each one
   succeeds;
4. checks that no socket of the agent pod ever had the Prefect server, or port
   4200, as its remote end.

The network plugin of the E2E vCluster does not enforce NetworkPolicies, so
step 1 alone does not prove anything there: steps 2 and 4 are the proof. At
the end the test opens one connection from the agent pod to Prefect and prints
whether the NetworkPolicy blocked it, for the evidence.

The Job of a runJob task names the cluster's runtime class and needs a Neo4j
pod on the same node (its shape is built for Infrahub). For the runJob step,
the test creates the RuntimeClass ``default`` when the cluster has none and a
stand-in pod with the Neo4j label, and removes both afterwards.

The test creates its own deployment, environment and storage location and
deletes them, so it leaves the session's shared deployment as it was.
"""

from __future__ import annotations

import asyncio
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
    PREFECT_PORT,
    PREFECT_SERVICE,
    STYRMIN_NAMESPACE,
    SocketWatch,
    agent_exec,
    agent_pod_name,
    kubectl,
    prefect_server_addresses,
    watch_agent_sockets,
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
        reason="The property under test is where the agent pod connects, which "
        "does not depend on how a request reaches the server. Every request goes "
        "through the SDK, so the ui-chromium variant would repeat the same agent "
        "work; the UI flows of create, upgrade, backup and restore are covered by "
        "test_deploy_app.py and test_backup_restore.py under ui-chromium."
    ),
]

#: Each wait on one piece of agent work.
TASK_TIMEOUT_SECONDS = FANOUT_RECONCILE_TIMEOUT_SECONDS
DENY_PREFECT_POLICY = "e2e-agent-deny-prefect"
#: What ``styrmin agent start`` imports, as in backend/tests/unit/agent/test_no_prefect_import.py.
AGENT_MODULES = (
    "styrmin_backend.cli.agent",
    "styrmin_backend.entrypoint.combined",
    "styrmin_backend.agent.handlers",
    "styrmin_backend.agent.actions.monty_host",
)
#: Probe run in the agent container: Prefect settings in the environment, and the
#: Prefect modules loaded after importing the agent's modules.
_AGENT_PROBE = """
import importlib, json, os, sys
# Kubernetes adds these for the prefect-server Service to every pod of the
# namespace (enableServiceLinks); they are addresses, not Prefect settings.
SERVICE_LINKS = ("PREFECT_SERVER_SERVICE_", "PREFECT_SERVER_PORT")
for name in sys.argv[1:]:
    importlib.import_module(name)
print(json.dumps({
    "prefect_env": sorted(
        k for k in os.environ
        if k.startswith("PREFECT_") and not k.startswith(SERVICE_LINKS)
    ),
    "prefect_modules": sorted(
        m for m in sys.modules if m == "prefect" or m.startswith(("prefect.", "prefect_"))
    ),
}))
"""
#: Probe run after the work: can the agent pod open a connection to Prefect?
_CONNECT_PROBE = """
import socket, sys
try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=5).close()
    print("connected")
except OSError as error:
    print(f"refused: {error}")
"""


def _deny_prefect_policy(prefect_addresses: set[str], agent_labels: dict) -> dict:
    """Egress of the agent pod to anywhere but the Prefect server's addresses."""
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": DENY_PREFECT_POLICY, "namespace": STYRMIN_NAMESPACE},
        "spec": {
            "podSelector": {"matchLabels": agent_labels},
            "policyTypes": ["Egress"],
            "egress": [
                {
                    "to": [
                        {
                            "ipBlock": {
                                "cidr": "0.0.0.0/0",
                                "except": sorted(
                                    f"{ip}/32" for ip in prefect_addresses if "." in ip
                                ),
                            }
                        }
                    ]
                }
            ],
        },
    }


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


async def test_agent_work_succeeds_without_prefect_access(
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

    # 1. The NetworkPolicy that denies the agent pod egress to Prefect.
    pod = agent_pod_name(kubeconfig_path)
    pod_spec = json.loads(
        kubectl(
            kubeconfig_path, "get", "pod", "-n", STYRMIN_NAMESPACE, pod, "-o", "json"
        )
    )
    agent_labels = {
        key: value
        for key, value in pod_spec["metadata"]["labels"].items()
        if key.startswith("app.kubernetes.io/")
        and key not in ("app.kubernetes.io/version", "app.kubernetes.io/managed-by")
    }
    agent_image = next(
        c["image"]
        for c in pod_spec["spec"]["containers"]
        if c["name"] == AGENT_CONTAINER
    )
    prefect_addresses = await prefect_server_addresses(kubeconfig_path)
    assert prefect_addresses, "the Prefect server has no address"
    kubectl(
        kubeconfig_path,
        "apply",
        "-f",
        "-",
        stdin=json.dumps(_deny_prefect_policy(prefect_addresses, agent_labels)),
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
    chart_rules = json.dumps(chart_policies[0]["spec"]["egress"])
    assert "prefect" not in chart_rules.lower(), chart_rules
    assert str(PREFECT_PORT) not in chart_rules, chart_rules

    # 2. No Prefect setting in the agent container and no Prefect import.
    probe = json.loads(
        agent_exec(kubeconfig_path, pod, "python", "-c", _AGENT_PROBE, *AGENT_MODULES)
    )
    assert probe == {"prefect_env": [], "prefect_modules": []}, probe

    restarts_before = pod_spec["status"]["containerStatuses"][0]["restartCount"]
    watch = SocketWatch()
    watcher = asyncio.create_task(watch_agent_sockets(kubeconfig_path, pod, watch))

    deployment_id: str | None = None
    backup_id: str | None = None
    environment_id: str | None = None
    bsl_id: str | None = None
    created_runtime_class = False
    try:
        # 3a. Create.
        created = await client.deployments.create(
            driver="simple-app",
            version=SIMPLE_APP_VERSION,
            environment_id=scenario_environment_id,
            name=f"no-prefect-{suffix}",
            service_name_overrides=[
                {"driverServiceName": "simple-app", "overrideName": f"np{suffix}"}
            ],
        )
        deployment_id = str(created.deployment_id)
        namespace = f"styrmin-{deployment_id}"
        await _succeeded(client, str(created.id), "create")
        await wait_for_pods_ready(kubeconfig_path, namespace)

        # 3b. Update.
        updated = await client.deployments.update(
            deployment_id,
            input=UpdateDeploymentInput(
                envVars=[EnvVarInput(name="E2E_NO_PREFECT", value=suffix)]
            ),
        )
        assert updated is not None, "the update changed nothing"
        await _succeeded(client, str(updated.id), "update")

        # 3c. Backup of the 0.1.0 instance, before the upgrade.
        deployment = await client.deployments.get(deployment_id)
        assert deployment.application_instance is not None
        backup = await client.backups.create_backup(
            instance_id=str(deployment.application_instance.id)
        )
        backup_id = str(backup.id)
        backup = await client.backups.wait_for_backup(backup_id, max_wait=300)
        assert backup.status == "completed", backup

        # 3d. Upgrade: the 0.2.0 hooks stop and start components.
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

        # 3e. runJob, with the runtime class and the Neo4j stand-in its Job needs.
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
            commands=["sh", "-c", "echo e2e-no-prefect"],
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

        # 3f. Restore of the 0.1.0 backup.
        restore = await client.backups.create_restore(backup_id=backup_id)
        restore = await client.backups.wait_for_restore(str(restore.id), max_wait=300)
        assert restore.status == "completed", restore
        assert [(s.key, s.status.value) for s in restore.steps] == [
            (key, "SUCCEEDED") for key, _name in COMPLETED_RESTORE_STEPS
        ], restore.steps

        # 3g. Storage location change: assign, change the keys, unassign.
        environment = await client.environments.create(
            name=f"no-prefect-bsl-{suffix}",
            cluster_id=styrmin_resources["cluster_id"],
            config={},
        )
        environment_id = str(environment.id)
        bsl = await client.backup_storage_locations.create(
            name=f"no-prefect-{suffix}",
            endpoint="http://garage.styrmin.svc:3900",
            bucket=f"velero-no-prefect-{suffix}",
            region="garage",
            access_key_id="GKnoprefectbeforechange",
            secret_access_key="no-prefect-before",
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
                and any("GKnoprefectbeforechange" in c for c in secrets.values())
            ),
            "Assigning the location should create its cluster objects",
        )
        await client.backup_storage_locations.update(
            bsl_id,
            access_key_id="GKnoprefectafterchange",
            secret_access_key="no-prefect-after",
        )
        await wait_for_bsl_cluster_objects(
            kubeconfig_path,
            bsl_id,
            lambda _bsls, secrets: (
                bool(secrets)
                and all("GKnoprefectafterchange" in c for c in secrets.values())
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
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher
        with suppress(Exception):
            kubectl(
                kubeconfig_path,
                "delete",
                "networkpolicy",
                "-n",
                STYRMIN_NAMESPACE,
                DENY_PREFECT_POLICY,
                "--ignore-not-found",
            )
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

    # 4. The agent pod never had a socket to Prefect.
    seen_prefect = watch.matching(prefect_addresses, PREFECT_PORT)
    print(
        f"agent socket watch: {watch.samples} samples, {watch.failed_samples} failed, "
        f"remote endpoints seen: {sorted(watch.seen)}; Prefect addresses: "
        f"{sorted(prefect_addresses)}"
    )
    assert watch.samples >= 60, f"too few socket samples: {watch.samples}"
    assert any(port == 8000 for _ip, port in watch.seen), (
        "the watch never saw the agent's connection to the Styrmin API, so it "
        f"cannot show the absence of others: {sorted(watch.seen)}"
    )
    assert not seen_prefect, f"the agent pod connected to Prefect: {seen_prefect}"
    after = json.loads(
        kubectl(
            kubeconfig_path, "get", "pod", "-n", STYRMIN_NAMESPACE, pod, "-o", "json"
        )
    )
    assert after["status"]["containerStatuses"][0]["restartCount"] == restarts_before, (
        "the agent container restarted during the test, so the watch may have missed sockets"
    )

    # For the evidence only: does this cluster enforce the NetworkPolicy?
    # Run after the watch, since the probe itself opens a connection to Prefect.
    reach = agent_exec(
        kubeconfig_path,
        pod,
        "python",
        "-c",
        _CONNECT_PROBE,
        f"{PREFECT_SERVICE}.{STYRMIN_NAMESPACE}.svc",
        str(PREFECT_PORT),
    ).strip()
    print(f"agent pod to Prefect with the chart NetworkPolicy in place: {reach}")
