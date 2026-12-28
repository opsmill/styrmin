"""The cutover from the agent's Prefect worker at server start (specs/agent-without-prefect T090, research R12).

The server removes ``user-work-pool`` and its deployments, and fails with
``AGENT_CUTOVER`` each running task whose flow waits on an unfinished run of
that pool. A second start finds nothing and changes nothing.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from prefect.exceptions import ObjectNotFound
from sqlalchemy import update

from styrmin_backend.db.models import Task as TaskModel
from styrmin_backend.db.models import TaskStatus as TaskStatusModel
from styrmin_backend.domain.models import TaskStatus
from styrmin_backend.services.tasks import AGENT_CUTOVER_MESSAGE, fail_tasks_at_cutover
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from styrmin_backend.workflows import manager as manager_module
from styrmin_backend.workflows.manager import PrefectManager
from styrmin_backend.workflows.models import USER_WORK_POOL_NAME
from tests.helpers.unit_of_work import yield_unit_of_work
from tests.unit.steps.conftest import (  # noqa: F401 - pytest fixtures
    Parents,
    database_url,
    parents,
    session,
    uow,
)

# fail_tasks_at_cutover ---------------------------------------------------------


async def _set_running(
    unit_of_work: SqlModelUnitOfWork, task_id: UUID, flow_run_id: UUID | None = None
) -> None:
    await unit_of_work.session.exec(  # type: ignore[call-overload]
        update(TaskModel)
        .where(TaskModel.id == task_id)  # type: ignore[arg-type]
        .values(status=TaskStatusModel.RUNNING, prefect_flow_run_id=flow_run_id)
    )
    await unit_of_work.session.commit()


async def test_a_task_found_by_its_flow_run_fails_once_with_agent_cutover(
    uow: SqlModelUnitOfWork,  # noqa: F811
    parents: Parents,  # noqa: F811
) -> None:
    flow_run_id = uuid4()
    await _set_running(uow, parents.task.id, flow_run_id)
    await _set_running(uow, parents.other_task.id)

    failed = await fail_tasks_at_cutover(
        task_ids=[], prefect_flow_run_ids=[flow_run_id], uow=uow
    )
    again = await fail_tasks_at_cutover(
        task_ids=[], prefect_flow_run_ids=[flow_run_id], uow=uow
    )

    assert (failed, again) == ([parents.task.id], [])
    async with uow:
        task = await uow.tasks.find(parents.task.id)
        other = await uow.tasks.find(parents.other_task.id)
    assert task is not None and other is not None
    assert task.status is TaskStatus.FAILED
    assert task.message == AGENT_CUTOVER_MESSAGE
    assert task.message.startswith("AGENT_CUTOVER: ")
    assert other.status is TaskStatus.RUNNING


async def test_a_task_found_by_its_id_fails_and_a_finished_task_is_left_alone(
    uow: SqlModelUnitOfWork,  # noqa: F811
    parents: Parents,  # noqa: F811
) -> None:
    await _set_running(uow, parents.task.id)

    failed = await fail_tasks_at_cutover(
        task_ids=[parents.task.id, parents.other_task.id],
        prefect_flow_run_ids=[],
        uow=uow,
    )

    # other_task is PENDING, not RUNNING: it waits on no flow run of the pool.
    assert failed == [parents.task.id]
    async with uow:
        other = await uow.tasks.find(parents.other_task.id)
    assert other is not None and other.status is TaskStatus.PENDING


# PrefectManager.cutover_user_work_pool ----------------------------------------


def _flow_run(
    *,
    env_task_id: str | None = None,
    parameter_task_id: Any = None,
    parent_task_run_id: UUID | None = None,
) -> SimpleNamespace:
    env = {"STYRMIN_TASK_ID": env_task_id} if env_task_id else {}
    parameters = {"task_id": parameter_task_id} if parameter_task_id else {}
    return SimpleNamespace(
        job_variables={"env": env},
        parameters=parameters,
        parent_task_run_id=parent_task_run_id,
    )


class FakePrefect:
    """The flow runs, task runs, deployments and pool of ``user-work-pool``."""

    def __init__(self) -> None:
        self.flow_runs: list[SimpleNamespace] = []
        self.task_runs: dict[UUID, UUID] = {}
        self.deployments: list[UUID] = []
        self.pool_exists = True
        self.deleted_deployments: list[UUID] = []
        self.deleted_pools: list[str] = []

    async def read_flow_runs(self, *, offset: int, limit: int, **_: Any) -> list:
        return self.flow_runs[offset : offset + limit]

    async def read_task_run(self, task_run_id: UUID) -> SimpleNamespace:
        if task_run_id not in self.task_runs:
            raise ObjectNotFound(http_exc=Exception("not found"))
        return SimpleNamespace(flow_run_id=self.task_runs[task_run_id])

    async def read_deployments(self, *, limit: int, **_: Any) -> list:
        return [SimpleNamespace(id=d) for d in self.deployments[:limit]]

    async def delete_deployment(self, deployment_id: UUID) -> None:
        self.deployments.remove(deployment_id)
        self.deleted_deployments.append(deployment_id)

    async def delete_work_pool(self, name: str) -> None:
        if not self.pool_exists:
            raise ObjectNotFound(http_exc=Exception("not found"))
        self.pool_exists = False
        self.deleted_pools.append(name)


@pytest.fixture
def fail_tasks(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    fail = AsyncMock(return_value=[])
    monkeypatch.setattr(manager_module, "fail_tasks_at_cutover", fail)
    monkeypatch.setattr(
        manager_module, "get_unit_of_work", yield_unit_of_work(MagicMock())
    )
    monkeypatch.setattr(manager_module, "get_run_logger", lambda: MagicMock())
    return fail


async def _cutover(prefect: FakePrefect) -> None:
    await PrefectManager.cutover_user_work_pool.fn(
        PrefectManager.__new__(PrefectManager), client=prefect
    )


async def test_cutover_fails_the_waiting_tasks_and_removes_the_pool(
    fail_tasks: AsyncMock,
) -> None:
    by_env, by_parameter, waiting_flow_run = uuid4(), uuid4(), uuid4()
    parent_task_run = uuid4()
    prefect = FakePrefect()
    prefect.flow_runs = [
        _flow_run(env_task_id=str(by_env)),
        _flow_run(parameter_task_id=str(by_parameter)),
        _flow_run(parameter_task_id="not-a-uuid"),
        _flow_run(parent_task_run_id=parent_task_run),
        _flow_run(parent_task_run_id=uuid4()),  # its task run no longer exists
    ]
    prefect.task_runs = {parent_task_run: waiting_flow_run}
    deployments = [uuid4() for _ in range(3)]
    prefect.deployments = list(deployments)

    await _cutover(prefect)

    fail_tasks.assert_awaited_once()
    kwargs = fail_tasks.await_args.kwargs
    assert sorted(kwargs["task_ids"]) == sorted([by_env, by_parameter])
    assert kwargs["prefect_flow_run_ids"] == [waiting_flow_run]
    assert prefect.deleted_deployments == deployments
    assert prefect.deleted_pools == [USER_WORK_POOL_NAME]


async def test_cutover_reads_every_page_of_flow_runs(
    fail_tasks: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manager_module, "_CUTOVER_PAGE_SIZE", 2)
    task_ids = [uuid4() for _ in range(5)]
    prefect = FakePrefect()
    prefect.flow_runs = [_flow_run(env_task_id=str(t)) for t in task_ids]
    prefect.deployments = [uuid4() for _ in range(5)]

    await _cutover(prefect)

    assert sorted(fail_tasks.await_args.kwargs["task_ids"]) == sorted(task_ids)
    assert prefect.deployments == []


async def test_a_second_cutover_changes_nothing(fail_tasks: AsyncMock) -> None:
    prefect = FakePrefect()
    prefect.pool_exists = False

    await _cutover(prefect)

    fail_tasks.assert_awaited_once_with(
        task_ids=[], prefect_flow_run_ids=[], uow=fail_tasks.await_args.kwargs["uow"]
    )
    assert prefect.deleted_deployments == []
    assert prefect.deleted_pools == []
