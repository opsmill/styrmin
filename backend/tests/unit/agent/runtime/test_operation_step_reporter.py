"""``StepReporter`` records an agent operation's steps under its lease (T036)."""

from __future__ import annotations

from typing import cast

import pytest

from styrmin_backend.agent.runtime.client import AgentApiClient, LeaseLost
from styrmin_backend.agent.steps.reporter import StepReporter
from styrmin_backend.domain.models import StepEvent, StepKind
from tests.helpers.agent_api import FakeAgentApi, make_lease


def _reporter(api: FakeAgentApi, **kwargs: object) -> StepReporter:
    lease = make_lease()
    return StepReporter(
        cast(AgentApiClient, api),
        lease.operation_id,
        lease.lease_id,
        **kwargs,  # type: ignore[arg-type]
    )


async def test_step_records_started_and_succeeded_by_key() -> None:
    api = FakeAgentApi()
    reporter = _reporter(api)

    async with reporter.step("resource:x", "Write X", StepKind.RESOURCE_WRITE) as step:
        assert step.id is not None
        await reporter.record_output(step.id, "line", truncated=False)

    assert [(s["event"], s["key"]) for s in api.steps] == [
        (StepEvent.STARTED, "resource:x"),
        (StepEvent.OUTPUT, "resource:x"),
        (StepEvent.SUCCEEDED, "resource:x"),
    ]


async def test_failed_block_records_the_error_and_re_raises() -> None:
    api = FakeAgentApi()
    reporter = _reporter(api, known_secrets={"s3cr3t-value"})

    with pytest.raises(ValueError):
        async with reporter.step("hook:x", "Hook", StepKind.HOOK):
            raise ValueError("bad s3cr3t-value")

    failed = api.steps[-1]
    assert failed["event"] is StepEvent.FAILED
    assert failed["error"] == "ValueError: bad <redacted>"


async def test_a_failed_write_never_fails_the_work() -> None:
    api = FakeAgentApi()

    async def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("server down")

    api.record_step = broken  # type: ignore[method-assign]
    reporter = _reporter(api)

    assert await reporter.start_step("hook:x", "Hook", StepKind.HOOK) is None


async def test_a_lost_lease_raises_and_stops_writing() -> None:
    api = FakeAgentApi()
    reporter = _reporter(api)
    api.lost.add(reporter.operation_id)

    with pytest.raises(LeaseLost):
        await reporter.start_step("hook:x", "Hook", StepKind.HOOK)
    api.lost.clear()

    assert await reporter.succeed_step("hook:x") is None
    assert api.steps == []
    assert not reporter.enabled
