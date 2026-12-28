from collections.abc import Mapping
from uuid import UUID

from fast_depends import Depends, inject
from loguru import logger

from styrmin_backend.domain.models import (
    Deployment,
    Instance,
    Task,
    TaskType,
)
from styrmin_backend.domain.utils import generate_instance_name
from styrmin_backend.services.context import generate_context_from_deployment
from styrmin_backend.services.exceptions import InstanceNameUnavailableError
from styrmin_backend.services.unit_of_work import UnitOfWork
from styrmin_backend.orchestration.starter import (
    WorkflowStarter,
    get_workflow_starter,
)
from styrmin_backend.orchestration.tasks import Workflow


# Instance names must be unique across all deployments, and a two-word name has
# about 370,000 values, so one random draw can hit a name already in use (#499).
_INSTANCE_NAME_CANDIDATES = 10


async def _pick_instance_name(uow: UnitOfWork) -> str:
    """Return a generated instance name that no stored instance has."""
    candidates = [generate_instance_name() for _ in range(_INSTANCE_NAME_CANDIDATES)]
    used = await uow.application_instances.find_used_names(candidates)
    for name in candidates:
        if name not in used:
            return name
    raise InstanceNameUnavailableError()


async def generate_instance_from_deployment(
    deployment: Deployment,
    uow: UnitOfWork,
    release_reference: str | None = None,
    upcoming_deployments: Mapping[UUID, str] | None = None,
) -> Instance:
    """Generate an instance from a deployment.

    ``release_reference`` and ``upcoming_deployments`` are forwarded to
    :func:`~styrmin_backend.services.context.generate_context_from_deployment`;
    only an environment clone's counterpart passes ``release_reference`` (it
    adopts the source deployment's Helm release name — 010 research D2).
    ``upcoming_deployments`` gives the deployments that the current operation
    creates, so that an affinity term that names one of them resolves.
    """
    context = await generate_context_from_deployment(
        deployment=deployment,
        uow=uow,
        release_reference=release_reference,
        upcoming_deployments=upcoming_deployments,
    )

    instance = Instance.create(
        name=await _pick_instance_name(uow),
        application_version=deployment.application_version,
        deployment_id=deployment.id,
        application_driver_version_id=deployment.application_driver_version_id,
        context=context,
    )

    instance.context.instance.id = instance.id
    return instance


@inject(cast_result=False)  # type: ignore[arg-type]
async def apply_state(
    deployment: Deployment,
    current_instance: Instance | None,
    uow: UnitOfWork,
    task_type: TaskType = TaskType.NOOP,
    started_by_step_id: UUID | None = None,
    task_id: UUID | None = None,
    workflow_starter: WorkflowStarter = Depends(get_workflow_starter),
) -> Task:
    """Schedule a reconciliation pass for the deployment.

    The request creates the Task and starts the ``apply_state`` workflow with
    the ids that the workflow needs to load fresh state. The workflow computes
    the diff and the remediation when it runs (see
    ``workflows/reconcile.py::apply_state_workflow``), so a change that is
    written between the request and the workflow does not produce a stale plan
    (#237).

    ``task_type`` is the operation the caller starts (019 research D19).
    The task records the new instance so operator reports find it (D4), and
    ``started_by_step_id``, the hook step that started it (D12). The caller
    checks that step with ``check_starting_step`` before it changes anything.

    The workflow starts when the caller commits the transaction of ``uow``,
    and never without the deployment, the instance and the task that the same
    transaction holds (ADR-097).

    ``task_id`` is the id the caller reserved the deployment for, with
    :func:`styrmin_backend.services.reservations.acquire_for`, before this
    call (specs/agent-without-prefect, research R4).
    """
    new_instance = deployment.active_instance
    assert new_instance is not None, "Deployment must have an active instance"

    task = Task.create(
        type=task_type,
        deployment_id=deployment.id,
        run_id=None,
        instance_id=new_instance.id,
        started_by_step_id=started_by_step_id,
        id=task_id,
    )

    logger.info(
        "Starting apply_state: task_id={} task_type={} deployment_id={} "
        "current_instance_id={} new_instance_id={} started_by_step_id={}",
        task.id,
        task_type.value,
        deployment.id,
        current_instance.id if current_instance else None,
        new_instance.id,
        started_by_step_id,
    )

    run = await workflow_starter.start(
        workflow=Workflow.APPLY_STATE,
        inputs={
            "task_id": task.id,
            "deployment_id": deployment.id,
            "new_instance_id": new_instance.id,
            "current_instance_id": current_instance.id if current_instance else None,
        },
        uow=uow,
    )
    task.run_id = run.id
    return task
