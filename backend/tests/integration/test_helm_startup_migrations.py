"""Startup probe and ``migrateOnStart`` value of the Styrmin Helm chart.

The server applies the pending database revisions before it answers ``/health``, so the chart
gives the start a startup probe with a budget of at least 600 seconds. The value
``styrmin.database.migrateOnStart`` turns that migration off.

Spec 034: FR-006, FR-011; research R6, R9; contracts/configuration.md.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
CHART_DIR = REPO_ROOT / "helm" / "styrmin"
SERVER_DEPLOYMENT = "templates/styrmin-server/deployment.yaml"
CONFIGMAP = "templates/configmap.yaml"
STARTUP_BUDGET_SECONDS = 600

# The values of helm/styrmin/values.yaml before spec 034, which the startup probe leaves as they are.
LIVENESS_PROBE = {
    "httpGet": {"path": "/health", "port": "http"},
    "initialDelaySeconds": 15,
    "periodSeconds": 20,
    "timeoutSeconds": 5,
    "failureThreshold": 3,
}
READINESS_PROBE = {
    "httpGet": {"path": "/health", "port": "http"},
    "initialDelaySeconds": 10,
    "periodSeconds": 10,
    "timeoutSeconds": 5,
    "failureThreshold": 3,
}


@pytest.fixture
def chart(tmp_path: Path) -> Path:
    if shutil.which("helm") is None:
        pytest.skip(
            "helm is not on PATH; this test renders the chart with `helm template`"
        )
    # The subcharts in helm/styrmin/charts/ are not committed, so render a copy without them.
    chart_yaml = yaml.safe_load((CHART_DIR / "Chart.yaml").read_text())
    chart_yaml.pop("dependencies", None)
    (tmp_path / "Chart.yaml").write_text(yaml.safe_dump(chart_yaml, sort_keys=False))
    shutil.copyfile(CHART_DIR / "values.yaml", tmp_path / "values.yaml")
    shutil.copytree(CHART_DIR / "templates", tmp_path / "templates")
    return tmp_path


def _render(chart: Path, *arguments: str) -> list[dict[str, Any]]:
    command = ["helm", "template", "t", str(chart), *arguments]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def _server_container(chart: Path, *arguments: str) -> dict[str, Any]:
    (deployment,) = _render(chart, "--show-only", SERVER_DEPLOYMENT, *arguments)
    (container,) = [
        container
        for container in deployment["spec"]["template"]["spec"]["containers"]
        if container["name"] == "styrmin-server"
    ]
    return container


def _migrate_on_start(chart: Path, *arguments: str) -> object:
    (configmap,) = _render(chart, "--show-only", CONFIGMAP, *arguments)
    return configmap["data"]["STYRMIN_DB_MIGRATE_ON_START"]


def test_server_startup_probe_checks_health_for_at_least_600_seconds(
    chart: Path,
) -> None:
    probe = _server_container(chart)["startupProbe"]

    assert probe["httpGet"] == {"path": "/health", "port": "http"}
    budget = probe.get("initialDelaySeconds", 0) + (
        probe["periodSeconds"] * probe["failureThreshold"]
    )
    assert budget >= STARTUP_BUDGET_SECONDS, probe


def test_liveness_and_readiness_probes_keep_their_values(chart: Path) -> None:
    container = _server_container(chart)

    assert container["livenessProbe"] == LIVENESS_PROBE
    assert container["readinessProbe"] == READINESS_PROBE


def test_custom_startup_probe_values_are_rendered_as_given(chart: Path) -> None:
    probe = {
        "httpGet": {"path": "/health", "port": 8000},
        "initialDelaySeconds": 20,
        "periodSeconds": 5,
        "timeoutSeconds": 3,
        "failureThreshold": 240,
    }

    container = _server_container(
        chart, "--set-json", f"startupProbe={json.dumps(probe)}"
    )

    assert container["startupProbe"] == probe


def test_null_startup_probe_renders_no_startup_probe(chart: Path) -> None:
    # Only null removes the probe: Helm merges a user-supplied `{}` with the default map.
    container = _server_container(chart, "--set", "startupProbe=null")

    assert "startupProbe" not in container


@pytest.mark.parametrize(
    ("arguments", "rendered"),
    [
        ((), "true"),
        (("--set", "styrmin.database.migrateOnStart=false"), "false"),
        (("--set-string", "styrmin.database.migrateOnStart=false"), "false"),
        # A release installed from a chart without the value, upgraded with --reuse-values.
        (("--set", "styrmin.database.migrateOnStart=null"), "true"),
    ],
    ids=["default", "set_false", "set_string_false", "without_the_value"],
)
def test_configmap_renders_migrate_on_start_as_a_quoted_boolean(
    chart: Path, arguments: tuple[str, ...], rendered: str
) -> None:
    assert _migrate_on_start(chart, *arguments) == rendered


def test_configmap_renders_migrate_on_start_false_from_a_values_file(
    chart: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    values = tmp_path_factory.mktemp("values") / "migrate-off.yaml"
    values.write_text("styrmin:\n  database:\n    migrateOnStart: false\n")

    assert _migrate_on_start(chart, "--values", str(values)) == "false"
