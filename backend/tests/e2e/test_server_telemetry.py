"""E2E coverage for the server's daily telemetry report (spec 020, issue #274).

The chart points ``STYRMIN_TELEMETRY_ENDPOINT`` at the in-cluster sink of the
``telemetry_sink`` fixture. The test reads the server's startup log line, runs
``styrmin telemetry show`` in the server pod, starts the daily workflow from that
pod, and inspects the report the sink received.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

import httpx
import pytest
import yaml

from tests.e2e.conftest import FIXTURES_DIR
from tests.e2e.helpers.agent_pod import workflow_runs

pytestmark = [pytest.mark.shard_general]

_SERVER_POD_SELECTOR = (
    "app.kubernetes.io/component=server,app.kubernetes.io/name=styrmin"
)
_RUN_TIMEOUT_SECONDS = 120.0
#: Starts the workflow that the daily schedule starts, and prints the id of the run.
_START_REPORT = """
import asyncio
from styrmin_backend.orchestration.server import configure_orchestration
from styrmin_backend.orchestration.tasks import send_telemetry_report, tasks

async def main():
    configure_orchestration()
    print((await tasks.start(send_telemetry_report)).id)

asyncio.run(main())
"""

# FR-006 keys in contract order (contracts/telemetry-report-wire-format.md).
_REPORT_DATA_KEYS = [
    "install_id",
    "styrmin_version",
    "python_version",
    "os_family",
    "arch",
    "cluster_count",
    "environment_count",
    "deployment_count",
    "drivers",
]
_DRIVER_ENTRY_KEYS = ["name", "version", "source_type", "deployment_count"]
_ENVELOPE_KEYS = ["data", "checksum", "kind", "payload_format"]


async def _sink_reports(sink_url: str) -> list[dict[str, Any]]:
    async with httpx.AsyncClient() as client:
        response = await client.get(f"{sink_url}/reports", timeout=10)
    response.raise_for_status()
    return response.json()


async def _kubectl(kubeconfig_path: str, *args: str) -> str:
    """Run kubectl in the ``styrmin`` namespace without blocking the port-forwards; return stdout."""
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


async def _server_pod(kubeconfig_path: str) -> str:
    pod = (
        await _kubectl(
            kubeconfig_path,
            "get",
            "pods",
            "-l",
            _SERVER_POD_SELECTOR,
            "-o",
            "jsonpath={.items[0].metadata.name}",
        )
    ).strip()
    assert pod, "styrmin-server pod not found in vcluster"
    return pod


def _sink_endpoint() -> str:
    """The endpoint ``styrmin-values.yaml`` gives the chart (the sink's cluster DNS name)."""
    values = yaml.safe_load((FIXTURES_DIR / "styrmin-values.yaml").read_text())
    return values["styrmin"]["telemetry"]["endpoint"]


async def _startup_telemetry_lines(kubeconfig_path: str) -> list[str]:
    """Return the ``Telemetry is …`` lines of the running server container's whole log."""
    pod = await _server_pod(kubeconfig_path)
    log = await _kubectl(kubeconfig_path, "logs", pod, "-c", "styrmin-server")
    return [line for line in log.splitlines() if "Telemetry is " in line]


async def _telemetry_show(kubeconfig_path: str) -> dict[str, Any]:
    """Run ``styrmin telemetry show`` in the server pod and parse its output."""
    pod = await _server_pod(kubeconfig_path)
    output = await _kubectl(
        kubeconfig_path,
        "exec",
        pod,
        "-c",
        "styrmin-server",
        "--",
        "styrmin",
        "telemetry",
        "show",
    )
    return json.loads(output)


async def _run_telemetry_workflow(kubeconfig_path: str) -> dict[str, str]:
    """Start the daily workflow once, and return its run when it ended."""
    pod = await _server_pod(kubeconfig_path)
    output = await _kubectl(
        kubeconfig_path,
        "exec",
        pod,
        "-c",
        "styrmin-server",
        "--",
        "python",
        "-c",
        _START_REPORT,
    )
    run_id = output.split()[-1]
    deadline = time.monotonic() + _RUN_TIMEOUT_SECONDS
    while True:
        (run,) = await asyncio.to_thread(
            workflow_runs, kubeconfig_path, f"id = '{run_id}'"
        )
        if run["finished_at"]:
            return run
        assert time.monotonic() < deadline, f"The report was not sent: {run}"
        await asyncio.sleep(1)


@pytest.mark.ci
@pytest.mark.api_only(
    reason="Starts the daily workflow in the server pod and reads the report "
    "from the in-cluster sink; Styrmin has no UI for telemetry."
)
async def test_server_sends_daily_report(
    deployed_simple_app: dict,
    telemetry_sink: str,
) -> None:
    """One run of the daily workflow sends one report with the FR-006 data to the endpoint.

    The server logged one "Telemetry is on" line naming the endpoint when it started
    (FR-010). ``styrmin telemetry show`` sends nothing and prints the same data (FR-013).
    """
    kubeconfig_path = deployed_simple_app["kubeconfig_path"]

    startup_lines = await _startup_telemetry_lines(kubeconfig_path)
    assert len(startup_lines) == 1, (
        f"Expected one telemetry line in the server log, got: {startup_lines}"
    )
    assert "INFO" in startup_lines[0], startup_lines[0]
    assert "Telemetry is on" in startup_lines[0], startup_lines[0]
    assert f"to {_sink_endpoint()}." in startup_lines[0], startup_lines[0]

    reports_before = await _sink_reports(telemetry_sink)

    shown_data = await _telemetry_show(kubeconfig_path)
    reports_after_show = await _sink_reports(telemetry_sink)
    assert len(reports_after_show) == len(reports_before), (
        f"styrmin telemetry show sent a report: "
        f"{reports_after_show[len(reports_before) :]}"
    )

    run = await _run_telemetry_workflow(kubeconfig_path)
    assert run["state"] == "succeeded", run

    reports_after = await _sink_reports(telemetry_sink)
    new_reports = reports_after[len(reports_before) :]
    assert len(new_reports) == 1, (
        f"Expected exactly one new report at the sink, got {len(new_reports)}: "
        f"{new_reports}"
    )
    report = new_reports[0]

    assert list(report) == _ENVELOPE_KEYS
    assert report["kind"] == "styrmin"
    assert report["payload_format"] == "1.0"
    data = report["data"]
    expected_checksum = hashlib.sha256(json.dumps(data).encode("utf-8")).hexdigest()
    assert report["checksum"] == expected_checksum

    assert list(data) == _REPORT_DATA_KEYS
    assert data["styrmin_version"] != "unknown"
    assert data["cluster_count"] == 1

    drivers = data["drivers"]
    for entry in drivers:
        assert list(entry) == _DRIVER_ENTRY_KEYS, entry
    assert any(
        entry["name"] == "simple-app" and entry["deployment_count"] >= 1
        for entry in drivers
    ), f"No simple-app driver entry with a live deployment: {drivers}"

    assert data == shown_data, (
        "The sent data differs from the output of styrmin telemetry show"
    )
