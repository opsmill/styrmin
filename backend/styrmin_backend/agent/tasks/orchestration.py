"""The server-side Prefect flows of a task: ``apply_state`` and ``run_job``.

They run on the task-worker (``styrmin-work-pool``), never on the agent. Each
hands the work on the cluster to the agent as an agent operation and waits for
it. ``orchestration_callback`` reports the flow run's state to the server.
"""

from uuid import UUID

import httpx
from prefect import flow
from prefect.client.schemas.objects import FlowRun, State
from prefect.logging import get_run_logger
from prefect.states import Completed, format_exception

from styrmin_backend import config
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.db.models import ApplicationInstance as ApplicationInstanceModel
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RunJobCommandArguments,
)
from styrmin_backend.domain.models import Instance as InstanceEntity
from styrmin_backend.domain.models import InstanceStatus as InstanceStatusEntity
from styrmin_backend.domain.models import StepParent
from styrmin_backend.services.agent_operations.dispatch import run_agent_operation
from styrmin_backend.services.auth.action_token import action_api_token
from styrmin_backend.services.driver.exceptions import (
    ActionSourceMissingError,
)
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
from styrmin_backend.services.unit_of_work import get_unit_of_work
from styrmin_backend.workflows.job_env import delete_job_env, save_job_env


async def orchestration_callback(flow, flow_run: FlowRun, state: State) -> None:  # type: ignore[no-untyped-def]
    styrmin_server_url = config.SETTINGS.url.graphql

    # ``callback`` accepts only the styrmin-actions user (issue #396), so the
    # post carries a short-lived action token, revoked when it returns.
    async with action_api_token() as api_token, httpx.AsyncClient() as client:
        await client.post(
            styrmin_server_url,
            headers={"Authorization": f"Bearer {api_token}"},
            json={
                "variables": {
                    "taskId": str(flow_run.parameters["task_id"]),
                    "stateName": state.name,
                    "stateMessage": state.message,
                    "stateType": state.type,
                },
                "query": """
                    mutation Callback($taskId: UUID!, $stateName: String!, $stateMessage: String, $stateType: String!) {
                        callback(taskId: $taskId, stateName: $stateName, stateMessage: $stateMessage, stateType: $stateType) {
                            message
                            success
                        }
                    }
                """,
            },
        )


@flow(
    on_cancellation=[orchestration_callback],
    on_completion=[orchestration_callback],
    on_failure=[orchestration_callback],
    on_crashed=[orchestration_callback],
    on_running=[orchestration_callback],
)
async def apply_state(
    task_id: UUID,
    deployment_id: UUID,
    new_instance_id: UUID,
    current_instance_id: UUID | None,
) -> State | None:
    """Reconcile a deployment to its declared state.

    Post-#237 boundary: the flow loads the deployment + both instances
    fresh from the DB at run time, builds the diff, and generates the
    remediation here — not in the FastAPI request. This means a flow
    retry sees fresh state, and DB writes that landed between scheduling
    and run no longer produce a stale plan.

    When planning finds a declared action that cannot run
    (``ActionSourceMissingError``), the plan step succeeds and the step of that hook and mode fails with the
    error.
    """
    plan_step_id = await open_task_step(task_id, steps.PLAN)
    try:
        remediation = await _plan_remediation(
            deployment_id=deployment_id,
            new_instance_id=new_instance_id,
            current_instance_id=current_instance_id,
        )
    except ActionSourceMissingError as exc:
        # Spec 029 (FR-005, research R-008): planning completed and found a
        # hook that cannot run, so the error goes on that hook's step.
        await end_step(plan_step_id)
        hook_step_id = await open_task_step(
            task_id, steps.hook_step(exc.hook, exc.mode)
        )
        await end_step(hook_step_id, error=format_exception(exc))
        raise
    except Exception as exc:
        await end_step(plan_step_id, error=format_exception(exc))
        raise
    await end_step(plan_step_id)
    if isinstance(remediation, State):
        return remediation

    # Applied after the unit of work closes, so its connection is not held
    # while the agent operation runs.
    try:
        return await remediation.apply(task_id=task_id)
    except Exception as exc:
        # A failed agent operation cannot end the step it was running.
        await fail_open_steps(StepParent.of_task(task_id), str(exc))
        raise


async def _plan_remediation(
    *,
    deployment_id: UUID,
    new_instance_id: UUID,
    current_instance_id: UUID | None,
) -> Remediation | State:
    """Build the remediation, or the ``Completed`` state when there is nothing to apply."""
    async with get_unit_of_work() as uow:
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            return Completed(
                message=f"Deployment {deployment_id} not found; nothing to apply",
            )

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

        comparator = Comparator(
            current_instance=current_instance,
            new_instance=new_instance,
        )
        diff_report = comparator.compare()
        get_run_logger().info(f"Flow-side diff report: {diff_report}")

        remediator = Remediator(uow=uow)
        remediation = await remediator.generate_remediation(diff_report=diff_report)

        if remediation is None:
            return Completed(message="No remediation needed")
        return remediation


@flow(
    on_cancellation=[orchestration_callback],
    on_completion=[orchestration_callback],
    on_failure=[orchestration_callback],
    on_crashed=[orchestration_callback],
    on_running=[orchestration_callback],
)
async def run_job(
    task_id: UUID,
    runtime_class: str,
    env: list[dict],
    namespace: str,
    commands: list[str],
    image: str,
) -> None:
    """Run the job's command as a ``run_job_command`` agent operation and wait for it.

    The environment values go into the server-side Prefect Secret block
    ``styrmin-job-<task_id>-env``; the operation keeps only their names, and the
    agent reads the values under its lease (critique E2). The block is deleted
    when the operation ends.
    """
    if env:
        await save_job_env(task_id, env)
    try:
        await run_agent_operation(
            AgentOperationKind.RUN_JOB_COMMAND,
            RunJobCommandArguments(
                task_id=task_id,
                namespace=namespace,
                image=image,
                commands=commands,
                runtime_class=runtime_class or None,
                env_names=[str(item["name"]) for item in env],
            ),
            parent=StepParent.of_task(task_id),
            deployment_id=await _task_deployment_id(task_id),
        )
    except Exception as exc:
        # A crashed command Job cannot end the step it was running.
        await fail_open_steps(StepParent.of_task(task_id), str(exc))
        raise
    finally:
        if env:
            await delete_job_env(task_id)


async def _task_deployment_id(task_id: UUID) -> UUID | None:
    async with get_unit_of_work() as uow:
        task = await uow.tasks.find(task_id)
        return None if task is None else task.deployment_id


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
