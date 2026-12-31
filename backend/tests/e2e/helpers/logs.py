"""Cluster and Prefect log-reading helpers for E2E tests."""

from __future__ import annotations

import subprocess
from datetime import datetime

import kr8s.asyncio
from kr8s.asyncio.objects import Service as AsyncService
from prefect.client.orchestration import PrefectClient
from prefect.client.schemas.filters import LogFilter, LogFilterTimestamp

from tests.e2e.conftest import _portforward, _wait_for_http


async def prefect_log_messages(vcluster: dict, since: datetime) -> list[str]:
    """Every message that Prefect's log table holds from ``since``, all flow runs."""
    kr8s_api = await kr8s.asyncio.api(kubeconfig=vcluster["kubeconfig_path"])
    service = await AsyncService.get(
        "prefect-server", namespace="styrmin", api=kr8s_api
    )
    messages: list[str] = []
    async with _portforward(service, remote_port=4200) as port:
        prefect_url = f"http://localhost:{port}/api"
        await _wait_for_http(f"{prefect_url}/health", timeout=60.0)
        async with PrefectClient(api=prefect_url) as prefect:
            while True:
                page = await prefect.read_logs(
                    log_filter=LogFilter(timestamp=LogFilterTimestamp(after_=since)),
                    limit=200,
                    offset=len(messages),
                )
                messages.extend(log.message for log in page)
                if len(page) < 200:
                    return messages


def styrmin_pod_logs(kubeconfig: str, since: datetime) -> str:
    """The logs of the server, the task worker and the agent from ``since``."""
    pods = subprocess.run(
        [
            "kubectl",
            "--kubeconfig",
            kubeconfig,
            "get",
            "pods",
            "-n",
            "styrmin",
            "-o",
            "name",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    styrmin_pods = [
        pod
        for pod in pods
        if pod.startswith("pod/styrmin-") and "postgresql" not in pod
    ]
    assert len(styrmin_pods) >= 3, pods
    logs = []
    for pod in styrmin_pods:
        logs.append(
            subprocess.run(
                [
                    "kubectl",
                    "--kubeconfig",
                    kubeconfig,
                    "logs",
                    pod,
                    "-n",
                    "styrmin",
                    "--all-containers",
                    f"--since-time={since.isoformat()}",
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
    return "\n".join(logs)
