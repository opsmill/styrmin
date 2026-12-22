"""The authenticated agent API client (T033, research R2 and R12)."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from styrmin_backend import config
from styrmin_backend.agent.runtime.client import (
    AgentApiClient,
    AgentApiError,
    AgentTokenUnavailableError,
    LeaseLost,
    load_query,
    read_agent_token,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    AgentOperationStatus,
)
from styrmin_backend.domain.models import StepEvent, StepKind
from styrmin_backend.services.exceptions import AgentProtocolMismatchError

URL = "http://styrmin.test/graphql"
#: A made-up token; never a real credential.
TOKEN = "test-agent-token-not-a-real-secret"


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    path = tmp_path / "agent-token"
    path.write_text(TOKEN + "\n")
    return path


def _client(
    token_file: Path, handle: httpx.MockTransport | None = None
) -> AgentApiClient:
    return AgentApiClient(URL, token_file=token_file, transport=handle)


def _transport(
    requests: list[httpx.Request], response: httpx.Response
) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return response

    return httpx.MockTransport(handle)


def test_token_comes_from_the_file_not_the_environment(
    token_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STYRMIN_AGENT_TOKEN", "token-from-the-environment")
    monkeypatch.setattr(config.SETTINGS.agent, "token_file", None)

    assert read_agent_token(token_file) == TOKEN
    with pytest.raises(AgentTokenUnavailableError):
        read_agent_token()


def test_missing_or_empty_token_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AgentTokenUnavailableError, match="cannot be read"):
        read_agent_token(tmp_path / "missing")
    empty = tmp_path / "empty"
    empty.write_text("  \n")
    with pytest.raises(AgentTokenUnavailableError, match="empty"):
        read_agent_token(empty)


def test_settings_read_the_token_file_from_its_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STYRMIN_AGENT_TOKEN_FILE", "/var/run/styrmin/agent-token")
    monkeypatch.setenv("STYRMIN_AGENT_MAX_CONCURRENT_OPERATIONS", "2")

    settings = config.AgentSettings()

    assert settings.token_file == Path("/var/run/styrmin/agent-token")
    assert settings.max_concurrent_operations == 2
    assert settings.actions_max_memory_mb == 64
    assert settings.actions_max_cpu_seconds == 30
    assert settings.actions_timeout_seconds == 3600


async def test_every_request_sends_the_token_and_protocol_header(
    token_file: Path,
) -> None:
    requests: list[httpx.Request] = []
    transport = _transport(
        requests,
        httpx.Response(
            200,
            json={"data": {"renewAgentOperationLease": "2026-12-20T10:00:30+00:00"}},
        ),
    )
    async with _client(token_file, transport) as client:
        await client.renew(uuid4(), uuid4())
        await client.renew(uuid4(), uuid4())

    assert len(requests) == 2
    for request in requests:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers["X-Styrmin-Agent-Protocol"] == "1"
        body = json.loads(request.content)
        assert body["query"] == load_query("renew_agent_operation_lease")


async def test_claim_parses_the_leases(token_file: Path) -> None:
    operation_id, lease_id = uuid4(), uuid4()
    requests: list[httpx.Request] = []
    transport = _transport(
        requests,
        httpx.Response(
            200,
            json={
                "data": {
                    "claimAgentOperations": [
                        {
                            "operationId": str(operation_id),
                            "leaseId": str(lease_id),
                            "kind": "UPDATE_INSTANCE",
                            "deploymentId": None,
                            "arguments": {"instance_id": str(uuid4())},
                            "attempt": 1,
                            "checkpoint": None,
                            "leaseExpiresAt": "2026-12-20T10:00:30+00:00",
                            "countsTowardCapacity": False,
                        },
                        {
                            "operationId": str(uuid4()),
                            "leaseId": str(uuid4()),
                            "kind": "FUTURE_KIND",
                            "arguments": {},
                            "attempt": 1,
                            "leaseExpiresAt": "2026-12-20T10:00:30+00:00",
                            "countsTowardCapacity": True,
                        },
                    ]
                }
            },
        ),
    )
    async with _client(token_file, transport) as client:
        first, unknown = await client.claim(3, "agent-0")

    assert json.loads(requests[0].content)["variables"] == {
        "input": {"topLevelCapacity": 3, "holder": "agent-0"}
    }
    assert first.operation_id == operation_id
    assert first.kind is AgentOperationKind.UPDATE_INSTANCE
    assert first.counts_toward_capacity is False
    assert unknown.kind is None
    assert unknown.kind_name == "FUTURE_KIND"


async def test_record_step_returns_the_step_id(token_file: Path) -> None:
    step_id = uuid4()
    requests: list[httpx.Request] = []
    transport = _transport(
        requests,
        httpx.Response(200, json={"data": {"recordAgentOperationStep": str(step_id)}}),
    )
    async with _client(token_file, transport) as client:
        found = await client.record_step(
            uuid4(),
            uuid4(),
            key="hook:setup:pre",
            event=StepEvent.STARTED,
            name="Pre-setup hook",
            kind=StepKind.HOOK,
        )

    assert found == step_id
    record = json.loads(requests[0].content)["variables"]["input"]
    assert record["event"] == "STARTED"
    assert record["kind"] == "HOOK"
    assert "error" not in record


async def test_complete_returns_the_status(token_file: Path) -> None:
    transport = _transport(
        [], httpx.Response(200, json={"data": {"completeAgentOperation": "FAILED"}})
    )
    async with _client(token_file, transport) as client:
        status = await client.complete(
            uuid4(), uuid4(), succeeded=False, error="boom", error_code="HANDLER_ERROR"
        )
    assert status is AgentOperationStatus.FAILED


async def test_lease_invalid_raises_lease_lost(token_file: Path) -> None:
    operation_id = uuid4()
    transport = _transport(
        [],
        httpx.Response(
            200,
            json={
                "data": None,
                "errors": [
                    {
                        "message": "The lease is not valid",
                        "extensions": {
                            "code": "AGENT_LEASE_INVALID",
                            "operation_id": str(operation_id),
                        },
                    }
                ],
            },
        ),
    )
    async with _client(token_file, transport) as client:
        with pytest.raises(LeaseLost) as raised:
            await client.renew(operation_id, uuid4())
    assert raised.value.operation_id == str(operation_id)


async def test_other_graphql_errors_raise_agent_api_error(token_file: Path) -> None:
    transport = _transport(
        [],
        httpx.Response(
            200,
            json={
                "data": None,
                "errors": [{"message": "no", "extensions": {"code": "FORBIDDEN"}}],
            },
        ),
    )
    async with _client(token_file, transport) as client:
        with pytest.raises(AgentApiError) as raised:
            await client.claim(1, "agent-0")
    assert raised.value.code == "FORBIDDEN"


async def test_http_426_raises_protocol_mismatch(token_file: Path) -> None:
    transport = _transport(
        [],
        httpx.Response(
            426, json={"detail": "The agent protocol version does not match"}
        ),
    )
    async with _client(token_file, transport) as client:
        with pytest.raises(AgentProtocolMismatchError, match="does not match"):
            await client.claim(1, "agent-0")


async def test_http_401_raises_agent_api_error(token_file: Path) -> None:
    transport = _transport([], httpx.Response(401, json={"detail": "no session"}))
    async with _client(token_file, transport) as client:
        with pytest.raises(AgentApiError) as raised:
            await client.claim(1, "agent-0")
    assert raised.value.code == "401"
