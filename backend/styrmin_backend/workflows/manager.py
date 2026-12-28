from datetime import timedelta
from typing import Any
from uuid import UUID

from prefect import flow, task
from prefect.client.orchestration import PrefectClient, get_client
from prefect.client.schemas.actions import WorkPoolCreate
from prefect.client.schemas.filters import (
    DeploymentFilter,
    DeploymentFilterTags,
    FlowRunFilter,
    FlowRunFilterState,
    FlowRunFilterStateType,
    WorkPoolFilter,
    WorkPoolFilterName,
)
from prefect.client.schemas.objects import StateType
from prefect.events.actions import ChangeFlowRunState
from prefect.events.schemas.automations import AutomationCore, EventTrigger, Posture
from prefect.events.schemas.events import ResourceSpecification
from prefect.exceptions import ObjectAlreadyExists, ObjectNotFound
from prefect.logging import get_run_logger
from prefect.settings import get_current_settings
from prefect.cache_policies import NO_CACHE

from styrmin_backend import config
from styrmin_backend.services.workflow.worker import StyrminWorkflowExecutor
from styrmin_backend.workflows.bsl_credentials import (
    BslCredentials,
    delete_bsl_credentials,
    save_bsl_credentials,
)
from styrmin_backend.workflows.catalogue import PrefectCatalogue
from styrmin_backend.workflows.constants import WorkflowType
from styrmin_backend.services.tasks import fail_tasks_at_cutover
from styrmin_backend.services.unit_of_work import get_unit_of_work
from styrmin_backend.workflows.models import (
    USER_WORK_POOL_NAME,
    PrefectAction,
    PrefectWorkPool,
    WorkflowInfo,
)

#: The variable of a user work pool run's environment that held its task id.
_TASK_ID_ENV = "STYRMIN_TASK_ID"

#: The flow run states in which a run of ``user-work-pool`` still holds a task.
_UNFINISHED_STATES = [
    StateType.SCHEDULED,
    StateType.PENDING,
    StateType.RUNNING,
    StateType.PAUSED,
    StateType.CANCELLING,
]
#: The flow runs or deployments read in one request of the cutover.
_CUTOVER_PAGE_SIZE = 200


class PrefectManager:
    def __init__(
        self, catalogue: PrefectCatalogue, workflow_executor: StyrminWorkflowExecutor
    ) -> None:
        self.catalogue = catalogue
        self.executor = workflow_executor

    async def run_action(
        self,
        action: PrefectAction,
        parameters: dict[str, Any] | None = None,
    ) -> WorkflowInfo:
        """Run a specific action."""
        workflow = self.catalogue.get_workflow_definition(action)
        return await self.executor.submit_workflow(
            workflow=workflow,  # type: ignore[arg-type]
            parameters=parameters or {},
        )

    async def get_action_deployment_id(self, action: PrefectAction) -> UUID | None:
        """Get the workflow ID for a specific action in the Prefect deployments."""
        async with get_client() as client:
            deployments = await client.read_deployments(
                deployment_filter=DeploymentFilter(
                    tags=DeploymentFilterTags(all_=[action.to_tag()])
                ),
            )
            if not deployments:
                return None
            return deployments[0].id

    async def save_bsl_credentials(
        self, bsl_id: UUID, access_key_id: str, secret_access_key: str
    ) -> None:
        """Save the S3 keys of a backup storage location for the ``sync_bsl`` operation."""
        await save_bsl_credentials(
            str(bsl_id),
            BslCredentials(
                access_key_id=access_key_id, secret_access_key=secret_access_key
            ),
        )

    async def delete_bsl_credentials(self, bsl_id: UUID) -> None:
        """Delete the saved S3 keys of a backup storage location."""
        await delete_bsl_credentials(str(bsl_id))

    @task(
        name="task-manager-setup-worker-pools",
        task_run_name="Setup Worker pools",
        cache_policy=NO_CACHE,
    )
    async def setup_work_pools(self, client: PrefectClient) -> None:
        log = get_run_logger()
        for work_pool in self.catalogue.work_pools:
            wp = WorkPoolCreate(
                name=work_pool.name,
                type=work_pool.worker_type  # type: ignore[attr-defined]
                or config.SETTINGS.workflow.default_worker_type,
                description=work_pool.description,  # type: ignore[attr-defined]
                base_job_template=work_pool.base_job_template or {},  # type: ignore[attr-defined]
            )
            try:
                await client.create_work_pool(work_pool=wp, overwrite=True)
                log.info(f"Work pool {work_pool.name} created successfully ... ")
            except ObjectAlreadyExists:
                log.warning(f"Work pool {work_pool.name} already present ")

    @task(
        name="task-manager-setup-deployments",
        task_run_name="Setup Deployments",
        cache_policy=NO_CACHE,
    )
    async def setup_deployments(self, client: PrefectClient) -> None:
        log = get_run_logger()

        workpool_mapping = {
            WorkflowType.INTERNAL: PrefectWorkPool.STYRMIN_WORK_POOL,
        }

        for workflow in self.catalogue.workflows:
            workpool = workpool_mapping.get(workflow.type, None)
            if workpool is None:
                log.error(f"Workflow {workflow.name} has no work pool assigned")
                continue

            await workflow.save(
                client=client, work_pool=self.catalogue.get_work_pool(workpool)
            )
            log.info(f"Flow {workflow.name}, created successfully ... ")

    @task(
        name="task-manager-setup-zombie-flow-run-automation",
        task_run_name="Setup Zombie Flow Run Automation",
        cache_policy=NO_CACHE,
    )
    async def setup_zombie_flow_run_automation(self, client: PrefectClient) -> None:
        """Register the Automation that crashes zombie flow runs (#312).

        A worker process that dies while a flow run's subprocess is still
        alive recovers correctly on its own (the surviving parent observes
        the subprocess's non-zero exit and proposes ``Crashed``). But if the
        *worker process itself* dies -- an OOM-killed pod, a
        ``kubectl rollout restart``, a node eviction -- nothing else in
        Prefect ever notices; the flow run stays claimed by the dead worker
        in RUNNING/PENDING forever. Confirmed by direct reproduction.

        Prefect flow runs emit heartbeat events by default since 3.6.22
        (``PREFECT_FLOWS_HEARTBEAT_FREQUENCY``, 180s default here). This
        Automation is Prefect's own documented mechanism for reacting to
        missed heartbeats -- see
        https://docs.prefect.io/v3/advanced/detect-zombie-flows -- and
        works against a self-hosted server (no Prefect Cloud required).

        The detection window (``within``) must be a multiple of the actual
        configured heartbeat frequency -- Prefect's own docs recommend 3x to
        avoid false positives, and a window shorter than one full heartbeat
        interval flags every in-flight flow run as unresponsive, since a
        healthy run's heartbeats are naturally spaced that far apart. A
        first version of this shipped with a hardcoded 90s window (copied
        from Prefect's docs example, which assumes a 30s heartbeat interval,
        not this codebase's 180s default) and crashed real, healthy
        long-running flows in CI (backup/restore, infrahub deploys) --
        reading the interval from settings instead of hardcoding it prevents
        this class of bug from recurring if the setting ever changes.

        Idempotent: upserts by name so repeated calls (every server start)
        don't create duplicate Automations.
        """
        log = get_run_logger()
        name = "Crash zombie flow runs"
        heartbeat_frequency = get_current_settings().flows.heartbeat_frequency or 180
        detection_window = timedelta(seconds=heartbeat_frequency * 3)
        automation = AutomationCore(
            name=name,
            description="Marks flow runs Crashed after their worker stops sending heartbeats (#312).",
            trigger=EventTrigger(
                after={"prefect.flow-run.heartbeat"},
                expect={"prefect.flow-run.*"},
                match=ResourceSpecification(
                    {"prefect.resource.id": ["prefect.flow-run.*"]}
                ),
                for_each={"prefect.resource.id"},
                posture=Posture.Proactive,
                threshold=1,
                within=detection_window,
            ),
            actions=[
                ChangeFlowRunState(
                    state=StateType.CRASHED,
                    message=(
                        "Flow run's worker stopped sending heartbeats "
                        "(worker likely died mid-execution). Reconciled by "
                        f"the {name!r} Automation. See #312."
                    ),
                )
            ],
        )

        existing = await client.read_automations_by_name(name=name)
        if existing:
            await client.update_automation(
                automation_id=existing[0].id, automation=automation
            )
            log.info(f"Automation {name!r} already present, updated ... ")
        else:
            await client.create_automation(automation=automation)
            log.info(f"Automation {name!r} created successfully ... ")

    @task(
        name="task-manager-cutover-user-work-pool",
        task_run_name="Remove the user work pool",
        cache_policy=NO_CACHE,
    )
    async def cutover_user_work_pool(self, client: PrefectClient) -> None:
        """Remove the work pool of the agent's former Prefect worker (research R12).

        The agent no longer runs Prefect flows, so nothing runs the flow runs of
        ``user-work-pool``. On the server's first start after the upgrade:

        - each running task whose flow waits on an unfinished run of the pool
          fails with ``AGENT_CUTOVER``. The task is found by the id in the
          run's environment or parameters, or by the flow run that started it;
        - the deployments of the pool, the driver action deployments among
          them, are deleted;
        - the pool is deleted.

        Idempotent: when the pool is gone, it finds nothing and changes nothing.
        """
        log = get_run_logger()
        task_ids, waiting_flow_run_ids = await _user_work_pool_waiters(client)
        async with get_unit_of_work() as uow:
            failed = await fail_tasks_at_cutover(
                task_ids=task_ids,
                prefect_flow_run_ids=waiting_flow_run_ids,
                uow=uow,
            )
        for task_id in failed:
            log.warning(f"Task {task_id} failed with AGENT_CUTOVER")

        deleted = 0
        while deployments := await client.read_deployments(
            work_pool_filter=_user_work_pool_filter(), limit=_CUTOVER_PAGE_SIZE
        ):
            for deployment in deployments:
                try:
                    await client.delete_deployment(deployment.id)
                except ObjectNotFound:
                    pass
                deleted += 1
        if deleted:
            log.info(f"Deleted {deleted} deployments of {USER_WORK_POOL_NAME}")

        try:
            await client.delete_work_pool(USER_WORK_POOL_NAME)
        except ObjectNotFound:
            return
        log.info(f"Work pool {USER_WORK_POOL_NAME} deleted")

    @flow(name="task-manager-setup", flow_run_name="Setup Task Manager")
    async def initialize(self) -> None:
        async with get_client(sync_client=False) as client:
            await self.cutover_user_work_pool(client=client)  # type: ignore  # Prefect Task.__call__ overload resolution
            await self.setup_work_pools(client=client)  # type: ignore  # Prefect Task.__call__ overload resolution
            await self.setup_deployments(client=client)  # type: ignore  # Prefect Task.__call__ overload resolution
            await self.setup_zombie_flow_run_automation(client=client)  # type: ignore  # Prefect Task.__call__ overload resolution


def _user_work_pool_filter() -> WorkPoolFilter:
    return WorkPoolFilter(name=WorkPoolFilterName(any_=[USER_WORK_POOL_NAME]))


async def _user_work_pool_waiters(
    client: PrefectClient,
) -> tuple[list[UUID], list[UUID]]:
    """The task ids and the parent flow runs of the unfinished runs of ``user-work-pool``.

    A run started for a task carries the task id in its environment
    (``STYRMIN_TASK_ID``) or in its ``task_id`` parameter. A run started by
    another flow run, such as ``apply_state`` on the task-worker, names that
    flow run through its parent task run.
    """
    task_ids: set[UUID] = set()
    parent_task_run_ids: set[UUID] = set()
    offset = 0
    while True:
        flow_runs = await client.read_flow_runs(
            work_pool_filter=_user_work_pool_filter(),
            flow_run_filter=FlowRunFilter(
                state=FlowRunFilterState(
                    type=FlowRunFilterStateType(any_=_UNFINISHED_STATES)
                )
            ),
            limit=_CUTOVER_PAGE_SIZE,
            offset=offset,
        )
        for flow_run in flow_runs:
            env = (flow_run.job_variables or {}).get("env") or {}
            for value in (env.get(_TASK_ID_ENV), flow_run.parameters.get("task_id")):
                task_id = _as_uuid(value)
                if task_id is not None:
                    task_ids.add(task_id)
            if flow_run.parent_task_run_id is not None:
                parent_task_run_ids.add(flow_run.parent_task_run_id)
        if len(flow_runs) < _CUTOVER_PAGE_SIZE:
            break
        offset += _CUTOVER_PAGE_SIZE
    waiting_flow_run_ids: set[UUID] = set()
    for task_run_id in parent_task_run_ids:
        try:
            task_run = await client.read_task_run(task_run_id)
        except ObjectNotFound:
            continue
        if task_run.flow_run_id is not None:
            waiting_flow_run_ids.add(task_run.flow_run_id)
    return sorted(task_ids), sorted(waiting_flow_run_ids)


def _as_uuid(value: object) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None
