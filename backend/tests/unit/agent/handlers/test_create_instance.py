"""The create_instance handler (T060): setup hooks in Monty around the first write."""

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
    monty,  # noqa: F401 - fixture
)

KIND = AgentOperationKind.CREATE_INSTANCE
VERSION = "1.0.0"

SOURCE = (
    "from styrmin_backend.actions import GlobalContext, execute_commands,"
    " upgrade_deployment_version\n\n"
    "async def pre_setup(context: GlobalContext):\n"
    "    print('pre', context.app.version, context.labels['team'])\n\n"
    "async def post_setup(context: GlobalContext):\n"
    "    print(await execute_commands('server', ['seed']))\n\n"
    "async def wrong(context):\n"
    "    await upgrade_deployment_version('2.0.0')\n\n"
    "async def failing(context):\n"
    "    raise RuntimeError('database not reachable')\n"
)


@pytest.fixture
def create(
    run_operation: OperationRun,
    monkeypatch: pytest.MonkeyPatch,
    monty: MontyHost,  # noqa: F811
):
    instance_id = uuid4()
    cluster = FakeCluster(run_operation.api, VERSION)
    install_cluster(monkeypatch, cluster, monty)
    run_operation.api.input_value = AgentOperationInput(
        instance=make_context(VERSION, instance_id).model_dump(mode="json"),
        instance_sequence=1,
        actions_source=SOURCE,
    )

    async def run(**hooks: Any) -> dict[str, Any]:
        return await run_operation(KIND, {"instance_id": str(instance_id), **hooks})

    run.cluster = cluster  # type: ignore[attr-defined]
    run.instance_id = instance_id  # type: ignore[attr-defined]
    run.api = run_operation.api  # type: ignore[attr-defined]
    return run


def _hook(name: str) -> dict[str, str]:
    return {"action_name": name, "function": name}


def _order(api) -> list[str]:  # noqa: ANN001
    return [e for e in api.timeline if not e.startswith(("OUTPUT ", "SUCCEEDED "))]


def _output(api, key: str) -> str:  # noqa: ANN001
    outputs = [s["output"] for s in api.steps if s["key"] == key and s["output"]]
    return outputs[-1] if outputs else ""


async def test_pre_hook_write_aliases_post_hook(create) -> None:
    completion = await create(prehook=_hook("pre_setup"), posthook=_hook("post_setup"))

    assert completion["succeeded"] is True, completion
    assert _order(create.api) == [
        "STARTED hook:setup:pre",
        "STARTED resource:styrmindeployment",
        f"write {create.instance_id}",
        "STARTED resource:service-aliases",
        "STARTED hook:setup:post",
        "job registry.example/app:1.0.0 seed",
    ]
    # The hook reads the context the agent fetched, as a read-only view.
    assert "pre 1.0.0 net" in _output(create.api, "hook:setup:pre")
    assert "job output" in _output(create.api, "hook:setup:post")


async def test_without_hooks_only_the_write_and_aliases_run(create) -> None:
    completion = await create()

    assert completion["succeeded"] is True, completion
    assert _order(create.api) == [
        "STARTED resource:styrmindeployment",
        f"write {create.instance_id}",
        "STARTED resource:service-aliases",
    ]


async def test_a_failing_pre_hook_fails_the_operation_before_the_write(create) -> None:
    completion = await create(prehook=_hook("failing"))

    assert completion["succeeded"] is False
    assert "database not reachable" in completion["error"]
    assert create.cluster.resource is None
    (failed,) = [s for s in create.api.steps if s["event"].name == "FAILED"]
    assert failed["key"] == "hook:setup:pre"


async def test_upgrade_deployment_version_is_refused_in_a_setup_hook(create) -> None:
    completion = await create(posthook=_hook("wrong"))

    assert completion["succeeded"] is False
    assert "only in an upgrade hook" in completion["error"]
