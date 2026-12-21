"""The agent pod's NetworkPolicy in the agent chart (specs/agent-without-prefect T077, research R7).

The policy lets the agent pod connect only to DNS, the Styrmin API, the
Kubernetes API server and, while the agent still uses Prefect, the Prefect
server. ``helm template`` cannot read the cluster, so the Kubernetes API rule
renders with its ports and no address unless ``kubernetesApi.cidrs`` is set.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENT_CHART = REPO_ROOT / "helm" / "agent"
TEMPLATE = "templates/networkpolicy.yaml"


@pytest.fixture(autouse=True)
def _helm() -> None:
    if shutil.which("helm") is None:
        pytest.skip(
            "helm is not on PATH; this test renders the chart with `helm template`"
        )


def _render(template: str, *set_values: str) -> list[dict[str, Any]]:
    command = ["helm", "template", "styrmin", str(AGENT_CHART), "-n", "styrmin"]
    command += ["--show-only", template]
    for value in set_values:
        command += ["--set", value]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def _policy(*set_values: str) -> dict[str, Any]:
    (policy,) = _render(TEMPLATE, *set_values)
    assert policy["kind"] == "NetworkPolicy"
    return policy


def _pod_peers(policy: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """The pod selector of each rule that selects pods, by its port."""
    peers: dict[int, dict[str, Any]] = {}
    for rule in policy["spec"]["egress"]:
        for peer in rule.get("to", []):
            if "podSelector" in peer:
                (port,) = rule["ports"]
                peers[port["port"]] = peer
    return peers


def test_the_policy_selects_the_agent_pod_and_limits_its_egress() -> None:
    policy = _policy()
    (deployment,) = _render("templates/agent-deployment.yaml")

    pod_labels = deployment["spec"]["template"]["metadata"]["labels"]
    selector = policy["spec"]["podSelector"]["matchLabels"]
    assert selector.items() <= pod_labels.items()
    assert selector["app.kubernetes.io/component"] == "agent"
    assert policy["spec"]["policyTypes"] == ["Egress"]
    assert "ingress" not in policy["spec"]


def test_the_agent_reaches_dns_the_styrmin_api_and_prefect() -> None:
    policy = _policy()

    dns = policy["spec"]["egress"][0]
    assert "to" not in dns
    assert dns["ports"] == [
        {"port": 53, "protocol": "UDP"},
        {"port": 53, "protocol": "TCP"},
    ]
    assert _pod_peers(policy) == {
        8000: {
            "podSelector": {
                "matchLabels": {
                    "app.kubernetes.io/name": "styrmin",
                    "app.kubernetes.io/component": "server",
                }
            }
        },
        4200: {
            "podSelector": {
                "matchLabels": {
                    "app.kubernetes.io/name": "prefect-server",
                    "app.kubernetes.io/component": "server",
                }
            }
        },
    }


def test_without_prefect_the_policy_has_no_prefect_rule() -> None:
    peers = _pod_peers(_policy("agent.prefectApiUrl="))

    assert set(peers) == {8000}


def test_the_kubernetes_api_rule_without_a_cluster_allows_its_ports_only() -> None:
    rule = _policy()["spec"]["egress"][-1]

    assert "to" not in rule
    assert rule["ports"] == [
        {"port": 443, "protocol": "TCP"},
        {"port": 6443, "protocol": "TCP"},
    ]


def test_set_kubernetes_api_addresses_limit_the_rule_to_them() -> None:
    rule = _policy(
        "agent.networkPolicy.kubernetesApi.cidrs={10.0.0.1/32}",
        "agent.networkPolicy.kubernetesApi.ports={6443}",
    )["spec"]["egress"][-1]

    assert rule == {
        "to": [{"ipBlock": {"cidr": "10.0.0.1/32"}}],
        "ports": [{"port": 6443, "protocol": "TCP"}],
    }


def test_a_server_in_another_namespace_is_selected_by_namespace_labels() -> None:
    peers = _pod_peers(
        _policy("agent.networkPolicy.styrminApi.namespaceSelector.team=styrmin")
    )

    assert peers[8000]["namespaceSelector"] == {"matchLabels": {"team": "styrmin"}}


def test_extra_egress_rules_are_added() -> None:
    egress = _policy(
        "agent.networkPolicy.extraEgress[0].ports[0].port=9000",
    )["spec"]["egress"]

    assert egress[-1] == {"ports": [{"port": 9000}]}


def test_the_policy_can_be_turned_off() -> None:
    command = ["helm", "template", "styrmin", str(AGENT_CHART), "-n", "styrmin"]
    command += ["--show-only", TEMPLATE, "--set", "agent.networkPolicy.enabled=false"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)

    assert result.returncode != 0
    assert "could not find template" in result.stderr
