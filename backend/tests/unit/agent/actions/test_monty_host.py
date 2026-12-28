"""The Monty host that runs driver hooks (T057, research R7).

Each test runs a small ``actions.py`` in a real Monty pool with short limits
and checks what reaches the hook step and which typed error the run raises.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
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

#: The primitives of ``styrmin_backend.actions`` (agent/actions/sandbox_actions.pyi).
_PRIMITIVE_NAMES = (
    "stop_components",
    "start_components",
    "upgrade_deployment_version",
    "execute_commands",
    "get_component_images",
    "get_component_labels",
)
#: The migration command of the Infrahub drivers' upgrade hook.
_INFRAHUB_UPGRADE_COMMAND = (
    "infrahub upgrade --help && infrahub upgrade"
    " || (infrahub db migrate && infrahub db update-core-schema)"
)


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


# ─── The bundled drivers' actions (T048) ─────────────────────────────

_EXAMPLES = Path(__file__).resolve().parents[5] / "driver" / "examples"

_STOP_START_INFRAHUB = ["server", "task-worker"]
_SLURPIT_APPLICATION = ["portal", "warehouse", "scanner", "scraper"]


def _migration(component: str, commands: list[str]) -> tuple[str, dict[str, Any]]:
    return (
        "execute_commands",
        {"component": component, "version": "target", "commands": commands},
    )


#: The primitive calls each bundled upgrade hook makes, in order, for target 0.2.0.
_UPGRADE_CALLS: dict[str, list[tuple[str, dict[str, Any]]]] = {
    driver: [
        ("stop_components", {"components": components}),
        ("upgrade_deployment_version", {"target_version": "0.2.0"}),
        *migration,
        ("start_components", {"components": components}),
    ]
    for driver, components, migration in [
        (
            "infrahub",
            _STOP_START_INFRAHUB,
            [_migration("server", ["sh", "-c", _INFRAHUB_UPGRADE_COMMAND])],
        ),
        (
            "infrahub-enterprise",
            _STOP_START_INFRAHUB,
            [_migration("server", ["sh", "-c", _INFRAHUB_UPGRADE_COMMAND])],
        ),
        ("simple-app", ["server"], [_migration("server", ["simple-app-upgrade"])]),
        ("semaphore", ["server"], []),
        ("slurpit", _SLURPIT_APPLICATION, []),
    ]
}


class PrimitiveCalls:
    """Stub primitives of ``styrmin_backend.actions`` that record each call."""

    def __init__(self, failing: str | None = None, message: str = "") -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._failing = failing
        self._message = message

    def primitives(self) -> dict[str, Any]:
        return {name: self._stub(name) for name in _PRIMITIVE_NAMES}

    def _stub(self, name: str) -> Any:
        async def call(**kwargs: Any) -> Any:
            self.calls.append((name, kwargs))
            if name == self._failing:
                raise RuntimeError(self._message)
            if name == "execute_commands":
                return "migrated\n"
            if name == "get_component_images":
                return ["registry.example/app:0.2.0"]
            if name == "get_component_labels":
                return {"app": "test"}
            return None

        return call


async def _run_bundled(
    host: MontyHost,
    driver: str,
    function: str,
    primitives: PrimitiveCalls,
    *,
    target_version: str | None = None,
) -> Recorder:
    recorder = Recorder()
    await host.run_hook(
        HookRun(
            action_name=function,
            function=function,
            source=(_EXAMPLES / driver / "actions.py").read_text(),
            context=make_context("0.1.0", uuid4()),
            output=HookOutput(recorder, uuid4()),
            primitives=primitives.primitives(),
            target_version=target_version,
        )
    )
    return recorder


@pytest.mark.parametrize("driver", sorted(_UPGRADE_CALLS))
async def test_a_bundled_upgrade_hook_makes_the_expected_calls(
    host, driver: str
) -> None:
    primitives = PrimitiveCalls()

    recorder = await _run_bundled(
        host, driver, "upgrade", primitives, target_version="0.2.0"
    )

    assert primitives.calls == _UPGRADE_CALLS[driver]
    # The hook's print output reaches the hook step.
    (_, output, _) = recorder.outputs[-1]
    assert "0.2.0" in output
    assert "complete" in output


@pytest.mark.parametrize("driver", sorted(_UPGRADE_CALLS))
@pytest.mark.parametrize("function", ["pre_setup", "post_setup"])
async def test_a_bundled_setup_hook_prints_to_the_step(
    host, driver: str, function: str
) -> None:
    primitives = PrimitiveCalls()

    recorder = await _run_bundled(host, driver, function, primitives)

    assert primitives.calls == []
    (_, output, _) = recorder.outputs[-1]
    assert output.strip(), f"{driver} {function} printed nothing"


@pytest.mark.parametrize("driver", ["infrahub", "simple-app"])
async def test_a_failing_migration_fails_the_bundled_upgrade_with_its_message(
    host, driver: str
) -> None:
    primitives = PrimitiveCalls(
        failing="execute_commands", message="the command exited with 3"
    )

    with pytest.raises(ActionFailedError, match="the command exited with 3"):
        await _run_bundled(host, driver, "upgrade", primitives, target_version="0.2.0")

    # The components stay stopped: the hook stops at the failed migration.
    assert [name for name, _ in primitives.calls][-1] == "execute_commands"


async def test_the_previous_target_fixture_runs_previous_before_stop_and_target_after_upgrade(
    host,
) -> None:
    """The E2E fixture driver of T066 runs in Monty with the call order its test relies on."""
    primitives = PrimitiveCalls()
    recorder = Recorder()
    source = (
        Path(__file__).resolve().parents[3]
        / "e2e"
        / "fixtures"
        / "drivers"
        / "previous-target"
        / "actions.py"
    ).read_text()

    await host.run_hook(
        HookRun(
            action_name="upgrade",
            function="upgrade",
            source=source,
            context=make_context("0.1.0", uuid4()),
            output=HookOutput(recorder, uuid4()),
            primitives=primitives.primitives(),
            target_version="0.2.0",
        )
    )

    calls = [(name, kwargs.get("version")) for name, kwargs in primitives.calls]
    assert calls == [
        ("get_component_images", "previous"),
        ("execute_commands", "previous"),
        ("stop_components", None),
        ("upgrade_deployment_version", None),
        ("get_component_images", "target"),
        ("execute_commands", "target"),
        ("start_components", None),
    ]
    (_, previous_command), (_, target_command) = [
        (name, kwargs["commands"][-1])
        for name, kwargs in primitives.calls
        if name == "execute_commands"
    ]
    assert previous_command.startswith("echo PREVIOUS-TARGET-PREVIOUS image=")
    assert target_command.startswith("echo PREVIOUS-TARGET-TARGET image=")
