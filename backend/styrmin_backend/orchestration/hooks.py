"""Execute the primitives of a driver hook that change the deployment.

A hook runs on the agent. Its ``stop_components``, ``start_components`` and
``upgrade_deployment_version`` start :func:`.tasks.run_hook_primitive` as a
child of the agent operation. The server executes it here: it creates the child
task and starts ``apply_state`` in one transaction, then waits for it.

The primitive acts on the deployment of its operation only (FR-008 of
specs/agent-without-prefect). The request names no deployment.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid5

from loguru import logger
from stafett import ChildRunError, RunContext

from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    HookPrimitiveKind,
    UpgradeInstanceArguments,
)
from styrmin_backend.domain.models import Task, TaskStatus
from styrmin_backend.orchestration.operations import AgentOperation, operation_of
from styrmin_backend.orchestration.starter import starting_as_child
from styrmin_backend.orchestration.tasks import AGENT_QUEUE, Workflow, tasks
from styrmin_backend.services.exceptions import (
    DeploymentScopeViolationError,
    ValidationError,
)
from styrmin_backend.services.steps.exceptions import (
    InvalidStartingStepError,
    StepNotFoundError,
)
from styrmin_backend.services.unit_of_work import UnitOfWork, get_unit_of_work

#: Key of the ``apply_state`` child, so that a repeated primitive finds it.
APPLY_KEY = "apply"


async def _operation(ctx: RunContext[Any]) -> AgentOperation:
    """The agent operation whose hook called the primitive."""
    run = await tasks.get_run(ctx.run_id)
    if run.parent_id is not None:
        parent = await tasks.get_run(run.parent_id)
        if parent.queue == AGENT_QUEUE:
            return operation_of(parent)
    raise DeploymentScopeViolationError("Only an agent operation can call a primitive")


async def _check_hook_step(
    operation: AgentOperation, step_id: UUID, uow: UnitOfWork
) -> None:
    """The step that starts a child task must be a step of the operation's own task."""
    step = await uow.steps.get(step_id)
    if step is None:
        raise StepNotFoundError(f"Step with id {step_id} not found.")
    if operation.task_id is None or step.task_id != operation.task_id:
        raise InvalidStartingStepError(
            f"Step {step_id} is not a step of the task of agent operation "
            f"{operation.id}"
        )


async def _target_version_applied(
    operation: AgentOperation,
    deployment_id: UUID,
    target_version: str,
    uow: UnitOfWork,
) -> bool:
    """Whether the deployment's version already is ``target_version``.

    In an upgrade operation the server set the deployment's version and active
    instance to the target before the operation started, so the version is
    always applied there: the agent writes the target instance in the cluster
    itself, unless a child task of a hook wrote a later instance first
    (research R8). Calling ``update_deployment_version`` would then change
    nothing, or bind a newer driver build in the middle of the upgrade.

    Raises:
        ValidationError: An upgrade operation asks for another version than the
            one it upgrades to.
    """
    if operation.kind is AgentOperationKind.UPGRADE_INSTANCE:
        upgrade = UpgradeInstanceArguments.model_validate(operation.arguments)
        if target_version != upgrade.target_version:
            raise ValidationError(
                f"upgrade_deployment_version was called with version "
                f"{target_version!r}, but the hook upgrades to "
                f"{upgrade.target_version!r}"
            )
    deployment = await uow.deployments.find(id=deployment_id)
    return deployment is not None and deployment.application_version == target_version


async def _create_child_task(
    operation: AgentOperation,
    task_id: UUID,
    *,
    step_id: UUID,
    kind: HookPrimitiveKind,
    components: list[str] | None,
    target_version: str | None,
    uow: UnitOfWork,
) -> Task | None:
    """Change the deployment and start ``apply_state``; ``None`` when nothing changed."""
    # Imported here: the deployment services import the starter.
    from styrmin_backend.services.deployment import update_deployment_version
    from styrmin_backend.services.primitives import start_components, stop_components

    deployment_id = operation.deployment_id
    if deployment_id is None:
        raise DeploymentScopeViolationError(
            f"Agent operation {operation.id} acts on no deployment"
        )
    async with uow:
        await _check_hook_step(operation, step_id, uow)
        if kind is HookPrimitiveKind.APPLY_TARGET_VERSION:
            if not target_version:
                raise ValidationError(f"{kind.value} needs a target version")
            if await _target_version_applied(
                operation, deployment_id, target_version, uow
            ):
                logger.info(
                    "Agent operation {} asked to apply version {} of deployment {}, "
                    "which is already its version: no child task started",
                    operation.id,
                    target_version,
                    deployment_id,
                )
                return None
            return await update_deployment_version(
                deployment_id=deployment_id,
                version=target_version,
                uow=uow,
                started_by_step_id=step_id,
                task_id=task_id,
            )
        if not components:
            raise ValidationError(f"{kind.value} needs at least one component")
        primitive = (
            stop_components
            if kind is HookPrimitiveKind.STOP_COMPONENTS
            else start_components
        )
        return await primitive(
            deployment_id=deployment_id,
            components=components,
            uow=uow,
            started_by_step_id=step_id,
            task_id=task_id,
        )


async def _find_task(task_id: UUID) -> Task | None:
    async with get_unit_of_work() as uow:
        return await uow.tasks.find(task_id)


async def execute_hook_primitive(
    ctx: RunContext[Any],
    *,
    step_id: UUID,
    kind: HookPrimitiveKind,
    components: list[str] | None = None,
    target_version: str | None = None,
) -> bool:
    """Run the primitive and wait for its child task. ``False`` when nothing had to change.

    The id of the child task is derived from the run, so a run that is executed
    again after a server restart waits for the task that it already created.

    Raises:
        RuntimeError: The child task failed.
    """
    operation = await _operation(ctx)
    task_id = uuid5(UUID(ctx.run_id), "child-task")
    existing = await _find_task(task_id)
    if existing is None:
        with starting_as_child(ctx, APPLY_KEY) as started:
            async with get_unit_of_work() as uow:
                task = await _create_child_task(
                    operation,
                    task_id,
                    step_id=step_id,
                    kind=kind,
                    components=components,
                    target_version=target_version,
                    uow=uow,
                )
        if task is None or started.child is None:
            return False
        child = started.child
    elif existing.status is TaskStatus.SUCCESS:
        return True
    elif existing.status is TaskStatus.FAILED or existing.run_id is None:
        raise RuntimeError(_failed_message(existing))
    else:
        inputs = (await tasks.get_run(str(existing.run_id))).inputs
        child = await ctx.start(Workflow.APPLY_STATE.task, key=APPLY_KEY, **inputs)
    try:
        await child.result()
    except ChildRunError as exc:
        failed = await _find_task(task_id)
        raise RuntimeError(
            str(exc) if failed is None else _failed_message(failed)
        ) from None
    return True


def _failed_message(task: Task) -> str:
    return f"Task {task.id} failed: {task.message or 'no error message'}"
