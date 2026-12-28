"""``orchestration_callback`` checks that the server recorded the task state.

Before the review fix it ignored the HTTP status and the GraphQL ``errors``, so a
refused or failed post left the task running and its deployment reserved
without a trace. Now a transient failure is posted again a bounded number of
times, and any other failure raises so Prefect logs it with the flow run.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from styrmin_backend.agent.tasks import orchestration
from styrmin_backend.agent.tasks.orchestration import (
    CALLBACK_ATTEMPTS,
    CallbackError,
    load_query,
    orchestration_callback,
)

_RECORDED = {"data": {"callback": {"message": "ok", "success": True}}}


@pytest.fixture
def post(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[list[httpx.Response | Exception]], list[httpx.Request]]:
    """Answer the callback posts with ``answers`` in order; returns the requests."""

    def install(answers: list[httpx.Response | Exception]) -> list[httpx.Request]:
        requests: list[httpx.Request] = []
        remaining = list(answers)

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            answer = remaining.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        @asynccontextmanager
        async def token() -> AsyncIterator[str]:
            yield "action-token"

        monkeypatch.setattr(orchestration, "action_api_token", token)
        monkeypatch.setattr(orchestration, "CALLBACK_RETRY_DELAY_SECONDS", 0.0)
        monkeypatch.setattr(
            orchestration,
            "httpx",
            SimpleNamespace(
                AsyncClient=lambda: httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)
                ),
                TransportError=httpx.TransportError,
            ),
        )
        return requests

    return install


def _flow_run() -> SimpleNamespace:
    return SimpleNamespace(parameters={"task_id": uuid4()})


def _state(name: str = "Completed") -> SimpleNamespace:
    return SimpleNamespace(name=name, message=None, type="COMPLETED")


async def test_the_post_uses_the_callback_operation_file(post) -> None:
    requests = post([httpx.Response(200, json=_RECORDED)])

    await orchestration_callback(None, _flow_run(), _state())

    [request] = requests
    assert b"mutation Callback" in request.content
    assert "mutation Callback(" in load_query("callback")


async def test_a_graphql_error_raises_and_is_not_posted_again(post) -> None:
    requests = post(
        [httpx.Response(200, json={"data": None, "errors": [{"message": "Unknown"}]})]
    )

    with pytest.raises(CallbackError, match="refused the callback.*Unknown"):
        await orchestration_callback(None, _flow_run(), _state())

    assert len(requests) == 1


async def test_a_refusal_in_the_result_raises(post) -> None:
    refused = {"data": {"callback": {"message": "Task not found", "success": False}}}
    post([httpx.Response(200, json=refused)])

    with pytest.raises(CallbackError, match="Task not found"):
        await orchestration_callback(None, _flow_run(), _state())


async def test_a_client_error_raises_without_retry(post) -> None:
    requests = post([httpx.Response(401)])

    with pytest.raises(CallbackError, match="HTTP 401"):
        await orchestration_callback(None, _flow_run(), _state())

    assert len(requests) == 1


async def test_a_transient_failure_is_posted_again(post) -> None:
    requests = post(
        [
            httpx.ConnectError("refused"),
            httpx.Response(503),
            httpx.Response(200, json=_RECORDED),
        ]
    )

    await orchestration_callback(None, _flow_run(), _state())

    assert len(requests) == 3


async def test_transient_failures_stop_after_the_last_attempt(post) -> None:
    requests = post([httpx.Response(502)] * CALLBACK_ATTEMPTS)

    with pytest.raises(CallbackError, match="HTTP 502"):
        await orchestration_callback(None, _flow_run(), _state())

    assert len(requests) == CALLBACK_ATTEMPTS
