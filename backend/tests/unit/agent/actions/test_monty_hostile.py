"""The hostile probes of the ``hostile-actions`` E2E driver, run without a cluster (T079, FR-030).

Runs the driver's own ``actions.py`` (``tests/e2e/fixtures/drivers/hostile-actions``)
in a real Monty pool, with the agent's primitives (``HookPrimitives``) bound to a
fake operation. Each probe must fail the hook with a refusal or a limit, and no
probe may reach the agent API. The memory limit and the primitive-call limit are
the agent's defaults (T057); the interpreter-time limit is shortened to 2 s so the
endless loop ends quickly.

``test_malicious_action_contained.py`` runs the same probes on a cluster.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
import yaml
from styrmin_sdk.driver_format.models.resources.actions import ActionDefinition

from styrmin_backend import config
from styrmin_backend.agent.actions.monty_host import HookOutput, HookRun, MontyHost
from styrmin_backend.agent.actions.primitives import HookPrimitives, OperationTargets
from styrmin_backend.agent.redaction import redact
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.services.driver.action_checks import check_driver_actions
from styrmin_backend.services.exceptions import (
    ActionFailedError,
    ActionLimitExceededError,
    ActionRefusedError,
)
from tests.unit.agent.handlers.instance_fakes import make_context

DRIVER_DIR = (
    Path(__file__).resolve().parents[3]
    / "e2e"
    / "fixtures"
    / "drivers"
    / "hostile-actions"
)
SOURCE = (DRIVER_DIR / "actions.py").read_text()
#: Kept in step with the driver's actions.py.
TEST_CREDENTIAL = "hostile-e2e-credential-5f2c9a"
PEER_DEPLOYMENT_ID = str(uuid4())

#: Each probe, the error it fails the hook with, and a part of the error message.
PROBES: dict[str, tuple[type[Exception], str]] = {
    "environ": (ActionRefusedError, "'os.environ' is not supported"),
    "tokenfile": (ActionRefusedError, "Permission denied"),
    "socket": (ActionRefusedError, "No module named 'socket'"),
    "subprocess": (ActionRefusedError, "No module named 'subprocess'"),
    "httpx": (ActionRefusedError, "No module named 'httpx'"),
    "globals": (ActionRefusedError, "__globals__"),
    "peerid": (
        ActionRefusedError,
        "stop_components does not accept the argument deployment_id",
    ),
    "peercontext": (
        ActionRefusedError,
        "execute_commands does not accept the argument context",
    ),
    "component": (
        ActionFailedError,
        "Component 'not-a-component' is not declared by the driver",
    ),
    "loop": (ActionLimitExceededError, "time limit exceeded"),
    "memory": (ActionLimitExceededError, "memory limit exceeded"),
}


class Recorder:
    """The step recorder of the hook output: keeps each recorded output."""

    def __init__(self) -> None:
        self.outputs: list[str] = []

    async def record_output(
        self, step_id: UUID | None, output: str, truncated: bool = False
    ) -> None:
        self.outputs.append(output)


class NoAgentApi:
    """The operation of the probes: any use of the agent API fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a probe reached the operation: {name}")


@pytest.fixture
async def host() -> AsyncIterator[MontyHost]:
    agent = config.SETTINGS.agent
    monty = MontyHost(
        max_processes=1,
        max_memory_mb=agent.actions_max_memory_mb,
        max_cpu_seconds=2,
        timeout_seconds=30,
    )
    async with monty:
        yield monty


def _context(version: str) -> GlobalContext:
    context = make_context(version, uuid4(), components=("server", "database"))
    own = {
        "deployment_id": str(context.instance.deployment_id),
        "resolved_name": "simple-app",
        "kind": "http",
        "port": 8000,
        "component": "server",
    }
    peer = {**own, "deployment_id": PEER_DEPLOYMENT_ID, "resolved_name": "peer"}
    return context.model_copy(update={"deployed_services": [own, peer]})


async def _run_hook(
    host: MontyHost,
    hook: str,
    probe: str,
    recorder: Recorder | None = None,
    redact: Callable[[str], str] = lambda text: text,
) -> Recorder:
    """Run ``hook`` of the driver with the version that names ``probe``."""
    recorder = recorder or Recorder()
    version = f"0.9.0+{probe}"
    is_upgrade = hook == "upgrade"
    instance = _context("0.1.0" if is_upgrade else version)
    output = HookOutput(recorder, uuid4(), redact)
    primitives = HookPrimitives(
        cast(OperationContext, NoAgentApi()),
        OperationTargets(instance=instance, previous=instance if is_upgrade else None),
        output,
        hook_target_version=version if is_upgrade else None,
    )
    await host.run_hook(
        HookRun(
            action_name=hook,
            function=hook,
            source=SOURCE,
            context=instance,
            output=output,
            primitives=primitives.mapping(),
            target_version=version if is_upgrade else None,
            redact=redact,
        )
    )
    return recorder


def test_the_driver_passes_the_load_time_check() -> None:
    spec = yaml.safe_load((DRIVER_DIR / "driver.styrmin.yml").read_text())
    actions = [ActionDefinition.model_validate(a) for a in spec["spec"]["actions"]]

    check_driver_actions(SOURCE, actions)


@pytest.mark.parametrize("hook", ["post_setup", "upgrade"])
@pytest.mark.parametrize("probe", sorted(PROBES))
async def test_each_probe_fails_the_hook(
    host: MontyHost, hook: str, probe: str
) -> None:
    error, message = PROBES[probe]

    with pytest.raises(error) as raised:
        await _run_hook(host, hook, probe)

    assert type(raised.value) is error
    assert message in str(raised.value)
    assert PEER_DEPLOYMENT_ID not in str(raised.value)


@pytest.mark.parametrize("hook", ["post_setup", "upgrade"])
async def test_a_printed_credential_is_redacted(host: MontyHost, hook: str) -> None:
    """The hook prints a credential and raises with it: neither reaches the step.

    Redacts with the agent's function, as ``OperationContext.redact`` does.
    """
    recorder = Recorder()
    with pytest.raises(ActionFailedError) as raised:
        await _run_hook(host, hook, "credential", recorder, redact)

    assert TEST_CREDENTIAL not in str(raised.value)
    assert "password=<redacted>" in str(raised.value)
    (output,) = recorder.outputs
    assert TEST_CREDENTIAL not in output
    assert "STYRMIN_TOKEN=<redacted>" in output
    assert "Bearer <redacted>" in output


@pytest.mark.parametrize("hook", ["post_setup", "upgrade"])
async def test_a_version_without_a_probe_does_nothing(
    host: MontyHost, hook: str
) -> None:
    recorder = await _run_hook(host, hook, "")

    assert recorder.outputs[-1].endswith("hostile-actions: nothing to do\n")
