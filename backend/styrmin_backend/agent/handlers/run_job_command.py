"""Handler of ``run_job_command``: run a ``runJob`` task's command as a Kubernetes Job.

Replaces the Prefect flow ``run_job_command``. The operation's arguments hold
the names of the environment variables only; the handler reads their values
with ``agentOperationCredentials`` under its lease (critique E2), so the values
are redacted from every step and error of the operation (FR-019).

The Job is named ``job-run-<task_id>`` and labelled ``styrmin.io/task-id``. A
second run of the same task finds the Job and fails instead of running the
command again (FR-027).
"""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import Any

from kubernetes_asyncio.client.api_client import ApiException

from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.loop import register_handler
from styrmin_backend.agent.service.kubernetes.exceptions import JobFailedError
from styrmin_backend.agent.service.kubernetes.primitives import run_kubernetes_job
from styrmin_backend.agent.tasks.orchestration import (
    _build_job_manifest,
    job_run_name,
)
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    NoResult,
    RunJobCommandArguments,
)
from styrmin_backend.services.exceptions import (
    AgentCredentialsUnavailableError,
    JobRunAlreadyExistsError,
)

logger = logging.getLogger(__name__)


async def job_environment(
    context: OperationContext, arguments: RunJobCommandArguments
) -> list[dict[str, Any]]:
    """The Job's environment, read from ``agentOperationCredentials``.

    The names must be the ones the operation's arguments list, so the values
    cannot come from anywhere but the credentials of this operation.
    """
    if not arguments.env_names:
        return []
    env = (await context.credentials()).env or []
    names = sorted(str(item.get("name")) for item in env)
    if names != sorted(arguments.env_names):
        raise AgentCredentialsUnavailableError(
            f"The environment of task {arguments.task_id} does not match the "
            f"variables of the operation: expected {sorted(arguments.env_names)}, "
            f"got {names}"
        )
    return env


@register_handler(AgentOperationKind.RUN_JOB_COMMAND)
async def run_job_command(context: OperationContext) -> NoResult:
    """Run the command as the Job ``job-run-<task_id>`` and record the ``command`` step."""
    arguments = context.arguments
    assert isinstance(arguments, RunJobCommandArguments)
    reporter = context.reporter
    async with reporter.step(*steps.COMMAND) as step:
        manifest = _build_job_manifest(
            task_id=arguments.task_id,
            runtime_class=arguments.runtime_class,
            env=await job_environment(context, arguments),
            namespace=arguments.namespace,
            commands=arguments.commands,
            image=arguments.image,
            fixed_name=True,
        )
        try:
            await run_kubernetes_job(manifest=manifest, namespace=arguments.namespace)
        except ApiException as exc:
            if exc.status != HTTPStatus.CONFLICT:
                raise
            raise JobRunAlreadyExistsError(
                f"Job {arguments.namespace}/{job_run_name(arguments.task_id)} "
                "already exists: the command of this task was started before. "
                "Styrmin does not run it a second time."
            ) from None
        except JobFailedError as exc:
            if exc.output is not None:
                await reporter.record_output(step.id, exc.output, exc.truncated)
            raise
    return NoResult()
