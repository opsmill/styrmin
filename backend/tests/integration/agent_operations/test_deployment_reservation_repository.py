"""Deployment reservation storage: one holder per deployment, released once settled (research R4, critique E1)."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession
from tests.integration.steps.conftest import Parents

from styrmin_backend.db.models import Backup, BackupStatus, TaskStatus
from styrmin_backend.db.models import DeploymentReservationHolderKind as HolderKind
from styrmin_backend.db.models import Task as TaskModel
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import StepParent
from styrmin_backend.repository.deployment_reservation import (
    SQLModelDeploymentReservationRepository,
)
from styrmin_backend.services.exceptions import DeploymentBusyError
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from styrmin_backend.orchestration.run_context import deployment_resource
from styrmin_backend.orchestration.tasks import Workflow, tasks
from tests.helpers.orchestration import (
    RUNS,
    ClaimedOperation,
    agent_claims,
    start_operation,
)


async def _set_task_status(
    uow: SqlModelUnitOfWork, parents: Parents, status: TaskStatus
) -> None:
    task = await uow.session.get(TaskModel, parents.task.id)
    assert task is not None
    task.status = status
    await uow.session.flush()


async def test_a_second_holder_gets_deployment_busy_naming_the_first(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.deployment_reservations
    await repository.acquire(parents.deployment_id, HolderKind.TASK, parents.task.id)

    with pytest.raises(DeploymentBusyError) as raised:
        await repository.acquire(
            parents.deployment_id, HolderKind.RESTORE, parents.restore_id
        )

    error = raised.value
    assert error.error_code == "DEPLOYMENT_BUSY"
    assert error.holder_kind == "task"
    assert error.holder_id == str(parents.task.id)
    assert error.work == "upgrade_instance"
    assert str(parents.task.id) in str(error)
    assert "upgrade_instance" in str(error)
    # The savepoint kept the caller's transaction usable, and the first holder stays.
    reservation = await repository.get(parents.deployment_id)
    assert reservation is not None
    assert reservation.holder_id == parents.task.id


async def test_reservation_is_kept_while_the_holder_runs(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.deployment_reservations
    await repository.acquire(parents.deployment_id, HolderKind.TASK, parents.task.id)

    assert await repository.release_if_settled(parents.deployment_id) is False
    assert await repository.list_inactive() == []
    assert await repository.get(parents.deployment_id) is not None


async def _workflow_with_an_operation(
    uow: SqlModelUnitOfWork, parents: Parents
) -> tuple[str, ClaimedOperation]:
    """A workflow of ``parents.task`` that waits for an operation of the agent."""
    workflow = await tasks.start(
        Workflow.APPLY_STATE.task,
        task_id=parents.task.id,
        deployment_id=parents.deployment_id,
        new_instance_id=parents.instance_id,
        resource=deployment_resource(parents.deployment_id),
        session=uow.session,
    )
    await uow.commit()
    operation_id = await start_operation(
        uow,
        AgentOperationKind.UPDATE_INSTANCE,
        {"instance_id": str(parents.instance_id)},
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
    )
    await uow.session.exec(
        update(RUNS).where(RUNS.c.id == str(operation_id)).values(parent_id=workflow.id)
    )
    await uow.commit()
    operation = await agent_claims()
    assert operation is not None and operation.id == operation_id
    return workflow.id, operation


async def test_reservation_is_kept_while_an_operation_outlives_its_ended_holder(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    # Critique E1/E10: the task failed, but the agent still runs an operation
    # on the deployment, so a new request must not start yet.
    repository = uow.deployment_reservations
    await repository.acquire(parents.deployment_id, HolderKind.TASK, parents.task.id)
    _, operation = await _workflow_with_an_operation(uow, parents)
    await _set_task_status(uow, parents, TaskStatus.FAILED)
    await uow.commit()

    assert await repository.release_if_settled(parents.deployment_id) is False
    assert await repository.list_inactive() == []
    await uow.commit()

    await operation.complete()

    assert await repository.list_inactive() == [parents.deployment_id]
    assert await repository.release_if_settled(parents.deployment_id) is True
    assert await repository.get(parents.deployment_id) is None
    # Free again: a new holder can reserve the deployment.
    await repository.acquire(
        parents.deployment_id, HolderKind.TASK, parents.other_task.id
    )


async def test_a_holder_without_a_run_is_listed_once_it_is_old_enough(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.deployment_reservations
    await repository.acquire(parents.deployment_id, HolderKind.TASK, parents.task.id)
    await uow.commit()

    assert await repository.list_holders_without_run(60) == []
    [orphan] = await repository.list_holders_without_run(0)
    assert orphan.holder_id == parents.task.id


async def test_a_holder_whose_workflow_waits_to_start_is_not_listed(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.deployment_reservations
    await repository.acquire(parents.deployment_id, HolderKind.TASK, parents.task.id)
    await uow.commit()
    await _workflow_with_an_operation(uow, parents)

    assert await repository.list_holders_without_run(0) == []


async def test_reservation_of_a_finished_backup_is_releasable(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.deployment_reservations
    await repository.acquire(
        parents.deployment_id, HolderKind.BACKUP, parents.backup_id
    )
    backup = await uow.session.get(Backup, parents.backup_id)
    assert backup is not None
    backup.status = BackupStatus.IN_PROGRESS
    await uow.session.flush()
    assert await repository.release_if_settled(parents.deployment_id) is False

    backup.status = BackupStatus.FAILED
    await uow.session.flush()
    assert await repository.release_if_settled(parents.deployment_id) is True


async def test_reservation_of_a_missing_holder_is_releasable(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.deployment_reservations
    await repository.acquire(parents.deployment_id, HolderKind.TASK, uuid4())

    assert await repository.release_if_settled(parents.deployment_id) is True


async def test_concurrent_acquires_have_exactly_one_winner(
    database_url: str, uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    if not database_url.startswith("postgresql"):
        pytest.skip("concurrent transactions need PostgreSQL")
    await uow.commit()

    engine = create_async_engine(database_url)
    try:
        async with (
            AsyncSession(engine, expire_on_commit=False) as winner,
            AsyncSession(engine, expire_on_commit=False) as loser,
        ):
            await SQLModelDeploymentReservationRepository(winner).acquire(
                parents.deployment_id, HolderKind.TASK, parents.task.id
            )
            # The loser's insert waits on the winner's uncommitted row.
            losing = asyncio.create_task(
                SQLModelDeploymentReservationRepository(loser).acquire(
                    parents.deployment_id, HolderKind.RESTORE, parents.restore_id
                )
            )
            await asyncio.sleep(0.5)
            assert not losing.done()
            await winner.commit()

            with pytest.raises(DeploymentBusyError) as raised:
                await losing
            assert raised.value.holder_id == str(parents.task.id)
            await loser.rollback()
    finally:
        await engine.dispose()
