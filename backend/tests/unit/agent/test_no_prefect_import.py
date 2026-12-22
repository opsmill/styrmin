"""The agent's process imports no Prefect code (specs/agent-without-prefect T091, FR-001).

The check runs in a new interpreter: the test session imports Prefect through
the server code and the fixtures, so ``sys.modules`` of this process says
nothing about the agent.
"""

from __future__ import annotations

import json
import subprocess
import sys

#: What ``styrmin agent start`` imports: the entrypoint, the CLI command, and the
#: handlers and the action sandbox that the operation loop imports when it starts.
AGENT_MODULES = (
    "styrmin_backend.cli.agent",
    "styrmin_backend.entrypoint.combined",
    "styrmin_backend.agent.handlers",
    "styrmin_backend.agent.actions.monty_host",
)

_PROBE = """
import importlib
import json
import sys

for name in sys.argv[1:]:
    importlib.import_module(name)
print(json.dumps(sorted(
    name for name in sys.modules
    if name == "prefect" or name.startswith(("prefect.", "prefect_"))
)))
"""


def _prefect_modules_after_import(*modules: str) -> list[str]:
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, *modules],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_the_agent_entrypoint_imports_no_prefect_module() -> None:
    assert _prefect_modules_after_import(*AGENT_MODULES) == []


def test_the_probe_finds_a_prefect_import() -> None:
    """The check would fail if the agent imported Prefect: the task-worker's flows do."""
    found = _prefect_modules_after_import("styrmin_backend.agent.tasks.orchestration")
    assert "prefect" in found
