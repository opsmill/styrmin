"""Deployment reservation storage: one holder per deployment, released once settled (research R4, critique E1)."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import AgentOperation, Backup, BackupStatus
from styrmin_backend.db.models import DeploymentReservationHolderKind as HolderKind
from styrmin_backend.db.models import Task as TaskModel
from styrmin_backend.db.models import TaskStatus
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import StepParent
from styrmin_backend.repository.db_clock import db_now_plus
from styrmin_backend.repository.deployment_reservation import (
    SQLModelDeploymentReservationRepository,
)
from styrmin_backend.services.exceptions import DeploymentBusyError
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.unit.steps.conftest import Parents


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
    assert await repository.list_releasable() == []
    assert await repository.get(parents.deployment_id) is not None


async def test_reservation_is_kept_while_an_operation_outlives_its_ended_holder(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    # Critique E1/E10: the task failed, but the agent still runs an operation
    # on the deployment, so a new request must not start yet.
    repository = uow.deployment_reservations
    await repository.acquire(parents.deployment_id, HolderKind.TASK, parents.task.id)
    await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments={"instance_id": str(parents.instance_id)},
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
    )
    [running] = await uow.agent_operations.claim(1, "agent-0")
    await _set_task_status(uow, parents, TaskStatus.FAILED)

    assert await repository.release_if_settled(parents.deployment_id) is False
    assert await repository.list_releasable() == []

    assert running.lease_id is not None
    await uow.agent_operations.complete(running.id, running.lease_id, succeeded=False)

    assert await repository.list_releasable() == [parents.deployment_id]
    assert await repository.release_if_settled(parents.deployment_id) is True
    assert await repository.get(parents.deployment_id) is None
    # Free again: a new holder can reserve the deployment.
    await repository.acquire(
        parents.deployment_id, HolderKind.TASK, parents.other_task.id
    )


async def _reserve_with_a_running_operation(
    uow: SqlModelUnitOfWork, parents: Parents
) -> AgentOperation:
    await uow.deployment_reservations.acquire(
        parents.deployment_id, HolderKind.TASK, parents.task.id
    )
    await uow.agent_operations.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments={"instance_id": str(parents.instance_id)},
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
    )
    [running] = await uow.agent_operations.claim(1, "agent-0")
    await _set_task_status(uow, parents, TaskStatus.FAILED)
    return running


async def test_a_parent_ended_failure_keeps_the_reservation_until_its_lease_expires(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    # Critique E1/E10, review finding type H2: the operation is failed, but
    # the agent may still run it until its former lease expires.
    repository = uow.deployment_reservations
    running = await _reserve_with_a_running_operation(uow, parents)

    [failed] = await uow.agent_operations.fail_non_terminal_for_parent(
        StepParent.of_task(parents.task.id)
    )
    assert failed.error_code == "PARENT_ENDED"
    assert failed.lease_id is None
    assert failed.lease_expires_at is not None
    assert await repository.release_if_settled(parents.deployment_id) is False

    await uow.session.exec(
        update(AgentOperation)
        .where(AgentOperation.id == running.id)  # type: ignore[arg-type]
        .values(lease_expires_at=db_now_plus(-1))
    )
    assert await repository.release_if_settled(parents.deployment_id) is True


@pytest.mark.parametrize("error_code", ["AGENT_LOST", "RECOVERY_AMBIGUOUS"])
async def test_a_failure_with_another_code_clears_the_lease_and_releases(
    uow: SqlModelUnitOfWork, parents: Parents, error_code: str
) -> None:
    repository = uow.deployment_reservations
    running = await _reserve_with_a_running_operation(uow, parents)

    assert await uow.agent_operations.fail(running, error_code) is True
    failed = await uow.agent_operations.get(running.id)
    assert failed is not None
    assert failed.lease_id is None and failed.lease_expires_at is None
    assert await repository.release_if_settled(parents.deployment_id) is True


async def test_an_agent_reported_failure_clears_the_lease_and_releases(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.deployment_reservations
    running = await _reserve_with_a_running_operation(uow, parents)
    assert running.lease_id is not None

    failed = await uow.agent_operations.complete(
        running.id, running.lease_id, succeeded=False, error_code="HANDLER_ERROR"
    )
    assert failed is not None
    assert failed.lease_id is None and failed.lease_expires_at is None
    assert await repository.release_if_settled(parents.deployment_id) is True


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
