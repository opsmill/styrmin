"""What happens to a task when the server, the agent or a user stops its work.

Each test drives the product's own server, GraphQL API and agent worker. Only
the Kubernetes work of the agent is replaced (``fake_agent.py``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlmodel.ext.asyncio.session import AsyncSession
from stafett import RunState

from styrmin_backend.db.models import DeploymentReservation, Role, User
from styrmin_backend.domain.models import StepStatus, Task, TaskStatus, TaskType
from styrmin_backend.orchestration import settle
from styrmin_backend.orchestration.starter import get_workflow_starter
from styrmin_backend.orchestration.tasks import AGENT_QUEUE, Workflow, tasks
from styrmin_backend.services.auth.session import create_session
from styrmin_backend.services.steps.exceptions import InvalidStartingStepError
from styrmin_backend.services.tasks import update_task_state
from styrmin_backend.services.unit_of_work import UnitOfWork, get_unit_of_work
from tests.integration.orchestration.conftest import AGENT_TOKEN, Styrmin, eventually
from tests.integration.steps.conftest import Parents

# The server of the fixture runs in the event loop of the session.
pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_a_job_runs_on_the_agent_and_its_task_succeeds(styrmin: Styrmin) -> None:
    async with styrmin.workflows():
        styrmin.start_agent()
        task = await styrmin.run_job("succeed")
        assert await styrmin.reserved()

        ended = await styrmin.ended(task)

        assert ended.status is TaskStatus.SUCCESS, ended.message
        assert [(s.key, s.status) for s in await styrmin.steps(task)] == [
            ("command", StepStatus.SUCCEEDED)
        ]
        await styrmin.released()


async def test_a_credential_appears_in_no_error_and_in_no_stored_run(
    styrmin: Styrmin,
) -> None:
    secret = "a-secret-value"
    async with styrmin.workflows():
        styrmin.start_agent()
        task = await styrmin.run_job(
            "fail-with-credentials", env=[{"name": "PASSWORD", "value": secret}]
        )

        ended = await styrmin.ended(task)

        assert ended.status is TaskStatus.FAILED
        assert ended.message is not None
        assert "cannot log in with <redacted>" in ended.message
        (step,) = await styrmin.steps(task)
        assert step.status is StepStatus.FAILED
        tree = await tasks.get_tree(str((await styrmin.task(task.id)).run_id))
        for text in (ended.message, str(step), tree.model_dump_json()):
            assert secret not in text


async def test_a_restarted_server_waits_for_the_operation_it_already_started(
    styrmin: Styrmin, tmp_path: Path
) -> None:
    """The agent keeps working while the workflow has no server, and works once."""
    may_end = tmp_path / "may-end"
    async with styrmin.workflows():
        styrmin.start_agent()
        task = await styrmin.run_job("wait-for-file", str(may_end))
        await styrmin.started("wait-for-file", task)
        (operation,) = await styrmin.operations(task)
    assert (await styrmin.task(task.id)).status is TaskStatus.RUNNING

    async with styrmin.workflows():
        may_end.touch()
        ended = await styrmin.ended(task)

        assert ended.status is TaskStatus.SUCCESS, ended.message
        assert [o.id for o in await styrmin.operations(task)] == [operation.id]
        assert styrmin.executed() == [f"wait-for-file {task.id}"]


async def test_a_lost_agent_fails_the_task_and_the_command_is_not_repeated(
    styrmin: Styrmin, tmp_path: Path
) -> None:
    async with styrmin.workflows():
        agent = styrmin.start_agent()
        task = await styrmin.run_job("wait-for-file", str(tmp_path / "never"))
        await styrmin.started("wait-for-file", task)

        agent.kill()
        styrmin.start_agent()
        ended = await styrmin.ended(task)

        assert ended.status is TaskStatus.FAILED
        assert ended.message is not None and "[AGENT_LOST]" in ended.message
        (step,) = await styrmin.steps(task)
        assert step.status is StepStatus.FAILED
        await styrmin.released()
        # The new agent works, and did not receive the command again.
        following = await styrmin.run_job("succeed")
        assert (await styrmin.ended(following)).status is TaskStatus.SUCCESS
        assert styrmin.executed() == [
            f"wait-for-file {task.id}",
            f"succeed {following.id}",
        ]


async def test_cancelling_a_workflow_stops_the_agent_before_it_releases_the_deployment(
    styrmin: Styrmin, tmp_path: Path
) -> None:
    async with styrmin.workflows():
        styrmin.start_agent()
        task = await styrmin.run_job("wait-for-file", str(tmp_path / "never"))
        await styrmin.started("wait-for-file", task)

        await tasks.cancel(str((await styrmin.task(task.id)).run_id))
        ended = await styrmin.ended(task)
        await styrmin.released()

        assert ended.status is TaskStatus.FAILED
        assert ended.message == "The run was cancelled"
        (operation,) = await styrmin.operations(task)
        assert operation.state is RunState.CANCELLED
        (step,) = await styrmin.steps(task)
        assert step.status is StepStatus.FAILED


async def test_the_repair_fails_a_task_that_no_workflow_executes(
    styrmin: Styrmin, session: AsyncSession, parents: Parents
) -> None:
    """A server that stopped between two transactions leaves such a task behind."""
    async with get_unit_of_work() as uow:
        await uow.deployment_reservations.acquire(
            parents.deployment_id,
            settle.DeploymentReservationHolderKind.TASK,
            parents.task.id,
        )
        await uow.commit()
    await session.exec(
        update(DeploymentReservation).values(
            created_at=datetime.now(UTC) - timedelta(minutes=2)
        )
    )
    await session.commit()

    await settle.repair_orphaned_work()

    task = await styrmin.task(parents.task.id)
    assert (task.status, task.message) == (TaskStatus.FAILED, settle.ORPHAN_MESSAGE)
    assert not await styrmin.reserved()


# Hook primitives


def _stop_components(started_for: list[dict[str, Any]]) -> Any:
    """``stop_components`` without the driver that a real one renders."""

    async def stop(
        *,
        deployment_id: UUID,
        components: list[str],
        uow: UnitOfWork,
        started_by_step_id: UUID,
        task_id: UUID,
    ) -> Task:
        started_for.append({"deployment_id": deployment_id, "components": components})
        task = Task.create(
            id=task_id,
            type=TaskType.STOP_COMPONENTS,
            deployment_id=deployment_id,
            started_by_step_id=started_by_step_id,
        )
        run = await get_workflow_starter().start(
            Workflow.APPLY_STATE,
            {
                "task_id": task_id,
                "deployment_id": deployment_id,
                "new_instance_id": uuid4(),
            },
            uow=uow,
        )
        task.run_id = run.id
        await uow.tasks.save(task)
        await uow.commit()
        return task

    return stop


def _apply_state(outcome: str, message: str | None = None) -> Any:
    async def apply(*, task_id: UUID, **_: Any) -> None:
        async with get_unit_of_work() as uow:
            await update_task_state(
                task_id=task_id, state_name=outcome, state_message=message, uow=uow
            )
        if outcome == "FAILED":
            raise RuntimeError(message)

    return apply


@pytest.mark.parametrize("outcome", ["COMPLETED", "FAILED"])
async def test_a_hook_waits_for_the_task_that_it_starts(
    styrmin: Styrmin, outcome: str
) -> None:
    """The primitive acts on the deployment of its operation, and returns the task's outcome."""
    started_for: list[dict[str, Any]] = []
    with (
        patch(
            "styrmin_backend.services.primitives.stop_components",
            _stop_components(started_for),
        ),
        patch(
            "styrmin_backend.workflows.reconcile.apply_state_workflow",
            _apply_state(outcome, "the chart is invalid"),
        ),
    ):
        async with styrmin.workflows():
            styrmin.start_agent()
            task = await styrmin.run_job("stop-components", "web")
            ended = await styrmin.ended(task)
            await styrmin.released()

    assert started_for == [
        {"deployment_id": styrmin.deployment_id, "components": ["web"]}
    ]
    if outcome == "COMPLETED":
        assert ended.status is TaskStatus.SUCCESS, ended.message
    else:
        assert ended.status is TaskStatus.FAILED
        assert ended.message is not None and "the chart is invalid" in ended.message


async def test_a_primitive_refuses_a_step_of_another_task(
    styrmin: Styrmin, parents: Parents
) -> None:
    from styrmin_backend.orchestration import hooks
    from styrmin_backend.orchestration.operations import operation_of

    async with styrmin.workflows():
        styrmin.start_agent()
        first = await styrmin.run_job("succeed")
        await styrmin.ended(first)
        await styrmin.released()
        second = await styrmin.run_job("succeed")
        await styrmin.ended(second)
        (foreign_step,) = await styrmin.steps(first)
        (run,) = await styrmin.operations(second)

    async with get_unit_of_work() as uow:
        with pytest.raises(InvalidStartingStepError):
            await hooks._check_hook_step(operation_of(run), foreign_step.id, uow)


# Who can call the Stafett API


async def test_only_an_administrator_views_the_runs_and_nobody_changes_them(
    styrmin: Styrmin, session: AsyncSession
) -> None:
    tokens: dict[str, str | None] = {"agent": AGENT_TOKEN, "nobody": None}
    for role in (Role.ADMIN, Role.READ_ONLY):
        user = User(username=role.name, password_hash="x", display_name="x", role=role)
        session.add(user)
        await session.flush()
        tokens[role.name] = (await create_session(session, user_id=user.id))[1]
    await session.commit()

    async with styrmin.workflows(), httpx.AsyncClient(base_url=styrmin.url) as client:
        task = await styrmin.run_job("succeed")
        run_id = str((await styrmin.task(task.id)).run_id)
        path = f"/stafett/api/v1/runs/{run_id}"
        for name, token in tokens.items():
            client.headers["Authorization"] = f"Bearer {token}"
            view = await client.get(path)
            listed = await client.get("/stafett/api/v1/runs")
            cancel = await client.post(f"{path}/cancel", json={})

            is_admin = name == Role.ADMIN.name
            assert view.status_code == (200 if is_admin else 403), name
            assert (run_id in listed.text) is is_admin, name
            assert cancel.status_code == 403, name


async def test_an_agent_with_a_wrong_token_receives_no_work(styrmin: Styrmin) -> None:
    """The next agent with the right token executes the job that waited."""
    styrmin.token_file.write_text("not-the-token")
    async with styrmin.workflows():
        refused = styrmin.start_agent()
        task = await styrmin.run_job("succeed")

        async def _operation_waits() -> bool:
            operations = await styrmin.operations(task)
            return [o.state for o in operations] == [RunState.PENDING]

        await eventually(_operation_waits, "the operation to be queued")
        assert refused.poll() is None
        assert styrmin.executed() == []
        assert (await styrmin.operations(task))[0].queue == AGENT_QUEUE

        styrmin.stop_agents()
        styrmin.token_file.write_text(AGENT_TOKEN)
        styrmin.start_agent()
        assert (await styrmin.ended(task)).status is TaskStatus.SUCCESS
