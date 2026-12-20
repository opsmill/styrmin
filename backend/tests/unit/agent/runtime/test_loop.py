"""The agent's operation loop: capacity, renewal, lease loss and no state on disk (T041).

Covers research R3 and R6, critique E1 and FR-028.
"""

from __future__ import annotations

import asyncio
import builtins
import io
import os
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from styrmin_backend.agent.runtime import loop as loop_module
from styrmin_backend.agent.runtime.client import AgentApiClient
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.loop import (
    HANDLER_MISSING,
    INVALID_ARGUMENTS,
    RENEW_INTERVAL_SECONDS,
    Handler,
    OperationLoop,
)
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import StepKind
from tests.helpers.agent_api import FakeAgentApi, make_lease

UPDATE = AgentOperationKind.UPDATE_INSTANCE


def _loop(
    api: FakeAgentApi,
    handlers: dict[AgentOperationKind, Handler],
    *,
    max_concurrent_operations: int = 8,
    renew_interval: float = RENEW_INTERVAL_SECONDS,
) -> OperationLoop:
    return OperationLoop(
        cast(AgentApiClient, api),
        max_concurrent_operations=max_concurrent_operations,
        holder="agent-test",
        handlers=handlers,
        renew_interval=renew_interval,
    )


async def _settle(tasks: list[asyncio.Task[None]]) -> None:
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)


# ---------------------------------------------------------------------------
# Capacity counts only top-level operations (research R6)
# ---------------------------------------------------------------------------


async def test_capacity_counts_only_top_level_operations() -> None:
    api = FakeAgentApi()
    release = asyncio.Event()

    async def blocking(_context: OperationContext) -> None:
        await release.wait()

    loop = _loop(api, {UPDATE: blocking}, max_concurrent_operations=3)
    api.batches = [
        [
            make_lease(UPDATE),
            make_lease(UPDATE),
            make_lease(UPDATE, counts_toward_capacity=False),
        ],
        [make_lease(UPDATE, counts_toward_capacity=False)],
    ]

    first = await loop.claim_once()
    second = await loop.claim_once()
    await loop.claim_once()

    # Two top-level operations run: one slot is left, however many children run.
    assert api.capacities == [3, 1, 1]
    assert loop.running_top_level == 2
    assert len(loop.running) == 4
    release.set()
    await _settle(first + second)
    assert loop.top_level_capacity == 3
    assert len(api.completions) == 4


async def test_full_capacity_still_claims_child_operations() -> None:
    api = FakeAgentApi()
    release = asyncio.Event()

    async def blocking(_context: OperationContext) -> None:
        await release.wait()

    loop = _loop(api, {UPDATE: blocking}, max_concurrent_operations=1)
    api.batches = [
        [make_lease(UPDATE)],
        [make_lease(UPDATE, counts_toward_capacity=False)],
    ]

    tasks = await loop.claim_once()
    tasks += await loop.claim_once()

    # The claim asks for no top-level work but the server still returns the child.
    assert api.capacities == [1, 0]
    assert len(loop.running) == 2
    release.set()
    await _settle(tasks)


# ---------------------------------------------------------------------------
# Renewal every 10 s (research R3)
# ---------------------------------------------------------------------------


class _RecordingAsyncio:
    """``asyncio`` for the loop module, whose ``sleep`` records its delay and returns at once."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        await asyncio.sleep(0)


async def test_the_lease_is_renewed_every_10_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert RENEW_INTERVAL_SECONDS == 10.0
    fake_asyncio = _RecordingAsyncio()
    monkeypatch.setattr(loop_module, "asyncio", fake_asyncio)
    api = FakeAgentApi()
    renewed_three_times = asyncio.Event()

    def on_renew(_operation_id: UUID) -> None:
        if len(api.renewals) >= 2:
            renewed_three_times.set()

    api.on_renew = on_renew

    async def long_running(_context: OperationContext) -> None:
        await renewed_three_times.wait()

    loop = _loop(api, {UPDATE: long_running})
    api.batches = [[make_lease(UPDATE)]]

    await _settle(await loop.claim_once())

    assert len(api.renewals) >= 3
    assert fake_asyncio.sleeps
    assert set(fake_asyncio.sleeps) == {10.0}
    assert api.completions[0]["succeeded"] is True


# ---------------------------------------------------------------------------
# A lost lease cancels the handler and writes nothing more (critique E1)
# ---------------------------------------------------------------------------


async def test_lease_lost_on_renewal_cancels_the_handler_and_writes_nothing_more() -> (
    None
):
    api = FakeAgentApi()
    started = asyncio.Event()
    cancelled = asyncio.Event()
    lease = make_lease(UPDATE)

    async def long_running(context: OperationContext) -> None:
        async with context.reporter.step(
            "resource:x", "Write X", StepKind.RESOURCE_WRITE
        ):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    loop = _loop(api, {UPDATE: long_running}, renew_interval=0.01)
    api.batches = [[lease]]

    tasks = await loop.claim_once()
    await asyncio.wait_for(started.wait(), timeout=5)
    api.lost.add(lease.operation_id)
    await _settle(tasks)

    assert cancelled.is_set()
    assert api.completions == []
    # Only the STARTED of the step; no FAILED after the lease was lost.
    assert [step["event"].name for step in api.steps] == ["STARTED"]
    assert loop.running == {}


async def test_lease_lost_on_a_step_write_stops_the_operation() -> None:
    api = FakeAgentApi()
    lease = make_lease(UPDATE)
    after_loss: list[str] = []

    async def handler(context: OperationContext) -> None:
        api.lost.add(lease.operation_id)
        await context.reporter.start_step("hook:x", "Hook", StepKind.HOOK)
        after_loss.append("ran on")

    loop = _loop(api, {UPDATE: handler})
    api.batches = [[lease]]

    await _settle(await loop.claim_once())

    assert after_loss == []
    assert api.completions == []
    assert api.steps == []


async def test_lease_lost_leaves_cluster_objects_in_place() -> None:
    """The loop runs no clean-up of its own when it stops a handler."""
    api = FakeAgentApi()
    lease = make_lease(UPDATE)
    created: list[str] = []
    started = asyncio.Event()

    async def handler(_context: OperationContext) -> None:
        created.append("job-run-x")
        started.set()
        await asyncio.Event().wait()

    loop = _loop(api, {UPDATE: handler}, renew_interval=0.01)
    api.batches = [[lease]]
    tasks = await loop.claim_once()
    await asyncio.wait_for(started.wait(), timeout=5)
    api.lost.add(lease.operation_id)
    await _settle(tasks)

    assert created == ["job-run-x"]
    assert api.completions == []


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


async def test_unknown_kind_completes_the_operation_as_failed() -> None:
    api = FakeAgentApi()
    api.batches = [[make_lease(None, kind_name="FUTURE_KIND")]]
    loop = _loop(api, {})

    await _settle(await loop.claim_once())

    (completion,) = api.completions
    assert completion["succeeded"] is False
    assert completion["error_code"] == HANDLER_MISSING
    assert "FUTURE_KIND" in completion["error"]


async def test_kind_without_a_handler_completes_the_operation_as_failed() -> None:
    api = FakeAgentApi()
    api.batches = [[make_lease(AgentOperationKind.SYNC_BSL, arguments={})]]
    loop = _loop(api, {UPDATE: lambda _c: asyncio.sleep(0)})

    await _settle(await loop.claim_once())

    assert api.completions[0]["error_code"] == HANDLER_MISSING


async def test_invalid_arguments_fail_the_operation() -> None:
    api = FakeAgentApi()
    api.batches = [[make_lease(UPDATE, arguments={"instance_id": "not-a-uuid"})]]
    loop = _loop(api, {UPDATE: lambda _c: asyncio.sleep(0)})

    await _settle(await loop.claim_once())

    assert api.completions[0]["error_code"] == INVALID_ARGUMENTS


async def test_handler_error_fails_the_operation_with_its_code() -> None:
    api = FakeAgentApi()
    api.batches = [[make_lease(UPDATE)]]

    async def broken(_context: OperationContext) -> None:
        raise ValueError("admission webhook denied")

    loop = _loop(api, {UPDATE: broken})
    await _settle(await loop.claim_once())

    (completion,) = api.completions
    assert completion["succeeded"] is False
    assert completion["error_code"] == "HANDLER_ERROR"
    assert completion["error"] == "ValueError: admission webhook denied"


async def test_handler_result_is_sent_on_completion() -> None:
    api = FakeAgentApi()
    api.batches = [[make_lease(UPDATE)]]

    async def handler(_context: OperationContext) -> dict[str, Any]:
        return {}

    loop = _loop(api, {UPDATE: handler})
    await _settle(await loop.claim_once())

    assert api.completions[0] == {
        "operation_id": api.completions[0]["operation_id"],
        "succeeded": True,
        "result": {},
        "error": None,
        "error_code": None,
    }


async def test_run_stops_on_shutdown_and_cancels_running_operations() -> None:
    api = FakeAgentApi()
    started = asyncio.Event()

    async def handler(_context: OperationContext) -> None:
        started.set()
        await asyncio.Event().wait()

    loop = _loop(api, {UPDATE: handler})
    api.batches = [[make_lease(UPDATE)]]
    shutdown = asyncio.Event()
    runner = asyncio.create_task(loop.run(shutdown))
    await asyncio.wait_for(started.wait(), timeout=5)
    shutdown.set()
    await asyncio.wait_for(runner, timeout=5)

    assert loop.running == {}
    # The lease expires on the server, which decides what happens next.
    assert api.completions == []


# ---------------------------------------------------------------------------
# No state on disk (FR-028)
# ---------------------------------------------------------------------------


async def test_no_file_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    written: list[str] = []
    real_open = builtins.open

    def guarded_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if any(flag in mode for flag in "wax+"):
            written.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    api = FakeAgentApi()

    async def handler(context: OperationContext) -> None:
        async with context.reporter.step(
            "resource:x", "Write X", StepKind.RESOURCE_WRITE
        ):
            await context.checkpoint("x")

    async def broken(_context: OperationContext) -> None:
        raise RuntimeError("boom")

    loop = _loop(
        api,
        {UPDATE: handler, AgentOperationKind.RUN_JOB_COMMAND: broken},
        renew_interval=0.01,
    )
    api.batches = [
        [
            make_lease(UPDATE),
            make_lease(
                AgentOperationKind.RUN_JOB_COMMAND,
                arguments={
                    "task_id": str(make_lease().operation_id),
                    "namespace": "ns",
                    "image": "busybox",
                    "commands": ["true"],
                },
            ),
        ]
    ]
    await _settle(await loop.claim_once())

    assert len(api.completions) == 2
    assert written == []
    assert os.listdir(tmp_path) == []
