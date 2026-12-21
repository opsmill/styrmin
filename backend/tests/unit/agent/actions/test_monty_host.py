"""The Monty host that runs driver hooks (T057, research R7).

Each test runs a small ``actions.py`` in a real Monty pool with short limits
and checks what reaches the hook step and which typed error the run raises.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from styrmin_backend.agent.actions.monty_host import (
    OUTPUT_LIMIT_BYTES,
    HookOutput,
    HookRun,
    MontyHost,
    builtin_error,
)
from styrmin_backend.services.exceptions import (
    ActionFailedError,
    ActionLimitExceededError,
    ActionRefusedError,
    ComponentNotInVersionError,
    ComponentProfileNotReadyError,
)
from tests.unit.agent.handlers.instance_fakes import make_context

HEADER = "from styrmin_backend.actions import GlobalContext, probe\n\n"


class Recorder:
    """The step recorder of the hook output: keeps each recorded output."""

    def __init__(self) -> None:
        self.outputs: list[tuple[UUID | None, str, bool]] = []

    async def record_output(
        self, step_id: UUID | None, output: str, truncated: bool = False
    ) -> None:
        self.outputs.append((step_id, output, truncated))


@pytest.fixture
async def host() -> AsyncIterator[MontyHost]:
    monty = MontyHost(
        max_processes=1, max_memory_mb=32, max_cpu_seconds=1, timeout_seconds=10
    )
    async with monty:
        yield monty


async def _probe(value: Any = None) -> Any:
    return {"echo": value}


async def _run(
    host: MontyHost,
    body: str,
    *,
    probe: Any = _probe,
    target_version: str | None = None,
    redact: Any = lambda text: text,
) -> Recorder:
    recorder = Recorder()
    output = HookOutput(recorder, uuid4(), redact)
    arguments = "context" if target_version is None else "context, target_version"
    source = HEADER + f"async def hook({arguments}):\n" + body
    await host.run_hook(
        HookRun(
            action_name="test-action",
            function="hook",
            source=source,
            context=make_context("1.0.0", uuid4()),
            output=output,
            primitives={"probe": probe},
            target_version=target_version,
            redact=redact,
        )
    )
    return recorder


async def test_printed_output_and_primitive_results_reach_the_step(host) -> None:
    recorder = await _run(
        host,
        "    result = await probe(context.app.version)\n"
        "    print('got', result['echo'], target_version)\n",
        target_version="2.0.0",
    )

    (_, output, truncated) = recorder.outputs[-1]
    assert output == "got 1.0.0 2.0.0\n"
    assert truncated is False


async def test_the_context_is_a_read_only_copy(host) -> None:
    context = make_context("1.0.0", uuid4())

    recorder = await _run(
        host,
        "    context.app.version = '9'\n"
        "    print(context.app.version, context.components['server'].name)\n",
    )

    assert recorder.outputs[-1][1].split() == ["9", "server"]
    # The change stays in the sandbox.
    assert context.app.version == "1.0.0"


async def test_output_is_redacted(host) -> None:
    recorder = await _run(
        host,
        "    print('token=abc123')\n",
        redact=lambda text: text.replace("abc123", "***"),
    )

    assert recorder.outputs[-1][1] == "token=***\n"


async def test_output_keeps_the_last_64_kib(host) -> None:
    recorder = await _run(
        host,
        "    for i in range(200):\n        print(str(i) + ' ' + 'x' * 1000)\n",
    )

    (_, output, truncated) = recorder.outputs[-1]
    assert truncated is True
    assert len(output.encode()) <= OUTPUT_LIMIT_BYTES
    assert output.rstrip().endswith("x")
    assert "199 " in output


async def test_an_exception_fails_the_hook_with_its_message(host) -> None:
    with pytest.raises(ActionFailedError) as raised:
        await _run(host, "    raise RuntimeError('database not reachable')\n")

    assert "database not reachable" in str(raised.value)
    assert raised.value.error_code == "HANDLER_ERROR"


async def test_a_primitive_error_reaches_the_hook_as_a_builtin(host) -> None:
    async def failing(value: Any = None) -> Any:
        raise ComponentNotInVersionError(
            "worker", "instance-b", "worker is not a component of target"
        )

    recorder = await _run(
        host,
        "    try:\n"
        "        await probe()\n"
        "    except LookupError as err:\n"
        "        print('caught', err)\n",
        probe=failing,
    )

    assert recorder.outputs[-1][1] == "caught worker is not a component of target\n"


async def test_an_endless_loop_exceeds_a_limit(host) -> None:
    with pytest.raises(ActionLimitExceededError) as raised:
        await _run(host, "    while True:\n        pass\n")

    assert raised.value.error_code == "ACTION_LIMIT_EXCEEDED"


async def test_memory_use_exceeds_a_limit(host) -> None:
    with pytest.raises(ActionLimitExceededError):
        await _run(
            host, "    data = []\n    while True:\n        data.append('x' * 100000)\n"
        )


@pytest.mark.parametrize(
    "body",
    [
        "    import socket\n",
        "    import subprocess\n",
        "    open('/etc/passwd')\n",
        "    import os\n    print(os.environ)\n",
    ],
    ids=["socket", "subprocess", "open", "environ"],
)
async def test_access_outside_the_sandbox_is_refused(host, body: str) -> None:
    with pytest.raises(ActionRefusedError) as raised:
        await _run(host, body)

    assert raised.value.error_code == "ACTION_REFUSED"


async def test_a_missing_function_fails_the_hook(host) -> None:
    recorder = Recorder()
    with pytest.raises(ActionFailedError, match="defines no function 'absent'"):
        await host.run_hook(
            HookRun(
                action_name="test-action",
                function="absent",
                source=HEADER + "async def hook(context):\n    pass\n",
                context=make_context("1.0.0", uuid4()),
                output=HookOutput(recorder, uuid4()),
                primitives={"probe": _probe},
            )
        )


def test_builtin_error_mapping() -> None:
    def keep(text: str) -> str:
        return text

    assert (
        type(builtin_error(ComponentNotInVersionError("x", "i", "x"), keep))
        is LookupError
    )
    assert type(builtin_error(ComponentProfileNotReadyError("x"), keep)) is TimeoutError
    assert type(builtin_error(ValueError("x"), keep)) is ValueError
    mapped = builtin_error(
        KeyError("secret-value"), lambda t: t.replace("secret-value", "***")
    )
    assert "secret-value" not in str(mapped)
