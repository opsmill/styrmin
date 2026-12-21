"""Measure the Styrmin agent before and after the "agent without Prefect" change.

The three measurements of ``specs/agent-without-prefect/research.md`` R14:

1. Agent memory: the working-set bytes of the agent container, idle and during
   one upgrade. Read from the metrics API (``metrics.k8s.io``) when the cluster
   serves it, otherwise from the container's cgroup (``memory.current`` minus
   ``inactive_file``, the same formula the kubelet uses).
2. Installation complexity: the settings the agent chart passes to the agent
   container (environment variables and command options) and the Secrets the
   agent pod reads. Taken from ``helm template`` of the agent chart, so it needs
   no cluster.
3. Operation start latency. With Prefect (``--latency-source prefect``, the
   code before the change): the time from ``arun_deployment`` creating a flow
   run until that flow run enters ``RUNNING`` (``created`` to ``start_time`` of
   each flow run created during the measurement). Without Prefect
   (``--latency-source agent-operations``, the default): the time from the
   server creating an agent operation until an agent claims it (``created_at``
   to ``claimed_at`` of each ``agentoperation`` row created during the
   measurement, both written by the database clock).

With ``--image``, the script also records the size of a local container image
(``docker image inspect``).

The script writes one Markdown section per ``--label`` into the output file and
replaces that section when it runs again with the same label.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import os
import re
import socket
import statistics
import subprocess  # noqa: S404 - runs kubectl, helm and git with fixed arguments
import time
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml
from styrmin_sdk import StyrminClient

MAIN_DIRECTORY_PATH = Path(__file__).parent.parent.parent
AGENT_CHART_PATH = MAIN_DIRECTORY_PATH / "helm" / "agent"
AGENT_COMPONENT_LABEL = "app.kubernetes.io/component=agent"
AGENT_CONTAINER = "agent"

_QUANTITY_SUFFIXES = {
    "Ki": 1024,
    "Mi": 1024**2,
    "Gi": 1024**3,
    "Ti": 1024**4,
    "k": 1000,
    "M": 1000**2,
    "G": 1000**3,
    "T": 1000**4,
}


class BenchmarkError(Exception):
    """A measurement could not be taken."""


# ---------------------------------------------------------------------------
# Pure helpers (unit tested)
# ---------------------------------------------------------------------------


def parse_quantity(quantity: str) -> int:
    """Convert a Kubernetes memory quantity such as ``123456Ki`` to bytes."""
    match = re.fullmatch(r"(\d+)([A-Za-z]*)", quantity.strip())
    if match is None:
        raise BenchmarkError(f"Unknown memory quantity {quantity!r}")
    number, suffix = match.groups()
    if suffix and suffix not in _QUANTITY_SUFFIXES:
        raise BenchmarkError(f"Unknown memory quantity suffix {suffix!r} in {quantity!r}")
    return int(number) * _QUANTITY_SUFFIXES.get(suffix, 1)


def working_set_from_cgroup(memory_current: str, memory_stat: str) -> int:
    """Return the working set of a cgroup v2: ``memory.current`` minus ``inactive_file``."""
    inactive_file = 0
    for line in memory_stat.splitlines():
        key, _, value = line.partition(" ")
        if key == "inactive_file":
            inactive_file = int(value)
            break
    return max(int(memory_current.strip()) - inactive_file, 0)


@dataclass(frozen=True)
class ChartInputs:
    """The settings the agent chart passes to the agent container, and the Secrets it reads."""

    settings: list[str]
    secrets: list[str]


def _agent_deployment(rendered_manifests: str) -> dict[str, Any]:
    for document in yaml.safe_load_all(rendered_manifests):
        if not document or document.get("kind") != "Deployment":
            continue
        if document.get("metadata", {}).get("labels", {}).get("app.kubernetes.io/component") == "agent":
            return document
    raise BenchmarkError("The rendered agent chart has no Deployment labelled app.kubernetes.io/component=agent")


def _container_inputs(container: dict[str, Any]) -> ChartInputs:
    settings: list[str] = []
    secrets: list[str] = []
    for env in container.get("env") or []:
        secret_ref = (env.get("valueFrom") or {}).get("secretKeyRef")
        if secret_ref:
            secrets.append(f"env {env['name']} from Secret {secret_ref.get('name')} key {secret_ref.get('key')}")
        else:
            settings.append(f"env {env['name']}")
    secrets.extend(
        f"envFrom Secret {env_from['secretRef'].get('name')}"
        for env_from in container.get("envFrom") or []
        if "secretRef" in env_from
    )
    command = [str(argument) for argument in [*(container.get("command") or []), *(container.get("args") or [])]]
    settings.extend(
        f"option {argument}"
        for argument, following in zip(command, [*command[1:], "--"], strict=True)
        if argument.startswith("--") and not following.startswith("--")
    )
    return ChartInputs(settings=settings, secrets=secrets)


def _volume_secrets(pod_spec: dict[str, Any]) -> list[str]:
    secrets: list[str] = []
    for volume in pod_spec.get("volumes") or []:
        if "secret" in volume:
            secrets.append(f"volume {volume['name']} from Secret {volume['secret'].get('secretName')}")
        secrets.extend(
            f"projected volume {volume['name']} from Secret {source['secret'].get('name')}"
            for source in (volume.get("projected") or {}).get("sources") or []
            if "secret" in source
        )
    return secrets


def agent_chart_inputs(rendered_manifests: str) -> ChartInputs:
    """Read the agent container's settings and Secrets from rendered chart manifests."""
    pod_spec = _agent_deployment(rendered_manifests)["spec"]["template"]["spec"]
    container = next((c for c in pod_spec.get("containers", []) if c.get("name") == AGENT_CONTAINER), None)
    if container is None:
        raise BenchmarkError(f"The agent Deployment has no container named {AGENT_CONTAINER!r}")
    inputs = _container_inputs(container)
    return ChartInputs(settings=inputs.settings, secrets=[*inputs.secrets, *_volume_secrets(pod_spec)])


def _parse_time(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value)


def flow_run_start_latencies(flow_runs: Iterable[dict[str, Any]]) -> list[float]:
    """Return, in seconds, the time from creation to ``RUNNING`` of each flow run that started."""
    latencies: list[float] = []
    for flow_run in flow_runs:
        created = flow_run.get("created")
        started = flow_run.get("start_time")
        if not created or not started:
            continue
        latencies.append((_parse_time(started) - _parse_time(created)).total_seconds())
    return latencies


def operation_start_latencies(rows: str) -> list[float]:
    """Parse ``psql -At`` rows of ``kind|seconds`` and return the seconds of each claimed operation."""
    latencies: list[float] = []
    for line in rows.splitlines():
        _, separator, seconds = line.strip().rpartition("|")
        if not separator or not seconds:
            continue
        latencies.append(float(seconds))
    return latencies


def write_section(path: Path, label: str, body: str) -> None:
    """Write ``body`` as the section ``label`` of ``path``, replacing an earlier one."""
    begin = f"<!-- benchmark-agent:begin {label} -->"
    end = f"<!-- benchmark-agent:end {label} -->"
    block = f"{begin}\n{body.rstrip()}\n{end}\n"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end) + r"\n?", re.DOTALL)
    if pattern.search(text):
        path.write_text(pattern.sub(lambda _: block, text, count=1), encoding="utf-8")
        return
    path.write_text(f"{text.rstrip()}\n\n{block}" if text.strip() else block, encoding="utf-8")


# ---------------------------------------------------------------------------
# Cluster access
# ---------------------------------------------------------------------------


@dataclass
class Kubectl:
    """Run ``kubectl`` against one kubeconfig and namespace."""

    kubeconfig: str | None
    namespace: str

    def _base(self) -> list[str]:
        base = ["kubectl"]
        if self.kubeconfig:
            base += ["--kubeconfig", self.kubeconfig]
        return base

    async def run(self, *args: str, namespaced: bool = True) -> str:
        command = self._base() + (["-n", self.namespace] if namespaced else []) + list(args)
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            # kubectl repeats connection errors; the last line says what failed.
            reason = (stderr.decode().strip().splitlines() or ["no error output"])[-1]
            raise BenchmarkError(f"kubectl {' '.join(args)} failed: {reason}")
        return stdout.decode()

    async def agent_pod(self, selector: str) -> str:
        names = (await self.run("get", "pods", "-l", selector, "-o", "jsonpath={.items[*].metadata.name}")).split()
        if len(names) != 1:
            raise BenchmarkError(
                f"Expected one agent pod with label {selector} in namespace {self.namespace}, found {names}"
            )
        return names[0]

    async def working_set(self, pod: str) -> tuple[int, str]:
        """Return the agent container's working-set bytes and where they were read."""
        with contextlib.suppress(BenchmarkError):
            raw = await self.run(
                "get", "--raw", f"/apis/metrics.k8s.io/v1beta1/namespaces/{self.namespace}/pods/{pod}", namespaced=False
            )
            metrics = yaml.safe_load(raw)
            for container in metrics.get("containers", []):
                if container.get("name") == AGENT_CONTAINER:
                    return parse_quantity(container["usage"]["memory"]), "metrics API"
        current = await self.run("exec", pod, "-c", AGENT_CONTAINER, "--", "cat", "/sys/fs/cgroup/memory.current")
        stat = await self.run("exec", pod, "-c", AGENT_CONTAINER, "--", "cat", "/sys/fs/cgroup/memory.stat")
        return working_set_from_cgroup(current, stat), "cgroup v2"

    @contextlib.asynccontextmanager
    async def port_forward(self, service: str, remote_port: int) -> AsyncIterator[str]:
        """Forward a free local port to ``service`` and yield its URL."""
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            local_port = probe.getsockname()[1]
        command = [*self._base(), "-n", self.namespace, "port-forward", service, f"{local_port}:{remote_port}"]
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", local_port), timeout=1):
                    break
                if process.returncode is not None or time.monotonic() > deadline:
                    raise BenchmarkError(f"Could not port-forward {service}:{remote_port}")
                await asyncio.sleep(0.5)
            yield f"http://127.0.0.1:{local_port}"
        finally:
            if process.returncode is None:
                process.terminate()
            await process.wait()


def image_size(image: str) -> int:
    """Return the size in bytes of a local container image."""
    result = subprocess.run(  # noqa: S603
        ["docker", "image", "inspect", "--format", "{{.Size}}", image],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise BenchmarkError(f"docker image inspect {image} failed: {result.stderr.strip()}")
    return int(result.stdout.strip())


def render_agent_chart(chart: Path = AGENT_CHART_PATH) -> str:
    """Render the agent chart with its default values."""
    result = subprocess.run(  # noqa: S603
        ["helm", "template", "agent", str(chart)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise BenchmarkError(f"helm template failed: {result.stderr.strip()}")
    return result.stdout


# ---------------------------------------------------------------------------
# Measurements
# ---------------------------------------------------------------------------


@dataclass
class MemoryMeasurement:
    """Working-set samples of the agent container, in bytes."""

    samples: list[int] = field(default_factory=list)
    source: str = ""

    def summary(self) -> str:
        if not self.samples:
            return "not measured"
        mib = [sample / 1024**2 for sample in self.samples]
        return f"median {statistics.median(mib):.1f} MiB, peak {max(mib):.1f} MiB ({len(mib)} samples, {self.source})"


async def sample_memory(kubectl: Kubectl, pod: str, measurement: MemoryMeasurement, stop: asyncio.Event) -> None:
    """Sample the agent's working set every second until ``stop`` is set."""
    while not stop.is_set():
        value, source = await kubectl.working_set(pod)
        measurement.samples.append(value)
        measurement.source = source
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=1)


async def measure_idle(kubectl: Kubectl, pod: str, samples: int) -> MemoryMeasurement:
    measurement = MemoryMeasurement()
    for _ in range(samples):
        value, source = await kubectl.working_set(pod)
        measurement.samples.append(value)
        measurement.source = source
        await asyncio.sleep(1)
    return measurement


async def measure_upgrade(
    kubectl: Kubectl,
    *,
    pod: str,
    styrmin_url: str,
    deployment_id: str,
    version: str,
    max_wait: float,
) -> tuple[MemoryMeasurement, str]:
    """Upgrade one deployment and sample the agent's memory until the task ends."""
    measurement = MemoryMeasurement()
    stop = asyncio.Event()
    sampler = asyncio.create_task(sample_memory(kubectl, pod, measurement, stop))
    try:
        async with StyrminClient(server_address=styrmin_url, timeout=60) as client:
            task = await client.deployments.update_version(deployment_id, version)
            if task is None:
                raise BenchmarkError(f"Deployment {deployment_id} already runs version {version}; nothing to upgrade")
            outcome = await client.deployments.wait_for_task(task.id, max_wait=max_wait)
            result = "succeeded" if outcome.succeeded else f"did not succeed: {outcome.failure_reason}"
    finally:
        stop.set()
        await sampler
    return measurement, f"upgrade task {task.id} to version {version} {result}"


async def prefect_flow_runs(prefect_url: str, since: dt.datetime) -> list[dict[str, Any]]:
    """Return the flow runs whose expected start time is after ``since``."""
    body = {
        "flow_runs": {"expected_start_time": {"after_": since.isoformat()}},
        "sort": "EXPECTED_START_TIME_ASC",
        "limit": 200,
    }
    async with httpx.AsyncClient(base_url=prefect_url.rstrip("/"), timeout=30) as client:
        response = await client.post("/flow_runs/filter", json=body)
        response.raise_for_status()
        return response.json()


async def agent_operation_rows(kubectl: Kubectl, postgres_pod: str, since: dt.datetime) -> str:
    """Return ``kind|seconds`` rows for the agent operations created after ``since`` that an agent claimed."""
    query = (
        "SELECT kind, extract(epoch FROM claimed_at - created_at) FROM agentoperation "  # noqa: S608 - fixed query, timestamp from the script
        f"WHERE claimed_at IS NOT NULL AND created_at >= '{since.isoformat()}' ORDER BY created_at"
    )
    # The Bitnami PostgreSQL image sets these variables in the container; the
    # password is in a file when the chart mounts it from a Secret.
    script = (
        'PGPASSWORD="${POSTGRES_PASSWORD:-$(cat "$POSTGRES_PASSWORD_FILE")}" '
        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DATABASE" -At -c "$0"'
    )
    return await kubectl.run("exec", postgres_pod, "--", "sh", "-c", script, query)


def latency_summary(latencies: list[float], unit: str = "flow runs") -> str:
    if not latencies:
        return f"not measured: no {unit} started in the window"
    return (
        f"median {statistics.median(latencies):.2f} s, min {min(latencies):.2f} s, "
        f"max {max(latencies):.2f} s ({len(latencies)} {unit})"
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


@dataclass
class BenchmarkOptions:
    """Options of ``invoke benchmark-agent``."""

    output: Path
    label: str
    kubeconfig: str | None
    namespace: str
    selector: str
    styrmin_url: str | None
    prefect_url: str | None
    deployment_id: str | None
    version: str | None
    idle_samples: int
    since_minutes: int
    max_wait: float
    latency_source: str = "agent-operations"
    postgres_pod: str = "styrmin-postgresql-0"
    image: str | None = None
    commit: str | None = None
    agent_chart: Path = AGENT_CHART_PATH


async def measure_latency(kubectl: Kubectl, options: BenchmarkOptions, since: dt.datetime) -> str:
    """Summarize the start latency of the operations or flow runs created after ``since``."""
    if options.latency_source != "prefect":
        rows = await agent_operation_rows(kubectl, options.postgres_pod, since)
        return latency_summary(operation_start_latencies(rows), "agent operations")
    if options.prefect_url:
        flow_runs = await prefect_flow_runs(options.prefect_url, since)
    else:
        async with kubectl.port_forward("svc/prefect-server", 4200) as prefect_url:
            flow_runs = await prefect_flow_runs(f"{prefect_url}/api", since)
    return latency_summary(flow_run_start_latencies(flow_runs))


async def run_benchmark(options: BenchmarkOptions) -> str:
    """Take every measurement that the options allow and write the section. Return the section."""
    started = dt.datetime.now(dt.UTC)
    lines = [
        f"## Agent measurements: {options.label}",
        "",
        f"- Measured at: {started.isoformat(timespec='seconds')}",
        f"- Git commit: {options.commit or _git_commit()}",
        f"- Command: `uv run invoke benchmark-agent --label {options.label}`",
        "",
    ]

    if options.image:
        try:
            size = f"{image_size(options.image) / 1024**2:.1f} MiB"
        except BenchmarkError as exc:
            size = f"not measured: {exc}"
        lines += ["### Container image", "", f"- `{options.image}`: {size} (`docker image inspect`)", ""]

    chart = agent_chart_inputs(render_agent_chart(options.agent_chart))
    lines += [
        "### Settings and Secrets of the agent chart",
        "",
        f"- Settings the chart passes to the agent container: {len(chart.settings)}",
        *[f"  - {setting}" for setting in chart.settings],
        f"- Secrets the agent pod reads: {len(chart.secrets)}",
        *[f"  - {secret}" for secret in chart.secrets],
        "",
    ]

    kubectl = Kubectl(kubeconfig=options.kubeconfig or os.environ.get("KUBECONFIG"), namespace=options.namespace)
    memory_lines: list[str] = []
    latency_line = "not measured"
    if options.latency_source == "prefect":
        latency_label = "From `arun_deployment` creating a flow run to the flow run entering RUNNING"
    else:
        latency_label = "From the server creating an agent operation to an agent claiming it"
    try:
        pod = await kubectl.agent_pod(options.selector)
        idle = await measure_idle(kubectl, pod, options.idle_samples)
        memory_lines.append(f"- Idle: {idle.summary()}")
        window_start = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=options.since_minutes)
        if options.deployment_id and options.version and options.styrmin_url:
            window_start = dt.datetime.now(dt.UTC)
            during, note = await measure_upgrade(
                kubectl,
                pod=pod,
                styrmin_url=options.styrmin_url,
                deployment_id=options.deployment_id,
                version=options.version,
                max_wait=options.max_wait,
            )
            memory_lines.append(f"- During one upgrade: {during.summary()}; {note}")
        else:
            memory_lines.append("- During one upgrade: not measured: give --styrmin-url, --deployment-id and --version")
        latency_line = await measure_latency(kubectl, options, window_start)
    except BenchmarkError as exc:
        memory_lines.append(f"- Not measured: {exc}")
        if latency_line == "not measured":
            latency_line = f"not measured: {exc}"

    lines += ["### Agent memory (container working set)", "", *memory_lines, ""]
    lines += [
        "### Operation start latency",
        "",
        f"- {latency_label}: {latency_line}",
        "",
    ]
    section = "\n".join(lines)
    write_section(options.output, options.label, section)
    return section


def _git_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=MAIN_DIRECTORY_PATH,
    )
    return result.stdout.strip() or "unknown"
