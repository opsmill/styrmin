"""An operation never waits for an interpreter process while it uses a slot of the agent.

Operations that wait for a process would use every slot, and the child operations that the
running hooks wait for could not start. No operation would end.
"""

from __future__ import annotations

from pathlib import Path

from styrmin_backend.agent import handlers
from styrmin_backend.agent.actions.monty_host import MontyHost
from styrmin_backend.domain.agent_operations import (
    HOOK_OPERATION_KINDS,
    AgentOperationKind,
)
from styrmin_backend.orchestration.tasks import tasks


def test_the_agent_has_a_process_for_each_hook_operation_that_can_be_unfinished() -> (
    None
):
    limits = [
        tasks.tasks[kind.value].options.concurrency for kind in HOOK_OPERATION_KINDS
    ]

    assert all(limits), "a kind that runs hooks has no concurrency limit"
    assert MontyHost.from_settings().max_processes >= sum(
        limit for limit in limits if limit
    )


def test_each_handler_that_runs_hooks_has_a_kind_with_a_limit() -> None:
    folder = Path(handlers.__file__).parent
    with_hooks = {
        kind
        for kind in AgentOperationKind
        if (handler := folder / f"{kind.value}.py").exists()
        and "run_hook_step(" in handler.read_text()
    }

    assert with_hooks == set(HOOK_OPERATION_KINDS)
