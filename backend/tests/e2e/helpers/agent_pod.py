"""Helpers that act on the agent pod of an E2E install (``helm/agent``).

Used by the agent-without-Prefect E2E tests (specs/agent-without-prefect T094
to T096): run a command in the agent container, read the agent pod's TCP
sockets, and change the agent's settings for one test.
"""

from __future__ import annotations

import asyncio
import ipaddress
import subprocess
import time
from collections.abc import Iterable
from dataclasses import dataclass, field

from kubernetes_asyncio import client as kubeclient
from kubernetes_asyncio import config as k8s_config

STYRMIN_NAMESPACE = "styrmin"
AGENT_SELECTOR = "app.kubernetes.io/component=agent"
AGENT_CONTAINER = "agent"
#: The agent Deployment that the styrmin chart installs for the release ``styrmin``.
AGENT_DEPLOYMENT = "styrmin-styrmin-agent-agent"
#: The Prefect server that the styrmin chart installs (``prefect-server`` subchart).
PREFECT_SERVICE = "prefect-server"
PREFECT_PORT = 4200


def kubectl(kubeconfig_path: str, *args: str, stdin: str | None = None) -> str:
    """Run ``kubectl`` against the E2E cluster; return stdout, raise on failure."""
    result = subprocess.run(
        ["kubectl", "--kubeconfig", kubeconfig_path, *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"kubectl {' '.join(args)} failed ({result.returncode}): {result.stderr}"
        )
    return result.stdout


def agent_pod_name(kubeconfig_path: str) -> str:
    """The name of the running agent pod (exactly one is expected)."""
    names = kubectl(
        kubeconfig_path,
        "get",
        "pods",
        "-n",
        STYRMIN_NAMESPACE,
        "-l",
        AGENT_SELECTOR,
        "--field-selector=status.phase=Running",
        "-o",
        "jsonpath={.items[*].metadata.name}",
    ).split()
    assert len(names) == 1, f"expected one running agent pod, found {names}"
    return names[0]


def agent_exec(
    kubeconfig_path: str, pod: str, *command: str, stdin: str | None = None
) -> str:
    """Run ``command`` in the agent container of ``pod``; return stdout."""
    args = ["exec", "-n", STYRMIN_NAMESPACE, "-c", AGENT_CONTAINER]
    if stdin is not None:
        args.append("-i")
    return kubectl(kubeconfig_path, *args, pod, "--", *command, stdin=stdin)


# ---------------------------------------------------------------------------
# TCP sockets of the agent pod
# ---------------------------------------------------------------------------


def _address(hex_address: str) -> tuple[str, int]:
    """Decode one ``/proc/net/tcp[6]`` address (``HEXIP:HEXPORT``)."""
    hex_ip, hex_port = hex_address.split(":")
    raw = bytes.fromhex(hex_ip)
    # The kernel prints each 32-bit word of the address in host (little-endian) order.
    words = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
    ip = ipaddress.ip_address(words)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return str(ip), int(hex_port, 16)


def remote_endpoints(proc_net_tcp: str) -> set[tuple[str, int]]:
    """The remote ``(ip, port)`` of every socket in ``/proc/net/tcp`` and ``tcp6`` output.

    Listening sockets have the remote address ``0.0.0.0:0`` and are left out.
    """
    endpoints: set[tuple[str, int]] = set()
    for line in proc_net_tcp.splitlines():
        fields = line.split()
        if len(fields) < 4 or ":" not in fields[2] or fields[0] == "sl":
            continue
        ip, port = _address(fields[2])
        if port != 0:
            endpoints.add((ip, port))
    return endpoints


@dataclass
class SocketWatch:
    """What a :func:`watch_agent_sockets` task saw."""

    samples: int = 0
    failed_samples: int = 0
    seen: set[tuple[str, int]] = field(default_factory=set)
    started: float = field(default_factory=time.monotonic)

    def matching(self, ips: Iterable[str], port: int) -> set[tuple[str, int]]:
        """Seen endpoints whose port is ``port`` or whose address is one of ``ips``."""
        addresses = set(ips)
        return {
            (ip, seen_port)
            for ip, seen_port in self.seen
            if seen_port == port or ip in addresses
        }


async def watch_agent_sockets(
    kubeconfig_path: str, pod: str, watch: SocketWatch, interval: float = 1.0
) -> None:
    """Read the agent pod's TCP sockets every ``interval`` seconds until cancelled.

    The agent container shares the pod's network namespace, so
    ``/proc/net/tcp`` and ``/proc/net/tcp6`` list every connection of every
    process in the pod: the operation loop, kopf and the status reporter.
    """
    while True:
        process = await asyncio.create_subprocess_exec(
            "kubectl",
            "--kubeconfig",
            kubeconfig_path,
            "exec",
            "-n",
            STYRMIN_NAMESPACE,
            "-c",
            AGENT_CONTAINER,
            pod,
            "--",
            "cat",
            "/proc/net/tcp",
            "/proc/net/tcp6",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await process.communicate()
        if process.returncode == 0:
            watch.samples += 1
            watch.seen |= remote_endpoints(stdout.decode())
        else:
            watch.failed_samples += 1
        await asyncio.sleep(interval)


# ---------------------------------------------------------------------------
# Prefect server addresses
# ---------------------------------------------------------------------------


async def prefect_server_addresses(kubeconfig_path: str) -> set[str]:
    """The ClusterIP of the Prefect Service and the IPs of the pods behind it."""
    await k8s_config.load_config(config_file=kubeconfig_path)
    api_client = kubeclient.ApiClient()
    try:
        core = kubeclient.CoreV1Api(api_client)
        service = await core.read_namespaced_service(PREFECT_SERVICE, STYRMIN_NAMESPACE)
        addresses = {
            ip for ip in (service.spec.cluster_ips or [service.spec.cluster_ip]) if ip
        }
        endpoints = await core.read_namespaced_endpoints(
            PREFECT_SERVICE, STYRMIN_NAMESPACE
        )
        for subset in endpoints.subsets or []:
            for address in subset.addresses or []:
                addresses.add(address.ip)
        return addresses
    finally:
        await api_client.close()


# ---------------------------------------------------------------------------
# Agent settings
# ---------------------------------------------------------------------------


def agent_env(kubeconfig_path: str) -> dict[str, str]:
    """The literal environment values of the agent container in the Deployment."""
    import json

    deployment = json.loads(
        kubectl(
            kubeconfig_path,
            "get",
            "deployment",
            "-n",
            STYRMIN_NAMESPACE,
            AGENT_DEPLOYMENT,
            "-o",
            "json",
        )
    )
    (container,) = [
        c
        for c in deployment["spec"]["template"]["spec"]["containers"]
        if c["name"] == AGENT_CONTAINER
    ]
    return {
        entry["name"]: entry.get("value", "")
        for entry in container.get("env", [])
        if "value" in entry
    }


def set_agent_env(kubeconfig_path: str, name: str, value: str) -> None:
    """Set one environment value of the agent and wait for the new agent pod.

    The Deployment rolls out a new pod; the old one ends after its grace
    period. Returns once exactly one agent pod runs and it is ready.
    """
    kubectl(
        kubeconfig_path,
        "set",
        "env",
        "-n",
        STYRMIN_NAMESPACE,
        f"deployment/{AGENT_DEPLOYMENT}",
        "-c",
        AGENT_CONTAINER,
        f"{name}={value}",
    )
    kubectl(
        kubeconfig_path,
        "rollout",
        "status",
        "-n",
        STYRMIN_NAMESPACE,
        f"deployment/{AGENT_DEPLOYMENT}",
        "--timeout=300s",
    )
    deadline = time.monotonic() + 180
    while True:
        names = kubectl(
            kubeconfig_path,
            "get",
            "pods",
            "-n",
            STYRMIN_NAMESPACE,
            "-l",
            AGENT_SELECTOR,
            "-o",
            "jsonpath={.items[*].metadata.name}",
        ).split()
        if len(names) == 1:
            return
        assert time.monotonic() < deadline, f"old agent pod still present: {names}"
        time.sleep(2)


# ---------------------------------------------------------------------------
# Styrmin database
# ---------------------------------------------------------------------------

POSTGRES_POD = "styrmin-postgresql-0"


def psql(kubeconfig_path: str, sql: str) -> list[list[str]]:
    """Run ``sql`` in the Styrmin database; one list of columns per row."""
    output = kubectl(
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
    )
    return [line.split("|") for line in output.splitlines() if line]
