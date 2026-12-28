from __future__ import annotations

from typing import Iterable

from .constants import WorkflowType
from .models import (
    LocalSourceWorkflowDefinition,
    PrefectAction,
    PrefectWorkPool,
    WorkflowDefinition,
    WorkPoolDefinition,
)


class PrefectCatalogue:
    """A catalogue of Prefect workflows and work pools for the Styrmin system."""

    def __init__(self) -> None:
        self.work_pools_registry: dict[PrefectWorkPool, WorkPoolDefinition] = {}
        self.workflows_registry: dict[PrefectAction, WorkflowDefinition] = {}

        self._register_default_work_pools()
        self._register_default_workflows()

    @property
    def work_pools(self) -> Iterable[WorkPoolDefinition]:
        """Get the list of work pools."""
        return list(self.work_pools_registry.values())

    @property
    def workflows(self) -> Iterable[WorkflowDefinition]:
        """Get the list of workflows."""
        return list(self.workflows_registry.values())

    def get_work_pool(self, role: PrefectWorkPool) -> WorkPoolDefinition:
        """Get a work pool by its role."""
        if role not in self.work_pools_registry:
            raise ValueError(f"Work pool {role} not found in the registry.")
        return self.work_pools_registry[role]

    def get_workflow_definition(self, action: PrefectAction) -> WorkflowDefinition:
        """Get a workflow definition by its action."""
        if action not in self.workflows_registry:
            raise ValueError(f"Workflow {action} not found in the registry.")
        return self.workflows_registry[action]

    def add_work_pool(
        self, role: PrefectWorkPool, work_pool: WorkPoolDefinition
    ) -> None:
        """Add a work pool to the registry."""
        if role in self.work_pools_registry:
            raise ValueError(f"Work pool {role} already exists in the registry.")
        self.work_pools_registry[role] = work_pool

    def add_workflow_definition(
        self, action: PrefectAction, workflow: WorkflowDefinition
    ) -> None:
        """Add a workflow definition to the registry."""
        if action in self.workflows_registry:
            raise ValueError(f"Workflow {action} already exists in the registry.")

        # Add action tag to the workflow
        if action.to_tag() not in workflow.tags:
            workflow.tags.append(action.to_tag())

        self.workflows_registry[action] = workflow

    def _register_default_work_pools(self) -> None:
        """Register the default work pools required by the Styrmin system.

        Current work pools:
        - Styrmin work pool: Default pool for internal tasks. Mostly orchestration tasks.
          The task-worker polls it. The agent runs no Prefect flow
          (specs/agent-without-prefect).
        """
        # Initialize the Styrmin work pool
        self.add_work_pool(
            role=PrefectWorkPool.STYRMIN_WORK_POOL,
            work_pool=WorkPoolDefinition(
                name="styrmin-work-pool",
                description="Default Pool for internal tasks",
                worker_type="process",
            ),
        )

    def _register_default_workflows(self) -> None:
        """Register the default workflows required by the Styrmin system.

        One workflow for each :class:`PrefectAction`. Each runs on the
        task-worker; the agent runs driver actions in its sandbox instead.
        """

        self.add_workflow_definition(
            action=PrefectAction.APPLY_STATE,
            workflow=LocalSourceWorkflowDefinition(
                name="apply_state",
                type=WorkflowType.INTERNAL,
                module="styrmin_backend.agent.tasks.orchestration",
                function="apply_state",
                set_directory="/source/backend/",
            ),
        )

        # ``run_job`` hands the command to the agent as a ``run_job_command`` operation.
        self.add_workflow_definition(
            action=PrefectAction.RUN_JOB,
            workflow=LocalSourceWorkflowDefinition(
                name="run_job",
                type=WorkflowType.INTERNAL,
                module="styrmin_backend.agent.tasks.orchestration",
                function="run_job",
                set_directory="/source/backend/",
            ),
        )

        self.add_workflow_definition(
            action=PrefectAction.EXECUTE_BACKUP,
            workflow=LocalSourceWorkflowDefinition(
                name="execute_backup",
                type=WorkflowType.INTERNAL,
                module="styrmin_backend.workflows.templates.backup",
                function="execute_backup_workflow",
                set_directory="/source/backend/",
            ),
        )

        self.add_workflow_definition(
            action=PrefectAction.EXECUTE_RESTORE,
            workflow=LocalSourceWorkflowDefinition(
                name="execute_restore",
                type=WorkflowType.INTERNAL,
                module="styrmin_backend.workflows.templates.backup",
                function="execute_restore_workflow",
                set_directory="/source/backend/",
            ),
        )

        self.add_workflow_definition(
            action=PrefectAction.EXECUTE_ENVIRONMENT_CLONE,
            workflow=LocalSourceWorkflowDefinition(
                name="execute_environment_clone",
                type=WorkflowType.INTERNAL,
                module="styrmin_backend.workflows.templates.clone",
                function="execute_environment_clone_workflow",
                set_directory="/source/backend/",
            ),
        )

        # Daily sweep of expired session rows. See ADR-016.
        self.add_workflow_definition(
            action=PrefectAction.CLEANUP_EXPIRED_SESSIONS,
            workflow=LocalSourceWorkflowDefinition(
                name="cleanup_expired_sessions",
                type=WorkflowType.INTERNAL,
                module="styrmin_backend.workflows.templates.session_cleanup",
                function="cleanup_expired_sessions_flow",
                set_directory="/source/backend/",
                cron="17 3 * * *",
            ),
        )

        # Daily anonymous telemetry report, 02:43 UTC. See spec 020.
        self.add_workflow_definition(
            action=PrefectAction.SEND_TELEMETRY_REPORT,
            workflow=LocalSourceWorkflowDefinition(
                name="send_telemetry_report",
                type=WorkflowType.INTERNAL,
                module="styrmin_backend.workflows.templates.telemetry",
                function="send_telemetry_report_flow",
                set_directory="/source/backend/",
                cron="43 2 * * *",
            ),
        )
