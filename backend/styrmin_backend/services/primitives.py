from uuid import UUID, uuid4

from fast_depends import Depends, inject

from styrmin_backend.domain.models import (
    Task,
    TaskStatus,
    TaskType,
)
from styrmin_backend.services.exceptions import (
    DeploymentNotFoundError,
    NoInstanceError,
)
from styrmin_backend.services.reconciliation import (
    apply_state,
    generate_instance_from_deployment,
)
from styrmin_backend.services.reservations import (
    HolderKind,
    acquire_for,
    is_child_of_holder,
)
from styrmin_backend.services.steps.reads import check_starting_step
from styrmin_backend.services.unit_of_work import UnitOfWork
from styrmin_backend.orchestration.starter import (
    WorkflowStarter,
    get_workflow_starter,
)
from styrmin_backend.orchestration.tasks import Workflow


async def _reserve_unless_child(
    task_id: UUID,
    started_by_step_id: UUID | None,
    deployment_id: UUID,
    uow: UnitOfWork,
) -> None:
    """Reserve the deployment for the task, unless a hook step of the holder starts it.

    A child task runs under its parent's reservation (research R4, FR-023).
    """
    if await is_child_of_holder(started_by_step_id, deployment_id, uow):
        return
    await acquire_for(HolderKind.TASK, task_id, deployment_id, uow)


@inject(cast_result=False)  # type: ignore[arg-type]
async def run_job(
    deployment_id: UUID,
    commands: list[str],
    image: str,
    env: list[dict],
    uow: UnitOfWork,
    workflow_starter: WorkflowStarter = Depends(get_workflow_starter),
) -> Task:
    """Run a job for a deployment by its ID.

    Args:
        deployment_id (UUID): The ID of the deployment to run the job for.
        commands (list[str]): The list of commands to run.
        image (str): The image to use for the job.
        env (dict): The environment variables to set for the job.

    Raises:
        DeploymentNotFoundError: If the deployment is not found.

    Returns:
        Task: The task created for the deployment refresh.
    """
    async with uow:
        # Get the deployment
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )

        if deployment.active_instance is None:
            raise NoInstanceError(
                f"Deployment with ID {deployment_id} has no active instance"
            )

        # The resolved config; context.cluster.config is stale on a deployment the cluster fan-out skipped.
        runtime_class = deployment.active_instance.context.instance.config.runtime_class

        # Get the namespace to run the job in
        namespace = deployment.active_instance.context.instance.namespace

        # Create a task
        task = Task.create(
            type=TaskType.RUN_JOB,
            deployment_id=deployment.id,
            run_id=None,
            status=TaskStatus.PENDING,
        )
        # A Job's commands are arbitrary, so it reserves the deployment like
        # any state-changing request (critique P5), before the flow starts.
        await acquire_for(HolderKind.TASK, task.id, deployment.id, uow)

        # Saved before the values of its environment, which refer to it. The run
        # holds only the names of the variables.
        await uow.tasks.save(task=task)
        if env:
            await uow.job_environments.save(task.id, env)

        # Starts when this transaction is committed.
        run = await workflow_starter.start(
            workflow=Workflow.RUN_JOB,
            inputs={
                "task_id": task.id,
                "deployment_id": deployment.id,
                "runtime_class": runtime_class,
                "commands": commands,
                "env_names": [str(item["name"]) for item in env],
                "image": image,
                "namespace": namespace,
            },
            uow=uow,
        )
        task.run_id = run.id
        await uow.tasks.save(task=task)

        await uow.commit()

        result = await uow.tasks.find(id=task.id)
        assert result is not None, "Task not found"
        return result


async def stop_components(
    deployment_id: UUID,
    components: list[str],
    uow: UnitOfWork,
    started_by_step_id: UUID | None = None,
    task_id: UUID | None = None,
) -> Task:
    """Stop components for a deployment by its ID.

    Args:
        deployment_id (UUID): The ID of the deployment to stop components for.
        components (list[str]): The list of component names to stop.
        uow (UnitOfWork): The unit of work to use.
        started_by_step_id (UUID | None): The hook step that starts the task.
        task_id (UUID | None): The id of the task to create. A new id by default.

    Raises:
        DeploymentNotFoundError: If the deployment is not found.
        StepNotFoundError: If ``started_by_step_id`` names no step.
        InvalidStartingStepError: If the step is not a step of a task of the
            deployment.

    Returns:
        Task: The task created for the deployment refresh.
    """
    task_id = task_id or uuid4()
    async with uow:
        # Get the deployment
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )
        await check_starting_step(started_by_step_id, deployment.id, uow)
        await _reserve_unless_child(task_id, started_by_step_id, deployment.id, uow)

        # Handle unknown components name
        unknown_components = set(components) - set(deployment.get_components_names())
        if unknown_components:
            raise ValueError(f"Unknown components: {', '.join(unknown_components)}")

        # Stop the components
        for component_name in components:
            deployment.update_component(name=component_name, enabled=False)

        current_instance = deployment.active_instance
        # Generate the instance from the deployment
        instance = await generate_instance_from_deployment(
            deployment=deployment,
            uow=uow,
        )
        # Set the new instance as the active one
        deployment.set_active_instance(instance=instance)

        await uow.deployments.save(deployment=deployment)

        # Get the task from the reconciliation workflow
        task = await apply_state(
            deployment=deployment,
            current_instance=current_instance,
            uow=uow,
            task_type=TaskType.STOP_COMPONENTS,
            started_by_step_id=started_by_step_id,
            task_id=task_id,
        )

        await uow.tasks.save(task=task)

        await uow.commit()

        result = await uow.tasks.find(id=task.id)
        assert result is not None, "Task not found"
        return result


async def start_components(
    deployment_id: UUID,
    components: list[str],
    uow: UnitOfWork,
    started_by_step_id: UUID | None = None,
    task_id: UUID | None = None,
) -> Task:
    """Start components for a deployment by its ID.

    Args:
        deployment_id (UUID): The ID of the deployment to start components for.
        components (list[str]): The list of component names to start.
        uow (UnitOfWork): The unit of work to use.
        started_by_step_id (UUID | None): The hook step that starts the task.
        task_id (UUID | None): The id of the task to create. A new id by default.

    Raises:
        DeploymentNotFoundError: If the deployment is not found.
        StepNotFoundError: If ``started_by_step_id`` names no step.
        InvalidStartingStepError: If the step is not a step of a task of the
            deployment.

    Returns:
        Task: The task created for the deployment refresh.
    """
    task_id = task_id or uuid4()
    async with uow:
        # Get the deployment
        deployment = await uow.deployments.find(id=deployment_id)
        if deployment is None:
            raise DeploymentNotFoundError(
                f"Deployment with ID {deployment_id} not found"
            )
        await check_starting_step(started_by_step_id, deployment.id, uow)
        await _reserve_unless_child(task_id, started_by_step_id, deployment.id, uow)

        # Handle unknown components name
        unknown_components = set(components) - set(deployment.get_components_names())
        if unknown_components:
            raise ValueError(f"Unknown components: {', '.join(unknown_components)}")

        # Start the components
        for component_name in components:
            deployment.update_component(name=component_name, enabled=True)

        current_instance = deployment.active_instance
        # Generate the instance from the deployment
        instance = await generate_instance_from_deployment(
            deployment=deployment,
            uow=uow,
        )
        # Set the new instance as the active one
        deployment.set_active_instance(instance=instance)

        await uow.deployments.save(deployment=deployment)

        # Get the task from the reconciliation workflow
        task = await apply_state(
            deployment=deployment,
            current_instance=current_instance,
            uow=uow,
            task_type=TaskType.START_COMPONENTS,
            started_by_step_id=started_by_step_id,
            task_id=task_id,
        )

        await uow.tasks.save(task=task)

        await uow.commit()

        result = await uow.tasks.find(id=task.id)
        assert result is not None, "Task not found"
        return result
