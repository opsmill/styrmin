"""Provides the task services."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from styrmin_backend.domain.models import (
    DeploymentState,
    InstanceStatus,
    StepParent,
    Task,
    TaskStatus,
)
from styrmin_backend.services.exceptions import (
    DeploymentNotFoundError,
    TaskNotFoundError,
    UnknownTaskStateError,
)
from styrmin_backend.services.reservations import end_holder
from styrmin_backend.services.steps.recorder import fail_open_flow_steps
from styrmin_backend.services.unit_of_work import UnitOfWork

#: The error of the steps a failed run left open, when it has no message.
RUN_FAILED_MESSAGE = "The run failed"
#: The message of a task whose run was cancelled.
RUN_CANCELLED_MESSAGE = "The run was cancelled"
#: The task statuses after which a task changes nothing more.
TERMINAL_TASK_STATUSES = frozenset({TaskStatus.SUCCESS, TaskStatus.FAILED})


async def get_task(task_id: UUID, uow: UnitOfWork) -> Task:
    """Get a task by its id."""
    async with uow:
        task = await uow.tasks.find(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task with id {task_id} not found.")

        return task


async def get_tasks(uow: UnitOfWork) -> list[Task]:
    """Get all tasks."""
    async with uow:
        tasks = await uow.tasks.all()
        return list(tasks)


async def get_tasks_by_deployment(deployment_id: UUID, uow: UnitOfWork) -> list[Task]:
    """Get all tasks for a deployment, ordered newest-first."""
    async with uow:
        tasks = await uow.tasks.find_by_deployment(deployment_id)
        return list(tasks)


async def update_task_state(
    task_id: UUID,
    state_name: str,
    state_message: str | None,
    uow: UnitOfWork,
) -> None:
    """Update the state of a task."""
    async with uow:
        task = await uow.tasks.find(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task with id {task_id} not found.")

        deployment = await uow.deployments.find(task.deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Deployment with id {task.deployment_id} not found."
            )

        target_task_state = None
        target_deployment_state = None
        target_instance_state = None
        # Map the state name to the task and instance states
        match state_name.upper():
            case "RUNNING":
                target_task_state = TaskStatus.RUNNING
                target_deployment_state = DeploymentState.PENDING
                target_instance_state = InstanceStatus.PENDING
            case "COMPLETED":
                target_task_state = TaskStatus.SUCCESS
                # Don't set deployment to RUNNING here — the CRD status
                # reporter will update it when the CRD reaches Ready.
                target_deployment_state = None
                target_instance_state = InstanceStatus.RUNNING
            case "FAILED" | "CRASHED":
                target_task_state = TaskStatus.FAILED
                target_deployment_state = DeploymentState.FAILED
                target_instance_state = InstanceStatus.FAILED
            case "CANCELLED" | "CANCELLING":
                # There is no cancelled task status, so a cancelled run ends
                # the task as a failed one does.
                target_task_state = TaskStatus.FAILED
                target_deployment_state = DeploymentState.FAILED
                target_instance_state = InstanceStatus.FAILED
                state_message = state_message or RUN_CANCELLED_MESSAGE
            case _:
                raise UnknownTaskStateError(f"Unknown task state: {state_name}")

        task.status = target_task_state
        if target_deployment_state is not None:
            deployment.status = target_deployment_state
        if deployment.active_instance is not None:
            deployment.active_instance.status = target_instance_state
        task.message = state_message
        if target_task_state is TaskStatus.FAILED:
            # The run that owned the open steps can no longer end them.
            await fail_open_flow_steps(
                StepParent.of_task(task.id),
                state_message or RUN_FAILED_MESSAGE,
                datetime.now(UTC),
                uow=uow,
            )

        await uow.tasks.save(task)
        await uow.deployments.save(deployment)
        if target_task_state in TERMINAL_TASK_STATUSES:
            # The reservation is released once no operation on the deployment
            # still runs.
            await end_holder(
                StepParent.of_task(task.id),
                uow,
                deployment_id=task.deployment_id,
            )
        await uow.commit()
