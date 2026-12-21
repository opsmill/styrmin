"""Agent operation storage: creation, claim, lease, completion and sweeper reads (research R1, R3, R5)."""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pydantic
import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import AGENT_OPERATION_PARENT_ENDED, AgentOperation
from styrmin_backend.db.models import AgentOperationKind as KindModel
from styrmin_backend.db.models import AgentOperationRecovery as RecoveryModel
from styrmin_backend.db.models import AgentOperationStatus as StatusModel
from styrmin_backend.domain.agent_operations import (
    AgentOperationErrorCode,
    AgentOperationKind,
)
from styrmin_backend.domain.models import StepParent
from styrmin_backend.repository.agent_operation import (
    CLAIM_DEADLINE_SECONDS,
    LEASE_SECONDS,
    SQLModelAgentOperationRepository,
)
from styrmin_backend.repository.db_clock import db_now_plus
from styrmin_backend.services.exceptions import ValidationError
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.unit.steps.conftest import Parents


def _utc_delta(later, earlier) -> timedelta:  # noqa: ANN001 - datetimes from either backend
    # SQLite returns naive datetimes; every stored time is UTC.
    return later.replace(tzinfo=None) - earlier.replace(tzinfo=None)


async def _update_instance(
    repository: SQLModelAgentOperationRepository,
    parents: Parents,
    *,
    child: bool = False,
) -> AgentOperation:
    return await repository.create(
        kind=AgentOperationKind.UPDATE_INSTANCE,
        arguments={"instance_id": str(parents.instance_id)},
        deployment_id=parents.deployment_id,
        parent=StepParent.of_task(parents.task.id),
        counts_toward_capacity=not child,
    )


async def _velero_backup(
    repository: SQLModelAgentOperationRepository, parents: Parents
) -> AgentOperation:
    return await repository.create(
        kind=AgentOperationKind.VELERO_BACKUP,
        arguments={
            "backup_id": str(parents.backup_id),
            "velero_backup_name": "backup-1",
            "velero_namespace": "velero",
        },
        deployment_id=parents.deployment_id,
        parent=StepParent.of_backup(parents.backup_id),
    )


async def _expire_lease(uow: SqlModelUnitOfWork, operation_id: UUID) -> None:
    await uow.session.exec(
        update(AgentOperation)
        .where(AgentOperation.id == operation_id)  # type: ignore[arg-type]
        .values(lease_expires_at=db_now_plus(-1))
    )


async def _pass_claim_deadline(uow: SqlModelUnitOfWork, operation_id: UUID) -> None:
    await uow.session.exec(
        update(AgentOperation)
        .where(AgentOperation.id == operation_id)  # type: ignore[arg-type]
        .values(claim_deadline=db_now_plus(-1))
    )


async def test_create_validates_arguments_and_sets_the_fixed_fields(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = await _velero_backup(uow.agent_operations, parents)

    assert operation.status == StatusModel.PENDING
    assert operation.kind == KindModel.VELERO_BACKUP
    assert operation.recovery == RecoveryModel.RESUME
    assert operation.attempt == 1
    assert operation.counts_toward_capacity is True
    assert operation.backup_id == parents.backup_id
    assert operation.task_id is None
    assert operation.arguments["backup_id"] == str(parents.backup_id)
    assert operation.arguments["timeout"] == 3600
    assert operation.created_at is not None
    deadline = _utc_delta(operation.claim_deadline, operation.created_at)
    assert abs(deadline - timedelta(seconds=CLAIM_DEADLINE_SECONDS)) < timedelta(
        seconds=2
    )


async def test_create_refuses_arguments_that_carry_material(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    # Arguments hold ids only; a context field is refused (FR-017, critique E2).
    with pytest.raises(pydantic.ValidationError):
        await uow.agent_operations.create(
            kind=AgentOperationKind.UPDATE_INSTANCE,
            arguments={"instance_id": str(parents.instance_id), "context": {}},
            deployment_id=parents.deployment_id,
            parent=StepParent.of_task(parents.task.id),
        )


async def test_an_operation_has_at_most_one_parent(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    uow.session.add(
        AgentOperation(
            kind=KindModel.UPDATE_INSTANCE,
            arguments={},
            recovery=RecoveryModel.FAIL,
            task_id=parents.task.id,
            backup_id=parents.backup_id,
            claim_deadline=db_now_plus(600),  # type: ignore[arg-type]
        )
    )
    with pytest.raises(IntegrityError, match="ck_agentoperation_at_most_one_parent"):
        await uow.session.flush()


_LEASE = {"lease_id": uuid4(), "lease_expires_at": db_now_plus(LEASE_SECONDS)}
_FINISHED = {"finished_at": db_now_plus(0)}


@pytest.mark.parametrize(
    ("status", "fields", "constraint"),
    [
        pytest.param(
            StatusModel.RUNNING,
            {"lease_expires_at": db_now_plus(LEASE_SECONDS)},
            "ck_agentoperation_lease_id",
            id="running-without-lease-id",
        ),
        pytest.param(
            StatusModel.RUNNING,
            {"lease_id": uuid4()},
            "ck_agentoperation_lease_expiry",
            id="running-without-lease-expiry",
        ),
        pytest.param(
            StatusModel.RUNNING,
            {**_LEASE, **_FINISHED},
            "ck_agentoperation_finished_at",
            id="running-with-finish-time",
        ),
        pytest.param(
            StatusModel.PENDING,
            {"lease_id": uuid4()},
            "ck_agentoperation_lease_id",
            id="pending-with-lease-id",
        ),
        pytest.param(
            StatusModel.PENDING,
            {"lease_expires_at": db_now_plus(LEASE_SECONDS)},
            "ck_agentoperation_lease_expiry",
            id="pending-with-lease-expiry",
        ),
        pytest.param(
            StatusModel.PENDING,
            {"result": {}},
            "ck_agentoperation_result",
            id="pending-with-result",
        ),
        pytest.param(
            StatusModel.PENDING,
            {"error": "boom"},
            "ck_agentoperation_error",
            id="pending-with-error",
        ),
        pytest.param(
            StatusModel.SUCCEEDED,
            {"result": {}},
            "ck_agentoperation_finished_at",
            id="succeeded-without-finish-time",
        ),
        pytest.param(
            StatusModel.SUCCEEDED,
            {**_FINISHED},
            "ck_agentoperation_result",
            id="succeeded-without-result",
        ),
        pytest.param(
            StatusModel.SUCCEEDED,
            {**_FINISHED, "result": {}, "error_code": "HANDLER_ERROR"},
            "ck_agentoperation_error",
            id="succeeded-with-error-code",
        ),
        pytest.param(
            StatusModel.SUCCEEDED,
            {
                **_FINISHED,
                "result": {},
                "lease_expires_at": db_now_plus(LEASE_SECONDS),
            },
            "ck_agentoperation_lease_expiry",
            id="succeeded-with-lease-expiry",
        ),
        pytest.param(
            StatusModel.FAILED,
            {"error_code": "HANDLER_ERROR"},
            "ck_agentoperation_finished_at",
            id="failed-without-finish-time",
        ),
        pytest.param(
            StatusModel.FAILED,
            {**_FINISHED},
            "ck_agentoperation_error",
            id="failed-without-error-code",
        ),
        pytest.param(
            StatusModel.FAILED,
            {**_FINISHED, "error_code": "HANDLER_ERROR", "result": {}},
            "ck_agentoperation_result",
            id="failed-with-result",
        ),
        pytest.param(
            StatusModel.FAILED,
            {**_FINISHED, "error_code": "PARENT_ENDED", "lease_id": uuid4()},
            "ck_agentoperation_lease_id",
            id="failed-with-lease-id",
        ),
        pytest.param(
            StatusModel.FAILED,
            {
                **_FINISHED,
                "error_code": "AGENT_LOST",
                "lease_expires_at": db_now_plus(LEASE_SECONDS),
            },
            "ck_agentoperation_lease_expiry",
            id="failed-not-parent-ended-with-lease-expiry",
        ),
    ],
)
async def test_the_database_refuses_impossible_status_combinations(
    uow: SqlModelUnitOfWork,
    parents: Parents,
    status: StatusModel,
    fields: dict,
    constraint: str,
) -> None:
    # The repository never writes these; the check constraints make sure
    # nothing else does either (review finding type H1).
    uow.session.add(
        AgentOperation(
            kind=KindModel.UPDATE_INSTANCE,
            arguments={},
            recovery=RecoveryModel.FAIL,
            task_id=parents.task.id,
            deployment_id=parents.deployment_id,
            claim_deadline=db_now_plus(600),  # type: ignore[arg-type]
            status=status,
            **fields,
        )
    )
    with pytest.raises(IntegrityError, match=constraint):
        await uow.session.flush()


async def test_only_a_parent_ended_failure_keeps_its_lease_expiry(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    operation = AgentOperation(
        kind=KindModel.UPDATE_INSTANCE,
        arguments={},
        recovery=RecoveryModel.FAIL,
        task_id=parents.task.id,
        deployment_id=parents.deployment_id,
        claim_deadline=db_now_plus(600),  # type: ignore[arg-type]
        status=StatusModel.FAILED,
        error_code="PARENT_ENDED",
        lease_expires_at=db_now_plus(LEASE_SECONDS),  # type: ignore[arg-type]
        **_FINISHED,
    )
    uow.session.add(operation)
    await uow.session.flush()


def test_the_parent_ended_code_in_the_constraint_matches_the_domain_code() -> None:
    assert AGENT_OPERATION_PARENT_ENDED == AgentOperationErrorCode.PARENT_ENDED.value


async def test_claim_returns_children_always_and_top_level_up_to_capacity(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    top_level = {
        (await _update_instance(repository, parents)).id,
        (await _update_instance(repository, parents)).id,
    }
    child = await _update_instance(repository, parents, child=True)

    claimed = await repository.claim(top_level_capacity=0, holder="agent-0")
    assert [operation.id for operation in claimed] == [child.id]

    claimed = await repository.claim(top_level_capacity=1, holder="agent-0")
    assert len(claimed) == 1
    operation = claimed[0]
    assert operation.status == StatusModel.RUNNING
    assert operation.lease_id is not None
    assert operation.lease_holder == "agent-0"
    assert operation.claimed_at is not None
    assert operation.lease_expires_at is not None
    lease = _utc_delta(operation.lease_expires_at, operation.claimed_at)
    assert abs(lease - timedelta(seconds=LEASE_SECONDS)) < timedelta(seconds=2)
    # Created in one transaction, the two top-level rows share their creation
    # time; a second claim takes the other one, then none is left.
    second = await repository.claim(top_level_capacity=5, holder="agent-0")
    assert len(second) == 1
    assert {operation.id, second[0].id} == top_level
    assert await repository.claim(top_level_capacity=5, holder="agent-0") == []


async def test_renew_extends_only_a_valid_lease(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    await _update_instance(repository, parents)
    [operation] = await repository.claim(top_level_capacity=1, holder="agent-0")
    assert operation.lease_id is not None

    assert await repository.renew(operation.id, uuid4()) is None
    renewed = await repository.renew(operation.id, operation.lease_id)
    assert renewed is not None

    await _expire_lease(uow, operation.id)
    assert await repository.renew(operation.id, operation.lease_id) is None


async def test_complete_validates_the_result_and_clears_the_lease(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    await _velero_backup(repository, parents)
    [operation] = await repository.claim(top_level_capacity=1, holder="agent-0")
    lease_id = operation.lease_id
    assert lease_id is not None

    with pytest.raises(pydantic.ValidationError):
        await repository.complete(
            operation.id, lease_id, succeeded=True, result={"unknown": 1}
        )
    completed = await repository.complete(
        operation.id,
        lease_id,
        succeeded=True,
        result={"phase": "Completed", "volume_bytes": 42},
    )

    assert completed is not None
    assert completed.status == StatusModel.SUCCEEDED
    assert completed.result == {
        "phase": "Completed",
        "volume_bytes": 42,
        "failure_reason": None,
        "expiration": None,
    }
    assert completed.finished_at is not None
    assert completed.lease_id is None
    assert completed.lease_expires_at is None
    # A late request under the old lease is refused (FR-018).
    assert await repository.renew(operation.id, lease_id) is None
    assert await repository.complete(operation.id, lease_id, succeeded=False) is None


async def test_complete_with_an_error_defaults_to_handler_error(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    await _update_instance(repository, parents)
    [operation] = await repository.claim(top_level_capacity=1, holder="agent-0")
    assert operation.lease_id is not None

    failed = await repository.complete(
        operation.id, operation.lease_id, succeeded=False, error="boom"
    )

    assert failed is not None
    assert failed.status == StatusModel.FAILED
    assert failed.error_code == "HANDLER_ERROR"
    assert failed.error == "boom"


async def test_record_checkpoint_accepts_only_the_kinds_checkpoints(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    await _velero_backup(repository, parents)
    [operation] = await repository.claim(top_level_capacity=1, holder="agent-0")
    assert operation.lease_id is not None

    with pytest.raises(ValidationError, match="restore_created"):
        await repository.record_checkpoint(
            operation.id, operation.lease_id, "restore_created"
        )
    recorded = await repository.record_checkpoint(
        operation.id, operation.lease_id, "backup_create_requested"
    )
    assert recorded is not None
    assert recorded.checkpoint == "backup_create_requested"
    assert await repository.record_checkpoint(operation.id, uuid4(), "x") is None


async def test_expired_resumable_operation_is_requeued_up_to_three_attempts(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    created = await _velero_backup(repository, parents)

    for attempt in (1, 2, 3):
        [operation] = await repository.claim(top_level_capacity=1, holder="agent-0")
        assert operation.id == created.id
        assert operation.attempt == attempt
        assert operation.lease_id is not None
        await repository.record_checkpoint(
            operation.id, operation.lease_id, "backup_created"
        )
        await _expire_lease(uow, operation.id)
        [expired] = await repository.list_expired()
        assert expired.id == created.id
        requeued = await repository.requeue_for_resume(expired)
        assert requeued is (attempt < 3)

    assert expired.status == StatusModel.RUNNING
    assert await repository.fail(expired, "AGENT_LOST", "agent lost") is True
    assert expired.status == StatusModel.FAILED
    assert expired.error_code == "AGENT_LOST"
    assert expired.checkpoint == "backup_created"
    assert await repository.list_expired() == []


async def test_requeue_keeps_the_checkpoint_and_restarts_the_claim_deadline(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    await _velero_backup(repository, parents)
    [operation] = await repository.claim(top_level_capacity=1, holder="agent-0")
    assert operation.lease_id is not None
    await repository.record_checkpoint(
        operation.id, operation.lease_id, "backup_create_requested"
    )
    await _expire_lease(uow, operation.id)
    [expired] = await repository.list_expired()

    assert await repository.requeue_for_resume(expired) is True

    assert expired.status == StatusModel.PENDING
    assert expired.checkpoint == "backup_create_requested"
    assert expired.lease_id is None
    assert expired.lease_expires_at is None
    assert expired.claim_deadline.replace(tzinfo=None) > (
        expired.created_at.replace(tzinfo=None)  # type: ignore[union-attr]
    )


async def test_an_operation_that_cannot_resume_is_not_requeued(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    await _update_instance(repository, parents)
    [operation] = await repository.claim(top_level_capacity=1, holder="agent-0")
    await _expire_lease(uow, operation.id)
    [expired] = await repository.list_expired()

    assert await repository.requeue_for_resume(expired) is False
    assert expired.status == StatusModel.RUNNING


async def test_unclaimed_operation_past_its_deadline_is_listed(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    waiting = await _update_instance(repository, parents)
    late = await _update_instance(repository, parents)
    await _pass_claim_deadline(uow, late.id)

    [listed] = await repository.list_unclaimed_past_deadline()

    assert listed.id == late.id
    assert await repository.fail(listed, "AGENT_UNAVAILABLE") is True
    assert await repository.list_unclaimed_past_deadline() == []
    reloaded = await repository.get(waiting.id)
    assert reloaded is not None and reloaded.status == StatusModel.PENDING


async def test_fail_non_terminal_for_parent_fails_only_that_parents_open_work(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    repository = uow.agent_operations
    running = await _update_instance(repository, parents)
    [claimed] = await repository.claim(top_level_capacity=1, holder="agent-0")
    assert claimed.id == running.id
    finished = await _update_instance(repository, parents)
    [finished_claim] = await repository.claim(top_level_capacity=1, holder="agent-0")
    assert finished_claim.id == finished.id and finished_claim.lease_id is not None
    await repository.complete(
        finished_claim.id, finished_claim.lease_id, succeeded=True
    )
    pending = await _update_instance(repository, parents)
    other_parent = await _velero_backup(repository, parents)

    failed = await repository.fail_non_terminal_for_parent(
        StepParent.of_task(parents.task.id)
    )

    assert {operation.id for operation in failed} == {running.id, pending.id}
    for operation in failed:
        assert operation.status == StatusModel.FAILED
        assert operation.error_code == "PARENT_ENDED"
        assert operation.lease_id is None
        # Only the operation the agent may still run keeps its lease expiry.
        assert (operation.lease_expires_at is not None) == (operation.id == running.id)
    untouched = await repository.get(other_parent.id)
    assert untouched is not None and untouched.status == StatusModel.PENDING
    done = await repository.get(finished.id)
    assert done is not None and done.status == StatusModel.SUCCEEDED


async def test_two_agents_never_claim_the_same_operation(
    database_url: str, uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    if not database_url.startswith("postgresql"):
        pytest.skip("SKIP LOCKED needs PostgreSQL")
    repository = uow.agent_operations
    created = {(await _update_instance(repository, parents)).id for _ in range(2)}
    await uow.commit()

    engine = create_async_engine(database_url)
    try:
        async with (
            AsyncSession(engine, expire_on_commit=False) as first,
            AsyncSession(engine, expire_on_commit=False) as second,
        ):
            first_claim, second_claim = await asyncio.gather(
                SQLModelAgentOperationRepository(first).claim(1, "agent-a"),
                SQLModelAgentOperationRepository(second).claim(1, "agent-b"),
            )
            # Both transactions still hold their row locks: a third claim gets nothing.
            async with AsyncSession(engine) as third:
                assert await SQLModelAgentOperationRepository(third).claim(5, "c") == []
            await first.commit()
            await second.commit()
    finally:
        await engine.dispose()

    claimed = [operation.id for operation in first_claim + second_claim]
    assert len(claimed) == 2
    assert set(claimed) == created
