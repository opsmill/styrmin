"""Propagation tests for the ``createRestore`` mutation.

Assertions read back through a second session bound to the same engine, so the
values must have been committed rather than served from the seeding session.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import graphql
import pytest
from graphql.language import (
    ArgumentNode,
    FieldNode,
    NameNode,
    OperationDefinitionNode,
    StringValueNode,
)
from httpx import AsyncClient
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import (
    Backup,
    BackupStatus,
    Deployment,
    DeploymentState,
    Restore,
    RestoreStatus,
)

from ._queries import load_query
from .conftest import gql
from .seeds import global_context_dict, seed_application_instance


async def _read_back[T](session: AsyncSession, model: type[T], row_id: UUID) -> T:
    bind = session.get_bind()
    engine = bind if isinstance(bind, AsyncEngine) else AsyncEngine(bind)
    assert isinstance(engine.sync_engine, Engine)
    async with AsyncSession(engine, expire_on_commit=False) as fresh_session:
        row = await fresh_session.get(model, row_id)
    assert row is not None
    return row


@pytest.mark.asyncio
async def test_create_restore_fails_the_restore_when_its_dispatch_fails(
    client: AsyncClient, session: AsyncSession, workflow_starter_mock, mocker
) -> None:
    """A restore whose workflow could not be dispatched is failed, not left
    PENDING: a PENDING row would hold its deployment in RESTORING, because
    agent status reports skip a deployment with a restore in flight."""
    instance = await seed_application_instance(session)
    assert instance.deployment_id is not None
    backup = Backup(
        name="restore-dispatch-seed",
        status=BackupStatus.COMPLETED,
        instance_id=instance.id,
        deployment_id=instance.deployment_id,
    )
    session.add(backup)
    await session.commit()
    # The resolver calls ``get_workflow_starter()`` directly, out of reach of the
    # fixture's dependency override.
    mocker.patch(
        "styrmin_backend.api.schema.mutation.get_workflow_starter",
        return_value=workflow_starter_mock,
    )
    workflow_starter_mock.start.side_effect = RuntimeError("the database is down")
    deployment_id = instance.deployment_id

    data = await gql(client, "create_restore", {"backupId": str(backup.id)})

    payload = data["createRestore"]
    workflow_starter_mock.start.assert_called_once()
    assert payload["status"] == RestoreStatus.FAILED.value
    assert "never dispatched" in payload["errorMessage"]
    assert "the database is down" in payload["errorMessage"]
    assert payload["completedAt"] is not None

    restore = await _read_back(session, Restore, UUID(payload["id"]))
    assert restore.status == RestoreStatus.FAILED
    assert restore.error_message == payload["errorMessage"]
    deployment = await _read_back(session, Deployment, deployment_id)
    assert deployment.status == DeploymentState.FAILED


@pytest.mark.asyncio
async def test_create_restore_into_a_deleted_deployment_is_refused(
    client: AsyncClient, session: AsyncSession, workflow_starter_mock, mocker
) -> None:
    """A deleted deployment lists its backups, but a restore into it is refused
    before any restore row is written or any workflow is dispatched."""
    instance = await seed_application_instance(session)
    deployment_id = instance.deployment_id
    assert deployment_id is not None
    deployment = await session.get(Deployment, deployment_id)
    assert deployment is not None
    deployment.status = DeploymentState.DELETED
    deployment.deleted_at = datetime(2026, 10, 8, tzinfo=UTC)
    backup = Backup(
        name="restore-deleted-seed",
        status=BackupStatus.COMPLETED,
        instance_id=instance.id,
        deployment_id=instance.deployment_id,
    )
    session.add_all([deployment, backup])
    await session.commit()
    backup_id = backup.id
    mocker.patch(
        "styrmin_backend.api.schema.mutation.get_workflow_starter",
        return_value=workflow_starter_mock,
    )

    response = await client.post(
        "/graphql",
        json={
            "query": load_query("create_restore"),
            "variables": {"backupId": str(backup_id)},
        },
    )

    [error] = response.json()["errors"]
    assert error["extensions"]["code"] == "OPERATION_DENIED", error
    assert "was deleted" in error["message"], error
    workflow_starter_mock.start.assert_not_called()
    stored = await _read_back(session, Deployment, deployment_id)
    assert stored.status == DeploymentState.DELETED
    restores = await session.exec(select(Restore).where(Restore.backup_id == backup_id))
    assert restores.all() == []


@pytest.mark.asyncio
async def test_create_restore_records_the_namespace_and_active_instance_of_the_backups_deployment(
    client: AsyncClient, session: AsyncSession, workflow_starter_mock, mocker
) -> None:
    """``createRestore`` takes only ``backupId``: the server records the
    namespace of the backup's deployment and that deployment's active
    instance, which is a later instance than the backup's when the deployment
    was upgraded since (#532, ADR-063)."""
    first = await seed_application_instance(session)
    assert first.deployment_id is not None
    deployment = await session.get(Deployment, first.deployment_id)
    assert deployment is not None
    second = await seed_application_instance(session, deployment=deployment)
    second.context = global_context_dict(deployment_id=deployment.id)
    deployment.active_application_instance_id = second.id
    backup = Backup(
        name="restore-propagation-seed",
        status=BackupStatus.COMPLETED,
        instance_id=first.id,
        deployment_id=first.deployment_id,
    )
    session.add_all([second, deployment, backup])
    await session.commit()
    deployment_id = deployment.id
    second_id = second.id
    mocker.patch(
        "styrmin_backend.api.schema.mutation.get_workflow_starter",
        return_value=workflow_starter_mock,
    )

    data = await gql(client, "create_restore", {"backupId": str(backup.id)})

    expected_namespace = f"styrmin-{deployment_id}"
    payload = data["createRestore"]
    assert payload["targetNamespace"] == expected_namespace
    assert payload["targetInstanceId"] == str(second_id)
    restore = await _read_back(session, Restore, UUID(payload["id"]))
    assert restore.target_namespace == expected_namespace
    assert restore.target_instance_id == second_id
    workflow_starter_mock.start.assert_called_once()
    parameters = workflow_starter_mock.start.call_args.kwargs["inputs"]
    assert parameters["target_namespace"] == expected_namespace


def _create_restore_with_argument(name: str, value: str) -> str:
    """Return the ``create_restore`` operation with one more literal argument
    on ``createRestore``: the request a client written before #532 sends."""
    document = graphql.parse(load_query("create_restore"))
    [operation] = document.definitions
    assert isinstance(operation, OperationDefinitionNode)
    [field] = operation.selection_set.selections
    assert isinstance(field, FieldNode)
    assert field.name.value == "createRestore"
    field.arguments = (
        *field.arguments,
        ArgumentNode(name=NameNode(value=name), value=StringValueNode(value=value)),
    )
    return graphql.print_ast(document)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("argument", "value"),
    [
        pytest.param("targetNamespace", f"styrmin-{uuid4()}", id="targetNamespace"),
        pytest.param("targetInstanceId", str(uuid4()), id="targetInstanceId"),
    ],
)
async def test_create_restore_refuses_a_removed_target_argument(
    client: AsyncClient,
    session: AsyncSession,
    workflow_starter_mock,
    mocker,
    argument: str,
    value: str,
) -> None:
    """A client that still names a namespace or an instance is refused by
    GraphQL validation, before any restore row is written or any workflow is
    dispatched (#532). The error says that the client is older than the server
    and how to upgrade it, instead of graphql-core's "Unknown argument"."""
    instance = await seed_application_instance(session)
    backup = Backup(
        name="restore-refusal-seed",
        status=BackupStatus.COMPLETED,
        instance_id=instance.id,
        deployment_id=instance.deployment_id,
    )
    session.add(backup)
    await session.commit()
    backup_id = backup.id
    mocker.patch(
        "styrmin_backend.api.schema.mutation.get_workflow_starter",
        return_value=workflow_starter_mock,
    )

    response = await client.post(
        "/graphql",
        json={
            "query": _create_restore_with_argument(argument, value),
            "variables": {"backupId": str(backup_id)},
        },
    )

    [error] = response.json()["errors"]
    assert error["message"].startswith(
        f"createRestore no longer takes the argument {argument}: "
    ), error
    assert "older than the server" in error["message"], error
    assert "Upgrade styrminctl and the Python SDK" in error["message"], error
    restores = await session.exec(select(Restore).where(Restore.backup_id == backup_id))
    assert restores.all() == []
    workflow_starter_mock.start.assert_not_called()
