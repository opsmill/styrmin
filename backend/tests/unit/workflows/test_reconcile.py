"""The workflows of a task: ``apply_state`` and ``run_job``.

``apply_state`` reads the deployment and its instances when it runs, plans the
change in the "Plan the changes" step, and applies it after the unit of work is
closed (#237, spec 019). Every write of the task's state goes through
``update_task_state``.
"""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch
from uuid import UUID, uuid4

import pytest

from styrmin_backend.db.models import ApplicationInstance, InstanceStatus
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import StepParent, TaskStatus
from styrmin_backend.services.driver.exceptions import ActionSourceMissingError
from styrmin_backend.services.driver.models.resources.actions import HookKind
from styrmin_backend.services.reconciliation.exceptions import ReconciliationError
from styrmin_backend.workflows import reconcile
from tests.helpers.unit_of_work import yield_unit_of_work
from tests.unit.counterpart_crd_fixtures import make_context

MODULE = "styrmin_backend.workflows.reconcile"


@pytest.fixture
def flow() -> Iterator[SimpleNamespace]:
    """What the workflows call, writing into one ordered list of events."""
    events: list[str] = []
    step_ids: dict[str, UUID] = {steps.PLAN.key: uuid4()}

    uow = AsyncMock()
    uow.tasks.find.return_value = SimpleNamespace(status=TaskStatus.PENDING)
    uow.deployments.find.return_value = MagicMock()
    uow.application_instances.get.side_effect = lambda *, id: MagicMock(id=id)

    async def _open_task_step(_task_id: UUID, step: steps.StepDefinition) -> UUID:
        events.append(f"{step.key} step opened")
        return step_ids.setdefault(step.key, uuid4())

    async def _end_step(step_id: UUID | None, error: str | None = None) -> None:
        key = next((k for k, v in step_ids.items() if v == step_id), "unopened")
        events.append(f"{key} step {'failed' if error else 'succeeded'}")

    async def _update_task_state(**kwargs: Any) -> None:
        events.append(f"task {kwargs['state_name']}")

    remediation = MagicMock()

    async def _apply(**_: Any) -> str:
        events.append("remediation applied")
        return "Applied"

    remediation.apply = AsyncMock(side_effect=_apply)
    with (
        patch(f"{MODULE}.get_unit_of_work", yield_unit_of_work(uow)),
        patch(
            f"{MODULE}._build_instance_entity",
            side_effect=lambda model: MagicMock(id=model.id),
        ),
        patch(f"{MODULE}.Comparator") as comparator,
        patch(f"{MODULE}.Remediator") as remediator,
        patch(f"{MODULE}.open_task_step", side_effect=_open_task_step) as open_step,
        patch(f"{MODULE}.end_step", side_effect=_end_step) as end_step,
        patch(f"{MODULE}.fail_open_steps", AsyncMock()) as fail_open,
        patch(
            f"{MODULE}.update_task_state", side_effect=_update_task_state
        ) as task_state,
        patch(f"{MODULE}.run_agent_operation", AsyncMock()) as operation,
    ):
        plan = remediator.return_value.generate_remediation = AsyncMock(
            return_value=remediation
        )
        yield SimpleNamespace(
            events=events,
            uow=uow,
            step_ids=step_ids,
            comparator=comparator,
            plan=plan,
            remediation=remediation,
            open_step=open_step,
            end_step=end_step,
            fail_open=fail_open,
            task_state=task_state,
            operation=operation,
        )


async def _apply_state(
    task_id: UUID | None = None, deployment_id: UUID | None = None
) -> None:
    await reconcile.apply_state_workflow(
        task_id=task_id or uuid4(),
        deployment_id=deployment_id or uuid4(),
        new_instance_id=uuid4(),
        current_instance_id=uuid4(),
    )


async def test_apply_state_plans_then_applies(flow: SimpleNamespace) -> None:
    task_id, deployment_id = uuid4(), uuid4()

    await _apply_state(task_id, deployment_id)

    flow.uow.deployments.find.assert_awaited_with(id=deployment_id)
    flow.comparator.assert_called_once()
    flow.remediation.apply.assert_awaited_once_with(task_id=task_id)
    flow.open_step.assert_awaited_once_with(task_id, steps.PLAN)
    flow.fail_open.assert_not_awaited()
    assert flow.events == [
        "task RUNNING",
        "plan step opened",
        "plan step succeeded",
        "remediation applied",
        "task COMPLETED",
    ]


async def test_apply_state_succeeds_when_there_is_nothing_to_apply(
    flow: SimpleNamespace,
) -> None:
    flow.plan.return_value = None

    await _apply_state()

    assert flow.events == [
        "task RUNNING",
        "plan step opened",
        "plan step succeeded",
        "task COMPLETED",
    ]
    assert flow.task_state.await_args.kwargs["state_message"] == "Nothing to apply"


@pytest.mark.parametrize("status", [TaskStatus.SUCCESS, TaskStatus.FAILED, None])
async def test_a_task_that_ended_or_does_not_exist_is_left_alone(
    flow: SimpleNamespace, status: TaskStatus | None
) -> None:
    """A cancelled upgrade that starts late must not change the cluster."""
    flow.uow.tasks.find.return_value = status and SimpleNamespace(status=status)

    await _apply_state()

    assert flow.events == []


async def test_a_task_that_the_server_executes_again_is_not_marked_running_twice(
    flow: SimpleNamespace,
) -> None:
    flow.uow.tasks.find.return_value = SimpleNamespace(status=TaskStatus.RUNNING)

    await _apply_state()

    assert "task RUNNING" not in flow.events
    assert flow.events[-1] == "task COMPLETED"


async def test_a_planning_error_fails_the_plan_step(flow: SimpleNamespace) -> None:
    flow.plan.side_effect = ReconciliationError("No upgrade hook for 2.0.0")

    with pytest.raises(ReconciliationError, match="No upgrade hook"):
        await _apply_state()

    error = "ReconciliationError: No upgrade hook for 2.0.0"
    flow.end_step.assert_awaited_once_with(flow.step_ids["plan"], error=error)
    flow.remediation.apply.assert_not_awaited()
    # Only ActionSourceMissingError goes on a hook step (spec 029, R-008).
    assert flow.events == [
        "task RUNNING",
        "plan step opened",
        "plan step failed",
        "task FAILED",
    ]
    assert flow.task_state.await_args.kwargs["state_message"] == error


async def test_an_action_without_a_stored_source_fails_the_step_of_its_hook(
    flow: SimpleNamespace,
) -> None:
    """Spec 029 (FR-005, R-008): planning succeeded, the hook that cannot run failed."""
    task_id = uuid4()
    error = ActionSourceMissingError(
        driver_name="local-actions",
        driver_version_label="0.1.0@0123abc",
        actions=["pre_setup"],
        hook=HookKind.SETUP,
        mode="pre",
        load_command="styrminctl drivers load-local-version /drivers/local-actions",
    )
    flow.plan.side_effect = error

    with pytest.raises(ActionSourceMissingError, match="has not stored its actions.py"):
        await _apply_state(task_id)

    assert flow.open_step.await_args_list == [
        call(task_id, steps.PLAN),
        call(task_id, steps.SETUP_PRE_HOOK),
    ]
    assert flow.end_step.await_args_list == [
        call(flow.step_ids["plan"]),
        call(
            flow.step_ids[steps.SETUP_PRE_HOOK.key],
            error=f"ActionSourceMissingError: {error}",
        ),
    ]
    flow.remediation.apply.assert_not_awaited()


async def test_a_failed_operation_fails_the_open_steps_and_the_task(
    flow: SimpleNamespace,
) -> None:
    task_id = uuid4()
    flow.remediation.apply.side_effect = RuntimeError("[AGENT_LOST]: agent lost")

    with pytest.raises(RuntimeError, match="AGENT_LOST"):
        await _apply_state(task_id)

    flow.fail_open.assert_awaited_once_with(
        StepParent.of_task(task_id), "[AGENT_LOST]: agent lost"
    )
    assert flow.events[-1] == "task FAILED"


async def test_apply_state_continues_when_the_plan_step_cannot_be_written(
    flow: SimpleNamespace,
) -> None:
    flow.open_step.side_effect = None
    flow.open_step.return_value = None

    await _apply_state()

    flow.end_step.assert_awaited_once_with(None)
    flow.remediation.apply.assert_awaited_once()


async def test_run_job_hands_the_agent_the_names_of_the_variables_only(
    flow: SimpleNamespace,
) -> None:
    task_id = uuid4()

    await reconcile.run_job_workflow(
        task_id=task_id,
        deployment_id=uuid4(),
        namespace="ns",
        commands=["true"],
        image="busybox",
        env_names=["API_KEY"],
        runtime_class="",
    )

    kind, arguments = flow.operation.await_args.args
    assert kind is AgentOperationKind.RUN_JOB_COMMAND
    assert arguments.model_dump() == {
        "task_id": task_id,
        "namespace": "ns",
        "image": "busybox",
        "commands": ["true"],
        "runtime_class": None,
        "env_names": ["API_KEY"],
    }
    assert flow.operation.await_args.kwargs == {"parent": StepParent.of_task(task_id)}
    assert flow.events == ["task RUNNING", "task COMPLETED"]


def test_the_instance_entity_carries_the_row_sequence() -> None:
    """The agent orders its StyrminDeployment writes by it (#386)."""
    deployment_id = uuid4()
    context = make_context(
        deployment_id=deployment_id, namespace="ns", release_reference="rel"
    )
    model = ApplicationInstance(
        id=uuid4(),
        name="instance",
        application_version="1.0.0",
        status=InstanceStatus.PENDING,
        deployment_id=deployment_id,
        application_driver_version_id=uuid4(),
        context=context.model_dump(mode="json"),
        sequence=7,
    )

    entity = reconcile._build_instance_entity(model)

    assert entity is not None
    assert entity.sequence == 7
