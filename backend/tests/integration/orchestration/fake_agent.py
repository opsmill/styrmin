"""An agent in a process of its own, whose handler does not need a Kubernetes cluster.

It runs the worker, the GraphQL client and the step reporter of the real agent.
Only the handler of ``run_job_command`` is replaced: the first command of the
Job says what it does. Each command is appended to ``FAKE_AGENT_LOG`` when it starts.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import styrmin_backend.agent.handlers  # noqa: F401 - the real handlers register first
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.worker import register_handler, run_worker
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    HookPrimitiveKind,
    NoResult,
    RunJobCommandArguments,
)
from styrmin_backend.orchestration.tasks import run_hook_primitive


@register_handler(AgentOperationKind.RUN_JOB_COMMAND)
async def run_job_command(context: OperationContext) -> NoResult:
    arguments = context.arguments
    assert isinstance(arguments, RunJobCommandArguments)
    command, *rest = arguments.commands
    async with context.reporter.step(*steps.COMMAND) as step:
        # After the step is recorded, so a test that waits for this line finds the step.
        with Path(os.environ["FAKE_AGENT_LOG"]).open("a") as log:
            log.write(f"{command} {arguments.task_id}\n")
        match command:
            case "succeed":
                pass
            case "fail-with-credentials":
                env = (await context.credentials()).env or []
                raise ValueError(f"cannot log in with {env[0]['value']}")
            case "wait-for-file":
                while not Path(rest[0]).exists():
                    await asyncio.sleep(0.05)
            case "stop-components":
                assert step.id is not None
                await context.run.run(
                    run_hook_primitive,
                    step_id=step.id,
                    kind=HookPrimitiveKind.STOP_COMPONENTS,
                    components=rest,
                    key="stop",
                )
            case _:
                raise AssertionError(f"unknown command {command}")
    return NoResult()


if __name__ == "__main__":
    asyncio.run(run_worker(asyncio.Event(), sys.argv[1]))
