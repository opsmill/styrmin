"""The workflows of a task: ``apply_state`` and ``run_job``.

The server executes them. Each hands the work on the cluster to the agent as an
agent operation, waits for it, and writes the result on the task.

The server executes a workflow again when the process that ran it stopped. The
workflow then plans again, finds the agent operation that it already started,
and waits for that one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import UUID

from styrmin_backend.agent.steps.reporter import format_exception
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.db.models import ApplicationInstance as ApplicationInstanceModel
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RunJobCommandArguments,
)
from styrmin_backend.domain.models import Instance as InstanceEntity
from styrmin_backend.domain.models import InstanceStatus as InstanceStatusEntity
from styrmin_backend.domain.models import StepParent, TaskStatus
from styrmin_backend.orchestration.dispatch import run_agent_operation
from styrmin_backend.orchestration.run_context import get_run_logger
from styrmin_backend.services.driver.exceptions import ActionSourceMissingError
from styrmin_backend.services.reconciliation.diffs.comparison import Comparator
from styrmin_backend.services.reconciliation.remediation import (
    Remediation,
    Remediator,
)
from styrmin_backend.services.steps.internal_flows import (
    end_step,
    fail_open_steps,
    open_task_step,
)
from styrmin_backend.services.tasks import TERMINAL_TASK_STATUSES, update_task_state
from styrmin_backend.services.unit_of_work import get_unit_of_work


async def _write_state(task_id: UUID, state: str, message: str | None = None) -> None:
    async with get_unit_of_work() as uow:
        await update_task_state(
            task_id=task_id, state_name=state, state_message=message, uow=uow
        )


async def _run_task(task_id: UUID, body: Callable[[], Awaitable[str | None]]) -> None:
    """Execute the body of a task and write the task's states.

    A cancelled run writes nothing here: the settle task ends the task once the
    agent stopped (:mod:`styrmin_backend.orchestration.settle`).
    """
    async with get_unit_of_work() as uow:
        task = await uow.tasks.find(task_id)
    if task is None or task.status in TERMINAL_TASK_STATUSES:
        get_run_logger().info("Task %s does not exist or already ended", task_id)
        return
    if task.status is not TaskStatus.RUNNING:
        await _write_state(task_id, "RUNNING")
    try:
        message = await body()
    except Exception as exc:
        # A failed agent operation cannot end the step it was running.
        await fail_open_steps(StepParent.of_task(task_id), str(exc))
        await _write_state(task_id, "FAILED", format_exception(exc))
        raise
    await _write_state(task_id, "COMPLETED", message)


async def apply_state_workflow(
    *,
    task_id: UUID,
    deployment_id: UUID,
    new_instance_id: UUID,
    current_instance_id: UUID | None,
) -> None:
    """Reconcile a deployment to its declared state.

    The workflow loads the deployment and both instances from the database,
    builds the diff and generates the remediation when it runs, not in the
    request, so writes between the request and the run do not produce a stale
    plan (#237).

    When planning finds a declared action that cannot run
    (``ActionSourceMissingError``), the plan step succeeds and the step of that
    hook and mode fails with the error.
    """

    async def body() -> str:
        remediation = await _plan(
            task_id=task_id,
            deployment_id=deployment_id,
            new_instance_id=new_instance_id,
            current_instance_id=current_instance_id,
        )
        if remediation is None:
            return "Nothing to apply"
        # Applied after the unit of work closes, so its connection is not held
        # while the agent operation runs.
        return await remediation.apply(task_id=task_id)

    await _run_task(task_id, body)


async def run_job_workflow(
    *,
    task_id: UUID,
    deployment_id: UUID,
    namespace: str,
    commands: list[str],
    image: str,
    env_names: list[str],
    runtime_class: str | None,
) -> None:
    """Run the job's command as a ``run_job_command`` agent operation and wait for it.

    The run holds only the names of the environment variables. The agent reads
    the values under its lease (critique E2).
    """

    async def body() -> None:
        await run_agent_operation(
            AgentOperationKind.RUN_JOB_COMMAND,
            RunJobCommandArguments(
                task_id=task_id,
                namespace=namespace,
                image=image,
                commands=commands,
                runtime_class=runtime_class or None,
                env_names=env_names,
            ),
            parent=StepParent.of_task(task_id),
        )

    await _run_task(task_id, body)


@asynccontextmanager
async def _plan_step(task_id: UUID) -> AsyncIterator[None]:
    """The plan step of the task, ended with the outcome of the block."""
    step_id = await open_task_step(task_id, steps.PLAN)
    try:
        yield
    except ActionSourceMissingError as exc:
        # Spec 029 (FR-005, research R-008): planning completed and found a
        # hook that cannot run, so the error goes on that hook's step.
        await end_step(step_id)
        hook_step_id = await open_task_step(
            task_id, steps.hook_step(exc.hook, exc.mode)
        )
        await end_step(hook_step_id, error=format_exception(exc))
        raise
    except Exception as exc:
        await end_step(step_id, error=format_exception(exc))
        raise
    await end_step(step_id)


async def _plan(
    *,
    task_id: UUID,
    deployment_id: UUID,
    new_instance_id: UUID,
    current_instance_id: UUID | None,
) -> Remediation | None:
    """Build the remediation, or ``None`` when there is nothing to apply."""
    async with _plan_step(task_id), get_unit_of_work() as uow:
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            return None

        new_instance_model = await uow.application_instances.get(id=new_instance_id)
        assert new_instance_model is not None, (
            f"new_instance {new_instance_id} not found"
        )
        new_instance = _build_instance_entity(new_instance_model)
        assert new_instance is not None

        current_instance = None
        if current_instance_id is not None:
            current_instance_model = await uow.application_instances.get(
                id=current_instance_id
            )
            current_instance = _build_instance_entity(current_instance_model)

        diff_report = Comparator(
            current_instance=current_instance, new_instance=new_instance
        ).compare()
        get_run_logger().info("Diff report: %s", diff_report)
        return await Remediator(uow=uow).generate_remediation(diff_report=diff_report)


# ─── Helpers ─────────────────────────────────────────────────────────


def _build_instance_entity(
    model: ApplicationInstanceModel | None,
) -> InstanceEntity | None:
    """Convert a DB ApplicationInstance row to a domain Instance entity.

    Returns None when *model* is None so callers can pass optional
    ``current_instance`` rows without a separate null-check.
    """
    if model is None:
        return None
    return InstanceEntity(
        id=model.id,
        name=model.name,
        application_version=model.application_version,
        status=InstanceStatusEntity(model.status.value),
        context=GlobalContext.model_validate(model.context),
        application_driver_version_id=model.application_driver_version_id,
        deployment_id=model.deployment_id,
        sequence=model.sequence,
    )
