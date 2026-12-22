"""The agent token in the Helm charts (research R2, critique E7).

The ``styrmin`` chart creates the ``agent-token`` key and gives it to the API
server only. The agent chart mounts it as a read-only file and never puts it in
the environment. For the bundled install, the agent's Secret is the one the
``styrmin`` chart creates for a release named ``styrmin``, as the E2E and demo
installs use.
"""

from __future__ import annotations

import base64
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
STYRMIN_CHART = REPO_ROOT / "helm" / "styrmin"
AGENT_CHART = REPO_ROOT / "helm" / "agent"


@pytest.fixture
def styrmin_chart(tmp_path: Path) -> Path:
    if shutil.which("helm") is None:
        pytest.skip(
            "helm is not on PATH; this test renders the chart with `helm template`"
        )
    # The subcharts in helm/styrmin/charts/ are not committed, so render a copy without them.
    chart = tmp_path / "styrmin"
    shutil.copytree(STYRMIN_CHART, chart, ignore=shutil.ignore_patterns("charts"))
    chart_yaml = yaml.safe_load((chart / "Chart.yaml").read_text())
    chart_yaml.pop("dependencies", None)
    (chart / "Chart.yaml").write_text(yaml.safe_dump(chart_yaml, sort_keys=False))
    return chart


def _render(chart: Path, template: str, *set_values: str) -> list[dict[str, Any]]:
    command = ["helm", "template", "styrmin", str(chart), "-n", "styrmin"]
    command += ["--show-only", template]
    for value in set_values:
        command += ["--set", value]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def _env_names(deployment: dict[str, Any]) -> set[str]:
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    return {entry["name"] for entry in container.get("env", [])}


def test_the_secret_holds_a_random_agent_token(styrmin_chart: Path) -> None:
    (secret,) = _render(styrmin_chart, "templates/secrets.yaml")

    token = base64.b64decode(secret["data"]["agent-token"]).decode()
    assert len(token) == 43
    assert token.isalnum()


def test_existing_secret_skips_the_generated_secret(styrmin_chart: Path) -> None:
    command = ["helm", "template", "styrmin", str(styrmin_chart), "-n", "styrmin"]
    command += ["--show-only", "templates/secrets.yaml"]
    command += ["--set", "secrets.existingSecret=mine"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "could not find template" in result.stderr


def test_only_the_api_server_gets_the_agent_token(styrmin_chart: Path) -> None:
    (server,) = _render(styrmin_chart, "templates/styrmin-server/deployment.yaml")
    (worker,) = _render(
        styrmin_chart, "templates/styrmin-server/task-worker-deployment.yaml"
    )

    assert "STYRMIN_AGENT_TOKEN" in _env_names(server)
    (container,) = server["spec"]["template"]["spec"]["containers"]
    (entry,) = [e for e in container["env"] if e["name"] == "STYRMIN_AGENT_TOKEN"]
    assert entry["valueFrom"]["secretKeyRef"] == {
        "name": "styrmin-secrets",
        "key": "agent-token",
    }
    assert "STYRMIN_AGENT_TOKEN" not in _env_names(worker)


def test_the_bundled_agent_reads_the_secret_of_the_styrmin_chart(
    styrmin_chart: Path,
) -> None:
    values = yaml.safe_load((STYRMIN_CHART / "values.yaml").read_text())
    token = values["styrmin-agent"]["agent"]["token"]
    (secret,) = _render(styrmin_chart, "templates/secrets.yaml")

    assert token == {"existingSecret": secret["metadata"]["name"], "key": "agent-token"}


def test_the_agent_mounts_the_token_file_and_never_gets_it_as_a_value() -> None:
    if shutil.which("helm") is None:
        pytest.skip(
            "helm is not on PATH; this test renders the chart with `helm template`"
        )
    (agent,) = _render(
        AGENT_CHART,
        "templates/agent-deployment.yaml",
        "agent.token.existingSecret=agent-secret",
        "agent.token.key=token",
        "agent.maxConcurrentOperations=2",
    )
    pod = agent["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    env = {entry["name"]: entry for entry in container["env"]}

    assert env["STYRMIN_AGENT_TOKEN_FILE"]["value"] == "/var/run/styrmin/agent-token"
    assert "STYRMIN_AGENT_TOKEN" not in env
    assert env["STYRMIN_AGENT_MAX_CONCURRENT_OPERATIONS"]["value"] == "2"
    assert env["STYRMIN_AGENT_ACTIONS_MAX_MEMORY_MB"]["value"] == "64"
    assert env["STYRMIN_AGENT_ACTIONS_MAX_CPU_SECONDS"]["value"] == "30"
    assert env["STYRMIN_AGENT_ACTIONS_TIMEOUT_SECONDS"]["value"] == "3600"
    (mount,) = container["volumeMounts"]
    assert mount == {
        "name": "agent-token",
        "mountPath": "/var/run/styrmin",
        "readOnly": True,
    }
    (volume,) = pod["volumes"]
    assert volume["secret"] == {
        "secretName": "agent-secret",
        "items": [{"key": "token", "path": "agent-token"}],
    }


def test_the_agent_chart_has_no_prefect_settings() -> None:
    """The agent does not connect to Prefect (FR-001, contracts/helm-values.md)."""
    if shutil.which("helm") is None:
        pytest.skip(
            "helm is not on PATH; this test renders the chart with `helm template`"
        )
    agent_values = yaml.safe_load((AGENT_CHART / "values.yaml").read_text())["agent"]
    bundled_values = yaml.safe_load((STYRMIN_CHART / "values.yaml").read_text())[
        "styrmin-agent"
    ]["agent"]
    for values in (agent_values, bundled_values):
        assert "workPool" not in values
        assert "prefectApiUrl" not in values

    (agent,) = _render(AGENT_CHART, "templates/agent-deployment.yaml")
    assert "PREFECT_API_URL" not in _env_names(agent)

    roles = _render(AGENT_CHART, "templates/roles.yaml")
    subjects = [subject["name"] for doc in roles for subject in doc.get("subjects", [])]
    assert "prefect-worker" not in subjects
