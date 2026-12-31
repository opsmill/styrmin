"""The agent's process loads no server code (specs/035-stafett-orchestration, D3).

The agent and the server share the module that declares the tasks. The body of
each task imports what it executes, so the agent must never load the database
models, the API or the workflows, and no process loads Prefect.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

#: What ``styrmin agent start`` imports: the command, the entrypoint, and the
#: handlers and the action sandbox that the worker imports when it starts.
AGENT_MODULES = (
    "styrmin_backend.cli.agent",
    "styrmin_backend.entrypoint.combined",
    "styrmin_backend.agent.handlers",
    "styrmin_backend.agent.actions.monty_host",
)
SERVER_CODE = (
    "sqlmodel",
    "strawberry",
    "styrmin_backend.api",
    "styrmin_backend.db.models",
    "styrmin_backend.orchestration.server",
    "styrmin_backend.repository",
    "styrmin_backend.workflows.reconcile",
)

_PROBE = """
import importlib, json, sys
for name in sys.argv[1:]:
    importlib.import_module(name)
print(json.dumps(sorted(sys.modules)))
"""


def _loaded(*modules: str) -> set[str]:
    completed = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", _PROBE, *modules],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(json.loads(completed.stdout.strip().splitlines()[-1]))


def test_the_agent_loads_no_server_code() -> None:
    loaded = _loaded(*AGENT_MODULES)

    assert loaded.isdisjoint(SERVER_CODE)
    assert "prefect" not in loaded


def test_the_server_loads_no_prefect_and_no_agent_handler() -> None:
    loaded = _loaded("styrmin_backend.server.app")

    assert "prefect" not in loaded
    assert "styrmin_backend.agent.handlers" not in loaded
    # The check above would pass if the probe did not see the server's modules.
    # The workflows are imported when a run starts.
    assert loaded.issuperset(set(SERVER_CODE) - {"styrmin_backend.workflows.reconcile"})


@pytest.mark.parametrize("module", ["styrmin_backend.orchestration.tasks"])
def test_the_task_declarations_load_neither_side(module: str) -> None:
    loaded = _loaded(module)

    assert loaded.isdisjoint({*SERVER_CODE, "styrmin_backend.agent.handlers"})
