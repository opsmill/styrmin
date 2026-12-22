import importlib
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, Awaitable, Callable, TypeVar
from uuid import UUID

from prefect.client.orchestration import PrefectClient
from prefect.client.schemas.actions import DeploymentScheduleCreate
from prefect.client.schemas.objects import FlowRun
from prefect.client.schemas.schedules import CronSchedule
from pydantic import BaseModel, Field
from typing_extensions import Self

from styrmin_backend import __version__

from .constants import WorkflowType

WorkflowReturn = TypeVar("WorkflowReturn")


class PrefectWorkPool(Enum):
    """Enumeration of Prefect work pools."""

    STYRMIN_WORK_POOL = "styrmin-work-pool"


#: The work pool of the agent's Prefect worker before the agent ran without Prefect.
#: The cutover at server startup deletes it (specs/agent-without-prefect research R12).
USER_WORK_POOL_NAME = "user-work-pool"


class PrefectAction(Enum):
    """Enumeration of Prefect actions."""

    APPLY_STATE = "apply_state"
    RUN_JOB = "run_job"
    EXECUTE_BACKUP = "execute_backup"
    EXECUTE_RESTORE = "execute_restore"
    EXECUTE_ENVIRONMENT_CLONE = "execute_environment_clone"
    CLEANUP_EXPIRED_SESSIONS = "cleanup_expired_sessions"
    SEND_TELEMETRY_REPORT = "send_telemetry_report"

    def to_tag(self) -> str:
        """Convert the action to a tag for Prefect."""
        return f"action/{self.value}"


class WorkPoolDefinition(BaseModel):
    name: str
    worker_type: str | None = None
    description: str = ""
    base_job_template: dict[str, Any] | None = None


class DeploymentInfo(BaseModel):
    workflow_definition: "WorkflowDefinition"
    deployment_id: UUID
    flow_id: UUID


class WorkflowInfo(BaseModel):
    id: UUID
    info: FlowRun

    @classmethod
    def from_flow(cls, flow_run: FlowRun) -> Self:
        return cls(id=flow_run.id, info=flow_run)


class WorkflowDefinition(BaseModel, ABC):
    name: str
    module: str
    function: str
    type: WorkflowType = WorkflowType.INTERNAL
    cron: str | None = None
    tags: list[str] = Field(default_factory=list)
    image: str | None = None
    # Prefect upserts deployments on ``(flow, name)``: a workflow that must
    # coexist with another under one flow name sets a distinct deployment
    # name; the rest reuse ``name``.
    deployment_name: str | None = None

    @property
    def full_name(self) -> str:
        return f"{self.name}/{self.deployment_name or self.name}"

    @property
    def entrypoint(self) -> str:
        return f"{self.module.replace('.', '/')}.py:{self.function}"

    async def to_deployment(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.deployment_name or self.name,
            "entrypoint": self.entrypoint,
            "tags": self.get_tags(),
        }
        if self.image:
            payload["job_variables"] = {"image": self.image}
        if self.type == WorkflowType.INTERNAL:
            payload["version"] = __version__
        if self.cron:
            payload["schedules"] = [
                DeploymentScheduleCreate(schedule=CronSchedule(cron=self.cron))
            ]

        return payload

    def get_tags(self) -> list[str]:
        return self.tags

    async def save(
        self, client: PrefectClient, work_pool: WorkPoolDefinition
    ) -> DeploymentInfo:
        flow_id = await client.create_flow_from_name(self.name)
        data = await self.to_deployment()
        data["work_pool_name"] = work_pool.name
        deployment_id = await client.create_deployment(flow_id=flow_id, **data)
        return DeploymentInfo(
            deployment_id=deployment_id, flow_id=flow_id, workflow_definition=self
        )

    @abstractmethod
    def get_function(self) -> Callable[..., Awaitable[Any]]:
        raise NotImplementedError

    def validate_workflow(self) -> None:
        self.get_function()


class LocalSourceWorkflowDefinition(WorkflowDefinition):
    set_directory: str | None = None

    async def to_deployment(self) -> dict[str, Any]:
        data = await super().to_deployment()

        if self.set_directory:
            data.setdefault("pull_steps", []).append(
                {
                    "prefect.deployments.steps.set_working_directory": {
                        "directory": self.set_directory,
                    }
                }
            )

        return data

    def get_function(self) -> Callable[..., Awaitable[Any]]:
        module = importlib.import_module(self.module)
        return getattr(module, self.function)
