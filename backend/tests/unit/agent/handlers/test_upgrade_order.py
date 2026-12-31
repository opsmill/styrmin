"""The order of the steps of an upgrade on the agent (T051, research R8, critique E3).

With an ``upgrade``/``core`` hook: the pre hook, the core hook, the write of
the target instance only when no call applied it yet, the service aliases and
the post hook. The core hook may stop components before or after it calls
``upgrade_deployment_version``. Without a core hook the order is the one of an
update: the write, the pre hook, the aliases and the post hook.

The hooks run in a real Monty pool; the cluster is the fake of ``instance_fakes``.
Each test reads the order from the fake agent API's ``timeline``.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from styrmin_backend.agent.actions.monty_host import MontyHost
from styrmin_backend.agent.runtime.client import AgentOperationInput
from styrmin_backend.domain.agent_operations import AgentOperationKind

from .conftest import OperationRun
from .instance_fakes import (
    FakeCluster,
    install_cluster,
    make_context,
    make_profile,
    monty,  # noqa: F401 - fixture
)

KIND = AgentOperationKind.UPGRADE_INSTANCE
PREVIOUS_VERSION = "1.0.0"
TARGET_VERSION = "2.0.0"

HEADER = (
    "from styrmin_backend.actions import (\n"
    "    GlobalContext, execute_commands, get_component_labels, start_components,\n"
    "    stop_components, upgrade_deployment_version,\n"
    ")\n\n"
)

PRE = "async def pre_upgrade(context, target_version):\n    print('pre')\n\n"
POST = "async def post_upgrade(context, target_version):\n    print('post')\n\n"
STOP_THEN_UPGRADE = (
    "async def upgrade(context: GlobalContext, target_version: str):\n"
    "    await stop_components(['server'])\n"
    "    await upgrade_deployment_version(target_version)\n"
    "    labels = await get_component_labels('server', 'target')\n"
    "    print('target', labels['instance'])\n"
    "    previous = await get_component_labels('server', 'previous')\n"
    "    print('previous', previous['instance'])\n"
    "    await execute_commands('server', ['migrate'])\n\n"
)
UPGRADE_THEN_STOP = (
    "async def upgrade(context: GlobalContext, target_version: str):\n"
    "    await upgrade_deployment_version(target_version)\n"
    "    labels = await get_component_labels('server', 'target')\n"
    "    print('target', labels['instance'])\n"
    "    await stop_components(['server'])\n"
    "    await start_components(['server'])\n\n"
)
NO_UPGRADE_CALL = (
    "async def upgrade(context: GlobalContext, target_version: str):\n"
    "    await execute_commands('server', ['backup'], 'previous')\n\n"
)


def _hook(name: str) -> dict[str, str]:
    return {"action_name": name, "function": name}


class Upgrade:
    """One upgrade from instance ``previous_id`` to ``target_id``."""

    def __init__(
        self,
        run: OperationRun,
        monkeypatch: pytest.MonkeyPatch,
        host: MontyHost,
        *,
        source: str,
        previous_profile: bool = True,
    ) -> None:
        self.run = run
        self.api = run.api
        self.previous_id = uuid4()
        self.target_id = uuid4()
        self.cluster = FakeCluster(self.api, TARGET_VERSION)
        self.cluster.holds(self.previous_id, PREVIOUS_VERSION, sequence=6)
        if previous_profile:
            self.cluster.profiles[str(self.previous_id)] = make_profile(
                self.previous_id, PREVIOUS_VERSION
            )
        install_cluster(monkeypatch, self.cluster, host)
        self.api.input_value = AgentOperationInput(
            instance=make_context(TARGET_VERSION, self.target_id).model_dump(
                mode="json"
            ),
            instance_sequence=7,
            previous_instance=make_context(
                PREVIOUS_VERSION, self.previous_id
            ).model_dump(mode="json"),
            actions_source=HEADER + source,
        )

    async def __call__(self, **hooks: Any) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "instance_id": str(self.target_id),
            "previous_instance_id": str(self.previous_id),
            "target_version": TARGET_VERSION,
            **hooks,
        }
        return await self.run(KIND, arguments)

    def order(self) -> list[str]:
        """The timeline without the output and end events of the steps."""
        return [
            entry
            for entry in self.api.timeline
            if not entry.startswith(("OUTPUT ", "SUCCEEDED "))
        ]

    def output(self, key: str) -> str:
        """The last output recorded on step ``key``."""
        outputs = [
            step["output"]
            for step in self.api.steps
            if step["key"] == key and step["output"] is not None
        ]
        return outputs[-1] if outputs else ""

    def child(self, index: int = 0) -> str:
        return self.cluster.child_instances[index]


@pytest.fixture
def upgrade(
    run_operation: OperationRun,
    monkeypatch: pytest.MonkeyPatch,
    monty: MontyHost,  # noqa: F811
):
    def make(**kwargs: Any) -> Upgrade:
        return Upgrade(run_operation, monkeypatch, monty, **kwargs)

    return make


def _no_errors(completion: dict[str, Any]) -> None:
    assert completion["succeeded"] is True, completion


# --- Without a core hook: the order of an update ---------------------------


async def test_without_a_core_hook_the_target_is_written_before_the_pre_hook(
    upgrade,
) -> None:
    run: Upgrade = upgrade(source=PRE + POST)

    completion = await run(prehook=_hook("pre_upgrade"), posthook=_hook("post_upgrade"))

    _no_errors(completion)
    assert run.order() == [
        "STARTED resource:styrmindeployment",
        f"write {run.target_id}",
        "STARTED hook:upgrade:pre",
        "STARTED resource:service-aliases",
        "STARTED hook:upgrade:post",
    ]
    assert run.cluster.status_resets == [run.cluster.resource["metadata"]["name"]]
    assert "pre" in run.output("hook:upgrade:pre")
    assert "post" in run.output("hook:upgrade:post")


# --- With a core hook ------------------------------------------------------


async def test_stop_then_upgrade_does_not_write_the_target_again(upgrade) -> None:
    """The child task that stops components applied the target version already."""
    run: Upgrade = upgrade(source=PRE + STOP_THEN_UPGRADE + POST)

    completion = await run(
        prehook=_hook("pre_upgrade"),
        corehook=_hook("upgrade"),
        posthook=_hook("post_upgrade"),
    )

    _no_errors(completion)
    assert run.order() == [
        "STARTED hook:upgrade:pre",
        "STARTED hook:upgrade:core",
        "child STOP_COMPONENTS",
        f"applied STOP_COMPONENTS {run.child()}",
        "child APPLY_TARGET_VERSION",
        "job registry.example/app:2.0.0 migrate",
        "STARTED hook:upgrade:post",
    ]
    # No write of the target, so no aliases: the child task wrote its own.
    assert run.cluster.resource["spec"]["instanceId"] == run.child()
    assert run.api.child_requests[0] == {
        "kind": "STOP_COMPONENTS",
        "step": "hook:upgrade:core",
        "components": ["server"],
        "target_version": None,
    }


async def test_after_stop_components_the_target_is_the_latest_applied_instance(
    upgrade,
) -> None:
    """Chunk 8 risk: ``target`` is the instance the child applied, not the requested one."""
    run: Upgrade = upgrade(source=STOP_THEN_UPGRADE)

    completion = await run(corehook=_hook("upgrade"))

    _no_errors(completion)
    output = run.output("hook:upgrade:core")
    assert f"target {run.child()}" in output
    assert f"previous {run.previous_id}" in output
    assert str(run.target_id) not in output


async def test_upgrade_then_stop_writes_the_target_once_from_the_core_hook(
    upgrade,
) -> None:
    run: Upgrade = upgrade(source=PRE + UPGRADE_THEN_STOP + POST)

    completion = await run(
        prehook=_hook("pre_upgrade"),
        corehook=_hook("upgrade"),
        posthook=_hook("post_upgrade"),
    )

    _no_errors(completion)
    assert run.order() == [
        "STARTED hook:upgrade:pre",
        "STARTED hook:upgrade:core",
        "child APPLY_TARGET_VERSION",
        "STARTED resource:styrmindeployment",
        f"write {run.target_id}",
        "child STOP_COMPONENTS",
        f"applied STOP_COMPONENTS {run.child(0)}",
        "child START_COMPONENTS",
        f"applied START_COMPONENTS {run.child(1)}",
        "STARTED resource:service-aliases",
        "STARTED hook:upgrade:post",
    ]
    # ``target`` was fixed when the core hook first selected it (FR-013).
    assert f"target {run.target_id}" in run.output("hook:upgrade:core")
    assert run.api.child_requests[0]["target_version"] == TARGET_VERSION


async def test_a_core_hook_without_upgrade_call_gets_the_target_written_after_it(
    upgrade,
) -> None:
    run: Upgrade = upgrade(source=NO_UPGRADE_CALL)

    completion = await run(corehook=_hook("upgrade"))

    _no_errors(completion)
    assert run.order() == [
        "STARTED hook:upgrade:core",
        "job registry.example/app:1.0.0 backup",
        "STARTED resource:styrmindeployment",
        f"write {run.target_id}",
        "STARTED resource:service-aliases",
    ]


# --- The previous profile --------------------------------------------------


async def test_a_missing_previous_profile_is_captured_before_any_write(
    upgrade,
) -> None:
    run: Upgrade = upgrade(source=UPGRADE_THEN_STOP, previous_profile=False)

    completion = await run(corehook=_hook("upgrade"))

    _no_errors(completion)
    assert run.order()[0] == f"capture {run.previous_id}"
    assert run.cluster.captured == [str(run.previous_id)]


async def test_a_stored_previous_profile_is_not_captured_again(upgrade) -> None:
    run: Upgrade = upgrade(source=PRE)

    completion = await run(prehook=_hook("pre_upgrade"))

    _no_errors(completion)
    assert run.cluster.captured == []
