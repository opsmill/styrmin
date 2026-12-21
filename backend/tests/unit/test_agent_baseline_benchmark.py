"""Unit tests for the pure parts of ``tasks/benchmarks/agent_baseline.py`` (research R14)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

# ``tasks/`` is not an installed package, so load the script from its path.
_SCRIPT = (
    Path(__file__).resolve().parents[3] / "tasks" / "benchmarks" / "agent_baseline.py"
)
_SPEC = importlib.util.spec_from_file_location("agent_baseline", _SCRIPT)
assert _SPEC is not None
assert _SPEC.loader is not None
agent_baseline = importlib.util.module_from_spec(_SPEC)
sys.modules["agent_baseline"] = agent_baseline
_SPEC.loader.exec_module(agent_baseline)

BenchmarkError = agent_baseline.BenchmarkError
agent_chart_inputs = agent_baseline.agent_chart_inputs
flow_run_start_latencies = agent_baseline.flow_run_start_latencies
latency_summary = agent_baseline.latency_summary
operation_start_latencies = agent_baseline.operation_start_latencies
parse_quantity = agent_baseline.parse_quantity
render_agent_chart = agent_baseline.render_agent_chart
working_set_from_cgroup = agent_baseline.working_set_from_cgroup
write_section = agent_baseline.write_section


@pytest.mark.parametrize(
    ("quantity", "expected"),
    [("1024", 1024), ("2Ki", 2048), ("3Mi", 3 * 1024**2), ("1G", 1000**3)],
)
def test_parse_quantity(quantity: str, expected: int) -> None:
    assert parse_quantity(quantity) == expected


def test_parse_quantity_rejects_an_unknown_suffix() -> None:
    with pytest.raises(BenchmarkError):
        parse_quantity("3Xi")


def test_working_set_subtracts_inactive_file() -> None:
    stat = "anon 100\nfile 500\ninactive_file 300\nactive_file 200\n"
    assert working_set_from_cgroup("1000\n", stat) == 700


def test_working_set_is_never_negative() -> None:
    assert working_set_from_cgroup("100", "inactive_file 300") == 0


_MANIFEST = """
apiVersion: v1
kind: ServiceAccount
metadata:
  name: agent
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: agent
  labels:
    app.kubernetes.io/component: agent
spec:
  template:
    spec:
      containers:
        - name: agent
          command: [styrmin, agent, start, --work-pool, pool, --clusterwide]
          env:
            - name: STYRMIN_URL_API
              value: http://styrmin-server:8000
            - name: TOKEN
              valueFrom:
                secretKeyRef: {name: styrmin-secrets, key: agent-token}
      volumes:
        - name: token
          secret: {secretName: styrmin-secrets}
"""


def test_agent_chart_inputs_counts_settings_and_secrets() -> None:
    inputs = agent_chart_inputs(_MANIFEST)

    assert inputs.settings == ["env STYRMIN_URL_API", "option --work-pool"]
    assert inputs.secrets == [
        "env TOKEN from Secret styrmin-secrets key agent-token",
        "volume token from Secret styrmin-secrets",
    ]


def test_agent_chart_inputs_requires_the_agent_deployment() -> None:
    with pytest.raises(BenchmarkError):
        agent_chart_inputs(
            "apiVersion: v1\nkind: ServiceAccount\nmetadata: {name: agent}\n"
        )


def test_agent_chart_renders_with_its_defaults() -> None:
    """The real agent chart renders and has an agent container, so the measurement runs offline."""
    inputs = agent_chart_inputs(render_agent_chart())

    assert inputs.settings


def test_flow_run_start_latencies_skips_runs_that_never_started() -> None:
    flow_runs = [
        {
            "created": "2026-12-20T10:00:00+00:00",
            "start_time": "2026-12-20T10:00:02.500000+00:00",
        },
        {"created": "2026-12-20T10:01:00+00:00", "start_time": None},
    ]

    assert flow_run_start_latencies(flow_runs) == [2.5]


def test_operation_start_latencies_reads_psql_rows() -> None:
    rows = "deploy|0.412\nrun_job|1.5\n\nnot a row\n"

    assert operation_start_latencies(rows) == [0.412, 1.5]


def test_latency_summary_names_what_it_counted() -> None:
    assert latency_summary([1.0, 3.0], "agent operations") == (
        "median 2.00 s, min 1.00 s, max 3.00 s (2 agent operations)"
    )
    assert latency_summary([], "agent operations") == (
        "not measured: no agent operations started in the window"
    )


def test_write_section_replaces_the_section_with_the_same_label(tmp_path: Path) -> None:
    output = tmp_path / "benchmarks.md"
    output.write_text("# Benchmarks\n\nIntro.\n", encoding="utf-8")

    write_section(output, "before", "first")
    write_section(output, "after", "other")
    write_section(output, "before", "second")

    text = output.read_text(encoding="utf-8")
    assert text.startswith("# Benchmarks\n\nIntro.\n")
    assert "first" not in text
    assert text.count("<!-- benchmark-agent:begin before -->") == 1
    assert text.index("second") < text.index("other")
