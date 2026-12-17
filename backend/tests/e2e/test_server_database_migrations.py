"""E2E coverage for the database migration at server start (spec 034, issue #641).

- ``test_server_records_the_latest_revision`` runs in CI. Every E2E session installs the chart
  on an empty database, so the server of the session stack built the schema from the revisions
  when it started. The test reads that stack and changes nothing: ``styrmin db status`` in the
  server pod, the server log, and the startup probe of the server Deployment, which gives a
  long migration time to finish (FR-006).
- ``test_helm_upgrade_from_v0_2_6_applies_the_revisions`` runs only locally, in a vCluster of
  its own. It installs the released chart and image 0.2.6, whose server builds the schema with
  ``create_all`` and records no revision, then upgrades the release to the chart and image of
  the working tree, with a server start delayed by 3 minutes.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import kr8s.asyncio
import pytest
from alembic.script import ScriptDirectory
from kr8s.asyncio.objects import Service as AsyncService
from styrmin_backend.db.migrate import MIGRATIONS_DIR, V0_2_6_REVISION
from styrmin_sdk import StyrminClient

from tests.e2e.conftest import FIXTURES_DIR, _portforward, _wait_for_http
from tests.e2e.helpers.local_styrmin import (
    STYRMIN_CHART,
    build_local_styrmin,
    local_image_tag_args,
)

pytestmark = [pytest.mark.shard_general]

_SERVER_SELECTOR = "app.kubernetes.io/component=server,app.kubernetes.io/name=styrmin"
_SERVER_CONTAINER = "styrmin-server"
# FR-006: the time Kubernetes gives the server start before it restarts the container.
_STARTUP_BUDGET_SECONDS = 600

_RELEASED_CHART = "oci://registry.opsmill.io/opsmill/chart/styrmin"
_RELEASED_VERSION = "0.2.6"
# The liveness probe of the E2E values restarts a container that does not answer /health within
# about 60 seconds. Only the startup probe keeps a start delayed by 180 seconds alive (FR-006).
_SLOW_START_COMMAND = ["sh", "-c", "sleep 180 && exec styrmin server start"]


async def _kubectl(kubeconfig_path: str, *args: str) -> str:
    """Run kubectl in the ``styrmin`` namespace without blocking the event loop; return stdout."""
    proc = await asyncio.create_subprocess_exec(
        "kubectl",
        "--kubeconfig",
        kubeconfig_path,
        "-n",
        "styrmin",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    assert proc.returncode == 0, (
        f"kubectl {' '.join(args)} exited {proc.returncode}: "
        f"{stderr.decode(errors='replace')}"
    )
    return stdout.decode()


async def _server_object(kubeconfig_path: str, kind: str) -> dict[str, Any]:
    """Return the one object of ``kind`` (``pods``, ``deployments``) of the Styrmin server."""
    output = await _kubectl(
        kubeconfig_path, "get", kind, "-l", _SERVER_SELECTOR, "-o", "json"
    )
    items = json.loads(output)["items"]
    names = [item["metadata"]["name"] for item in items]
    assert len(items) == 1, f"Expected one styrmin-server object in {kind}, got {names}"
    return items[0]


def _script_heads() -> list[str]:
    """Return the head revisions of this checkout, which the image of the working tree ships."""
    return sorted(ScriptDirectory(str(MIGRATIONS_DIR)).get_heads())


async def _assert_database_at_heads(kubeconfig_path: str, pod_name: str) -> None:
    """Assert that ``styrmin db status``, run in the server pod, shows each head revision."""
    status = await _kubectl(
        kubeconfig_path,
        "exec",
        pod_name,
        "-c",
        _SERVER_CONTAINER,
        "--",
        "styrmin",
        "db",
        "status",
    )
    for head in _script_heads():
        assert f"Rev: {head} (head)" in status, status


def _styrmin_releases(kubeconfig_path: str) -> list[str]:
    """Return the deployed, failed or pending releases of the Styrmin chart, in any namespace."""
    result = subprocess.run(
        [
            "helm",
            "list",
            "--all-namespaces",
            "--deployed",
            "--failed",
            "--pending",
            "--output",
            "json",
            "--kubeconfig",
            kubeconfig_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return [
        f"{release['namespace']}/{release['name']} ({release['chart']})"
        for release in json.loads(result.stdout)
        if release["chart"].startswith("styrmin-")
    ]


def _helm_styrmin(kubeconfig_path: str, command: str, chart: str, *args: str) -> None:
    """Run ``helm install`` or ``helm upgrade`` of the ``styrmin`` release and wait for it.

    Both use the values of the session stack, so the admin of ``admin_credentials`` exists.
    """
    subprocess.run(
        [
            "helm",
            command,
            "styrmin",
            chart,
            "-n",
            "styrmin",
            "-f",
            str(FIXTURES_DIR / "styrmin-values.yaml"),
            *args,
            "--kubeconfig",
            kubeconfig_path,
            "--wait",
            "--timeout",
            "10m",
        ],
        check=True,
    )


@asynccontextmanager
async def _admin_client(
    kubeconfig_path: str, admin_credentials: tuple[str, str]
) -> AsyncIterator[StyrminClient]:
    """Yield an SDK client logged in as the admin, through a port-forward to the server."""
    kr8s_api = await kr8s.asyncio.api(kubeconfig=kubeconfig_path)
    service = await AsyncService.get(
        "styrmin-server", namespace="styrmin", api=kr8s_api
    )
    async with _portforward(service, remote_port=8000) as local_port:
        url = f"http://localhost:{local_port}"
        await _wait_for_http(f"{url}/health")
        username, password = admin_credentials
        async with StyrminClient(server_address=url) as client:
            token = (
                await client.auth.login(username=username, password=password)
            ).token
        async with StyrminClient(server_address=url, token=token) as client:
            yield client


@pytest.mark.ci
@pytest.mark.api_only(
    reason="Reads the server pod's log and Deployment and runs `styrmin db status` in "
    "the pod; Styrmin has no UI for the database revision or the probes."
)
async def test_server_records_the_latest_revision(
    vcluster: dict,
    styrmin_deployment: str,  # noqa: ARG001 — the session stack, installed on an empty database
    driver_mode: str,  # noqa: ARG001 — adds "api"/"ui" to the node ID, which the CI filter selects
    browser_name: str,  # noqa: ARG001 — adds "-chromium" to the node ID, which the CI filter selects
) -> None:
    """The database records the head revision, and the server logged it when it started.

    The server Deployment has a startup probe on ``/health`` that gives the start at least
    600 seconds before Kubernetes restarts the container (FR-006).
    """
    kubeconfig_path = vcluster["kubeconfig_path"]
    pod_name = (await _server_object(kubeconfig_path, "pods"))["metadata"]["name"]

    await _assert_database_at_heads(kubeconfig_path, pod_name)

    # The container that applied the revisions logs this line as it is. The pod can restart
    # its container while the stack starts, and a later container, which finds the database
    # at the head, adds ", the latest: nothing to apply" to it.
    recorded = f"The database is at revision {', '.join(_script_heads())}"
    log = await _kubectl(kubeconfig_path, "logs", pod_name, "-c", _SERVER_CONTAINER)
    revision_lines = [line for line in log.splitlines() if "revision" in line]
    assert any("INFO" in line and recorded in line for line in revision_lines), (
        f"No INFO line of {pod_name} says {recorded!r}. "
        f"Its lines about revisions: {revision_lines}"
    )

    deployment = await _server_object(kubeconfig_path, "deployments")
    (container,) = [
        container
        for container in deployment["spec"]["template"]["spec"]["containers"]
        if container["name"] == _SERVER_CONTAINER
    ]
    probe = container.get("startupProbe")
    assert probe is not None, "The styrmin-server container has no startupProbe"
    assert probe["httpGet"]["path"] == "/health", probe
    assert probe["httpGet"]["port"] == "http", probe
    budget = (
        probe.get("initialDelaySeconds", 0)
        + probe["periodSeconds"] * probe["failureThreshold"]
    )
    assert budget >= _STARTUP_BUDGET_SECONDS, (
        f"The startup probe gives the start {budget}s, less than "
        f"{_STARTUP_BUDGET_SECONDS}s: {probe}"
    )


async def test_helm_upgrade_from_v0_2_6_applies_the_revisions(
    vcluster: dict,
    admin_credentials: tuple[str, str],
) -> None:
    """``helm upgrade`` alone brings an install of v0.2.6 to the head revision (SC-004).

    The upgraded server records ``859c9d31dc11`` on the database that v0.2.6 built, applies the
    revisions after it, and still lists the record that v0.2.6 created. Its start is delayed
    by 3 minutes, and Kubernetes does not restart it (FR-006).
    """
    kubeconfig_path = vcluster["kubeconfig_path"]
    # A second Styrmin install in the same cluster clashes on cluster-scoped objects, such as
    # the CRDs of the agent.
    if releases := _styrmin_releases(kubeconfig_path):
        pytest.skip(
            f"The vCluster of this session already has the Styrmin release {releases}, "
            "installed by another test. This test installs v0.2.6 in a cluster without "
            "Styrmin: run it alone, in its own pytest session."
        )

    _helm_styrmin(
        kubeconfig_path,
        "install",
        _RELEASED_CHART,
        "--version",
        _RELEASED_VERSION,
        "--create-namespace",
        # The E2E values select the image of the working tree; select the released one.
        "--set",
        f"image.tag={_RELEASED_VERSION}",
        "--set",
        f"styrmin-agent.image.tag={_RELEASED_VERSION}",
    )
    async with _admin_client(kubeconfig_path, admin_credentials) as client:
        cluster = await client.clusters.create(name="created-by-v0-2-6")
    released_pod = (await _server_object(kubeconfig_path, "pods"))["metadata"]["name"]

    build_local_styrmin()
    _helm_styrmin(
        kubeconfig_path,
        "upgrade",
        str(STYRMIN_CHART),
        *local_image_tag_args(),
        "--set-json",
        f"command={json.dumps(_SLOW_START_COMMAND)}",
    )
    # The rollout keeps the v0.2.6 pod until the new pod is Ready, then deletes it.
    await _kubectl(
        kubeconfig_path, "wait", "--for=delete", f"pod/{released_pod}", "--timeout=2m"
    )

    pod = await _server_object(kubeconfig_path, "pods")
    pod_name = pod["metadata"]["name"]
    (container,) = [
        container
        for container in pod["spec"]["containers"]
        if container["name"] == _SERVER_CONTAINER
    ]
    assert container["command"] == _SLOW_START_COMMAND, container
    (container_status,) = [
        status
        for status in pod["status"]["containerStatuses"]
        if status["name"] == _SERVER_CONTAINER
    ]
    assert container_status["ready"], container_status
    assert container_status["restartCount"] == 0, (
        f"Kubernetes restarted the server container of {pod_name} during the delayed "
        f"start: {container_status}"
    )

    stamp = f"recording revision {V0_2_6_REVISION} (v0.2.6)"
    log = await _kubectl(kubeconfig_path, "logs", pod_name, "-c", _SERVER_CONTAINER)
    revision_lines = [line for line in log.splitlines() if "revision" in line]
    assert any("INFO" in line and stamp in line for line in revision_lines), (
        f"No INFO line of {pod_name} says {stamp!r}. "
        f"Its lines about revisions: {revision_lines}"
    )
    await _assert_database_at_heads(kubeconfig_path, pod_name)

    async with _admin_client(kubeconfig_path, admin_credentials) as client:
        clusters = [(item.id, item.name) for item in await client.clusters.list()]
    assert (cluster.id, cluster.name) in clusters, clusters
