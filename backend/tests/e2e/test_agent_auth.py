"""E2E: the agent-facing API refuses every caller that is not the agent (issue #396).

From inside the cluster (the agent pod, which reaches the Styrmin API through
the Service the agent uses), the test sends each agent-facing request:

- the agent's GraphQL fields, and ``environments``;
- the REST route ``GET /deployments/{id}/context``;
- the Stafett worker API, which gives the agent its operations.

Each request is sent without a token and with a wrong token, and each is
refused. Then each GraphQL and REST request is sent with the agent's own token
and a wrong ``X-Styrmin-Agent-Protocol`` header, and without that header, and
each gets HTTP 426. The Stafett worker API needs no such header: the version is
in the name of the agent's queue. No request with the agent's token and the
right header is sent, so the test claims and changes nothing.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

import styrmin_backend.agent.status as agent_status
from styrmin_backend.agent.runtime.client import load_query as load_agent_query
from styrmin_backend.domain.agent_operations import AGENT_PROTOCOL_VERSION
from styrmin_backend.orchestration.tasks import MOUNT_PATH
from tests.e2e.helpers.agent_pod import agent_exec, agent_pod_name
from tests.functional.graphql._queries import load_query as load_test_query

pytestmark = [
    pytest.mark.ci,
    pytest.mark.shard_general,
    pytest.mark.api_only(
        reason="Sends raw HTTP requests to the agent-facing API from inside the "
        "cluster; no page shows these entry points."
    ),
]

_PROBE_SCRIPT = (Path(__file__).parent / "helpers" / "agent_api_probe.py").read_text()
#: The routes of the Stafett worker API that give the agent work or change it.
WORKER_PATHS = (
    "/worker/v1/claim",
    f"/worker/v1/runs/{uuid4()}/report",
    f"/worker/v1/runs/{uuid4()}/complete",
    f"/worker/v1/runs/{uuid4()}/children",
)
_STATUS_QUERIES = Path(agent_status.__file__).parent


def _status_query(name: str) -> str:
    return (_STATUS_QUERIES / f"{name}.graphql").read_text()


def _requests() -> list[dict[str, Any]]:
    """One request per agent-facing entry point, with variables of the right types."""
    lease = {"operationId": str(uuid4()), "attempt": 1}
    deployment_id = str(uuid4())
    graphql = [
        ("agentDeployments", _status_query("list_agent_deployments"), {}),
        (
            "agentOperationCredentials",
            load_agent_query("get_agent_operation_credentials"),
            lease,
        ),
        (
            "agentOperationInput",
            load_agent_query("get_agent_operation_input"),
            lease,
        ),
        (
            "recordAgentOperationStep",
            load_agent_query("record_agent_operation_step"),
            {
                "input": {
                    **lease,
                    "key": "e2e-auth-probe",
                    "event": "STARTED",
                    "name": "e2e auth probe",
                    "kind": "HOOK",
                }
            },
        ),
        # The earlier entry points of issue #396.
        (
            "reportPodStatuses",
            _status_query("report_pod_statuses"),
            {
                "reports": [
                    {
                        "deploymentId": deployment_id,
                        "pods": [
                            {
                                "podName": "e2e-auth-probe-0",
                                "namespace": f"styrmin-{deployment_id}",
                                "phase": "RUNNING",
                                "ready": True,
                                "restartCount": 0,
                            }
                        ],
                    }
                ]
            },
        ),
        (
            "reportDeploymentStatuses",
            _status_query("report_deployment_statuses"),
            {
                "reports": [
                    {
                        "deploymentId": deployment_id,
                        "phase": "Ready",
                        "displayState": "Running",
                    }
                ]
            },
        ),
        ("environments", load_test_query("list_environments"), {}),
    ]
    requests: list[dict[str, Any]] = [
        {"name": name, "query": query, "variables": variables}
        for name, query, variables in graphql
    ]
    requests.append(
        {
            "name": "GET /deployments/{id}/context",
            "path": f"/deployments/{deployment_id}/context",
        }
    )
    return requests


def _worker_requests() -> list[dict[str, Any]]:
    """Requests to the Stafett worker API: take an operation, and report on one."""
    return [
        {
            "name": f"POST {path}",
            "path": f"{MOUNT_PATH}{path}",
            "json": {},
            "headers": {"Stafett-Protocol": "1"},
        }
        for path in WORKER_PATHS
    ]


def _probe(
    kubeconfig_path: str,
    callers: list[dict[str, Any]],
    requests: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    pod = agent_pod_name(kubeconfig_path)
    output = agent_exec(
        kubeconfig_path,
        pod,
        "python",
        "-c",
        _PROBE_SCRIPT,
        json.dumps({"requests": requests, "callers": callers}),
    )
    results = [json.loads(line) for line in output.splitlines() if line.strip()]
    assert len(results) == len(callers) * len(requests), output
    for result in results:
        print(json.dumps(result))
    return results


async def test_agent_api_refuses_anonymous_and_wrong_token_callers(
    # Installs Styrmin and the agent, and gives the test its api-chromium id for CI.
    styrmin_resources: dict,  # noqa: ARG001
    vcluster: dict,
) -> None:
    # A random value in the token's alphabet and length: never a valid session.
    wrong_token = secrets.token_urlsafe(32)
    results = _probe(
        vcluster["kubeconfig_path"],
        [
            {"name": "anonymous", "token": None, "protocol": AGENT_PROTOCOL_VERSION},
            {
                "name": "wrong-token",
                "token": wrong_token,
                "protocol": AGENT_PROTOCOL_VERSION,
            },
        ],
        _requests() + _worker_requests(),
    )

    accepted = []
    for result in results:
        if result["request"].startswith(("GET ", "POST ")):
            refused = result["status"] == 401
        else:
            refused = (
                result["status"] == 200
                and result["codes"] == ["UNAUTHENTICATED"]
                and not result["has_data"]
            )
        if not refused:
            accepted.append(result)
    assert not accepted, f"requests not refused: {json.dumps(accepted, indent=2)}"


async def test_agent_token_with_a_wrong_protocol_header_gets_426(
    # Installs Styrmin and the agent, and gives the test its api-chromium id for CI.
    styrmin_resources: dict,  # noqa: ARG001
    vcluster: dict,
) -> None:
    results = _probe(
        vcluster["kubeconfig_path"],
        [
            {"name": "wrong-protocol", "token": "agent", "protocol": "0"},
            {"name": "no-protocol", "token": "agent", "protocol": None},
        ],
        _requests(),
    )

    not_426 = [
        result
        for result in results
        if result["status"] != 426
        or result["codes"] != ["AGENT_PROTOCOL_MISMATCH"]
        or result["has_data"]
    ]
    assert not not_426, f"requests without HTTP 426: {json.dumps(not_426, indent=2)}"
