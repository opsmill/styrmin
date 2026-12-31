"""The operator reads a deployment's context as styrmin-agent (T038, issue #396)."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from styrmin_backend import config
from styrmin_backend.domain.agent_operations import AGENT_PROTOCOL_VERSION
from styrmin_backend.operator import state
from styrmin_backend.services.exceptions import AgentProtocolMismatchError

#: A made-up token; never a real credential.
TOKEN = "test-agent-token-not-a-real-secret"


@pytest.fixture(autouse=True)
def token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "agent-token"
    path.write_text(TOKEN)
    monkeypatch.setattr(config.SETTINGS.agent, "token_file", path)
    return path


def _route(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return response

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        state.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs),
    )
    return requests


async def test_fetch_context_sends_the_agent_token_and_protocol_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _route(monkeypatch, httpx.Response(401, json={"detail": "x"}))
    deployment_id = str(uuid4())

    with pytest.raises(httpx.HTTPStatusError):
        await state.fetch_context(deployment_id)

    (request,) = requests
    assert request.url.path.endswith(f"/deployments/{deployment_id}/context")
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.headers["X-Styrmin-Agent-Protocol"] == AGENT_PROTOCOL_VERSION


async def test_fetch_context_reports_a_protocol_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _route(monkeypatch, httpx.Response(426, json={"detail": "version differs"}))

    with pytest.raises(AgentProtocolMismatchError):
        await state.fetch_context(str(uuid4()))
