"""Every Stafett task of Styrmin.

The server and the agent import this module. Each body imports what it executes
when it runs, so the agent never loads the server's workflows and the server
never loads the agent's handlers.

Two queues separate the two processes:

- :data:`SERVER_QUEUE`: the workflows. The worker inside each API server
  process executes them. A workflow whose server stopped is executed again by
  another process or after the restart. It finds the agent operations that it
  already started, because it starts each one with a constant key.
- :data:`AGENT_QUEUE`: the agent operations. The name contains the version of
  the agent protocol, so an agent of another release never receives them.

The inputs of a run are stored as plain text, so they hold ids and
non-sensitive values only (FR-017 of specs/agent-without-prefect).
"""

from __future__ import annotations

from enum import Enum
from typing import Any
from uuid import UUID

from stafett import RunContext, Task, TaskApp, from_event, on_event

from styrmin_backend.domain.agent_operations import (
    AGENT_PROTOCOL_VERSION,
    HOOK_OPERATIONS_AT_ONCE,
    AgentOperationKind,
    CreateInstanceArguments,
    HookPrimitiveKind,
    NoResult,
    RunJobCommandArguments,
    SyncBslArguments,
    UpdateInstanceArguments,
    UpgradeInstanceArguments,
    VeleroBackupArguments,
    VeleroBackupResult,
    VeleroRestoreArguments,
    VeleroRestoreResult,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.orchestration.run_context import executing

SERVER_QUEUE = "server"
AGENT_QUEUE = f"agent-v{AGENT_PROTOCOL_VERSION}"
#: Where the API server serves the Stafett worker API, which the agent calls.
MOUNT_PATH = "/stafett"

tasks: TaskApp[None] = TaskApp()


# ---------------------------------------------------------------------------
# Workflows, executed by the server
# ---------------------------------------------------------------------------


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def apply_state(
    ctx: RunContext[None],
    task_id: UUID,
    deployment_id: UUID,
    new_instance_id: UUID,
    current_instance_id: UUID | None = None,
) -> None:
    """Reconcile a deployment to its declared state."""
    from styrmin_backend.workflows.reconcile import apply_state_workflow

    with executing(ctx):
        await apply_state_workflow(
            task_id=task_id,
            deployment_id=deployment_id,
            new_instance_id=new_instance_id,
            current_instance_id=current_instance_id,
        )


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def run_job(
    ctx: RunContext[None],
    task_id: UUID,
    deployment_id: UUID,
    namespace: str,
    commands: list[str],
    image: str,
    env_names: list[str],
    runtime_class: str | None = None,
) -> None:
    """Run a command in a Job of a deployment."""
    from styrmin_backend.workflows.reconcile import run_job_workflow

    with executing(ctx):
        await run_job_workflow(
            task_id=task_id,
            deployment_id=deployment_id,
            namespace=namespace,
            commands=commands,
            image=image,
            env_names=env_names,
            runtime_class=runtime_class,
        )


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def execute_backup(
    ctx: RunContext[None], backup_id: UUID, deployment_id: UUID
) -> None:
    """Back up a deployment with Velero."""
    from styrmin_backend.workflows.templates.backup import execute_backup_workflow

    with executing(ctx):
        await execute_backup_workflow(
            backup_id=str(backup_id), deployment_id=str(deployment_id)
        )


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def execute_restore(
    ctx: RunContext[None],
    restore_id: UUID,
    backup_id: UUID,
    deployment_id: UUID,
    target_namespace: str,
    source_deployment_id: UUID | None = None,
) -> None:
    """Restore a backup into a deployment with Velero."""
    from styrmin_backend.workflows.templates.backup import execute_restore_workflow

    with executing(ctx):
        await execute_restore_workflow(
            restore_id=str(restore_id),
            backup_id=str(backup_id),
            deployment_id=str(deployment_id),
            target_namespace=target_namespace,
            source_deployment_id=(
                None if source_deployment_id is None else str(source_deployment_id)
            ),
        )


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def execute_environment_clone(ctx: RunContext[None], clone_id: UUID) -> None:
    """Create the environment and the deployments of an environment clone."""
    from styrmin_backend.workflows.templates.clone import (
        execute_environment_clone_workflow,
    )

    with executing(ctx):
        await execute_environment_clone_workflow(clone_id=str(clone_id))


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def run_hook_primitive(
    ctx: RunContext[None],
    step_id: UUID,
    kind: HookPrimitiveKind,
    components: list[str] | None = None,
    target_version: str | None = None,
) -> bool:
    """Change the deployment for a driver hook. ``False`` when nothing had to change.

    The agent starts this task, as a child of the operation that runs the hook.
    """
    from styrmin_backend.orchestration.hooks import execute_hook_primitive

    with executing(ctx):
        return await execute_hook_primitive(
            ctx,
            step_id=step_id,
            kind=kind,
            components=components,
            target_version=target_version,
        )


# ---------------------------------------------------------------------------
# Periodic and corrective work, executed by the server
# ---------------------------------------------------------------------------


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def cleanup_expired_sessions(ctx: RunContext[None]) -> int:
    """Delete the expired user sessions. Return how many."""
    from styrmin_backend.workflows.templates.session_cleanup import (
        cleanup_expired_sessions_workflow,
    )

    with executing(ctx):
        return await cleanup_expired_sessions_workflow()


@tasks.task(queue=SERVER_QUEUE)
async def send_telemetry_report(ctx: RunContext[None]) -> bool:
    """Send the anonymous telemetry report. Return whether the endpoint accepted it."""
    from styrmin_backend.workflows.templates.telemetry import (
        send_telemetry_report_workflow,
    )

    with executing(ctx):
        return await send_telemetry_report_workflow()


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def settle_run(ctx: RunContext[None], run_id: str) -> None:
    """End what a failed or cancelled workflow left open."""
    from styrmin_backend.orchestration.settle import settle_ended_run

    with executing(ctx):
        await settle_ended_run(run_id)


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def repair_orphans(ctx: RunContext[None]) -> None:
    """End the work that has no run, and release the reservations that nobody holds."""
    from styrmin_backend.orchestration.settle import repair_orphaned_work

    with executing(ctx):
        await repair_orphaned_work()


@tasks.task(queue=SERVER_QUEUE, on_worker_lost="retry")
async def refresh_agent_session(ctx: RunContext[None]) -> None:
    """Extend the session of the ``styrmin-agent`` user, so its token does not expire."""
    from styrmin_backend.services.auth.bootstrap import ensure_agent_token_from_settings

    with executing(ctx):
        await ensure_agent_token_from_settings()


#: The workflows that hold a deployment for a task, a backup or a restore.
HOLDER_WORKFLOWS = (
    apply_state.name,
    run_job.name,
    execute_backup.name,
    execute_restore.name,
)

for _outcome in ("failed", "cancelled"):
    tasks.trigger(
        on_event(
            f"stafett.run.{_outcome}", where={"payload.task": list(HOLDER_WORKFLOWS)}
        ),
        start=settle_run,
        inputs={"run_id": from_event("payload.run_id")},
        name=f"settle_{_outcome}_run",
    )


# ---------------------------------------------------------------------------
# Agent operations, executed by the agent
# ---------------------------------------------------------------------------
#
# The name of each task is the value of its AgentOperationKind. ``parent`` is
# the task, backup or restore whose steps the operation records.


async def _operate(
    ctx: RunContext[None], kind: AgentOperationKind, arguments: Any
) -> Any:
    from styrmin_backend.agent.runtime.worker import execute_operation

    return await execute_operation(ctx, kind, arguments)


@tasks.task(
    name="create_instance", queue=AGENT_QUEUE, concurrency=HOOK_OPERATIONS_AT_ONCE
)
async def create_instance(
    ctx: RunContext[None], parent: StepParent | None, arguments: CreateInstanceArguments
) -> NoResult:
    """Create an instance in the cluster, with its setup hooks."""
    return await _operate(ctx, AgentOperationKind.CREATE_INSTANCE, arguments)


@tasks.task(name="update_instance", queue=AGENT_QUEUE)
async def update_instance(
    ctx: RunContext[None], parent: StepParent | None, arguments: UpdateInstanceArguments
) -> NoResult:
    """Apply a changed instance in the cluster."""
    return await _operate(ctx, AgentOperationKind.UPDATE_INSTANCE, arguments)


@tasks.task(
    name="upgrade_instance", queue=AGENT_QUEUE, concurrency=HOOK_OPERATIONS_AT_ONCE
)
async def upgrade_instance(
    ctx: RunContext[None],
    parent: StepParent | None,
    arguments: UpgradeInstanceArguments,
) -> NoResult:
    """Upgrade an instance with the hooks of its driver."""
    return await _operate(ctx, AgentOperationKind.UPGRADE_INSTANCE, arguments)


@tasks.task(name="run_job_command", queue=AGENT_QUEUE)
async def run_job_command(
    ctx: RunContext[None], parent: StepParent | None, arguments: RunJobCommandArguments
) -> NoResult:
    """Run a command in a Kubernetes Job."""
    return await _operate(ctx, AgentOperationKind.RUN_JOB_COMMAND, arguments)


@tasks.task(name="velero_backup", queue=AGENT_QUEUE, on_worker_lost="retry")
async def velero_backup(
    ctx: RunContext[None], parent: StepParent | None, arguments: VeleroBackupArguments
) -> VeleroBackupResult:
    """Create a Velero Backup and follow it to its end."""
    return await _operate(ctx, AgentOperationKind.VELERO_BACKUP, arguments)


@tasks.task(name="velero_restore", queue=AGENT_QUEUE, on_worker_lost="retry")
async def velero_restore(
    ctx: RunContext[None], parent: StepParent | None, arguments: VeleroRestoreArguments
) -> VeleroRestoreResult:
    """Replace a namespace with the content of a Velero Backup."""
    return await _operate(ctx, AgentOperationKind.VELERO_RESTORE, arguments)


@tasks.task(name="sync_bsl", queue=AGENT_QUEUE)
async def sync_bsl(
    ctx: RunContext[None], parent: StepParent | None, arguments: SyncBslArguments
) -> NoResult:
    """Create, update or delete a backup storage location in the cluster."""
    return await _operate(ctx, AgentOperationKind.SYNC_BSL, arguments)


AGENT_TASKS: dict[AgentOperationKind, Task[Any, Any]] = {
    AgentOperationKind(task.name): task
    for task in (
        create_instance,
        update_instance,
        upgrade_instance,
        run_job_command,
        velero_backup,
        velero_restore,
        sync_bsl,
    )
}


class Workflow(str, Enum):
    """The workflows that a request starts. The value is the name of the task."""

    APPLY_STATE = apply_state.name
    RUN_JOB = run_job.name
    EXECUTE_BACKUP = execute_backup.name
    EXECUTE_RESTORE = execute_restore.name
    EXECUTE_ENVIRONMENT_CLONE = execute_environment_clone.name

    @property
    def task(self) -> Task[Any, Any]:
        return tasks.tasks[self.value]
