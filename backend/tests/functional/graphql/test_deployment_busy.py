"""A busy deployment refuses a second state-changing request over GraphQL (FR-022, FR-024).

The deployment is reserved by a pending ``upgrade_instance`` task, as a request
that is still running leaves it (agent without Prefect, research R4). Every
test is marked ``deployment_busy_enforced``, so the autouse fixture of
``conftest.py`` does not end that task and retry: the request gets
``DEPLOYMENT_BUSY`` as in production.

Each refused request must name the holder in the error extensions (critique
P4) and change nothing (FR-024): no task, backup or restore row, no change to
the deployment, and the reservation still held by the first holder.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import (
    Backup,
    BackupStatus,
    Deployment,
    DeploymentReservation,
    DeploymentReservationHolderKind,
    DeploymentState,
    Restore,
    Task,
    TaskStatus,
    TaskType,
)
from styrmin_backend.repository.deployment_reservation import (
    SQLModelDeploymentReservationRepository,
)

from ._queries import load_query
from .conftest import gql
from .seeds import (
    global_context_dict,
    seed_application_driver_version,
    seed_application_instance,
    seed_cluster,
    seed_deployment,
    seed_environment,
    seed_task,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.deployment_busy_enforced]


@pytest.fixture(autouse=True)
def prefect(prefect_manager_mock: MagicMock, mocker) -> MagicMock:
    prefect_manager_mock.run_action = AsyncMock(
        return_value=SimpleNamespace(id=uuid4())
    )
    # ``createRestore`` calls ``get_manager()`` directly.
    mocker.patch(
        "styrmin_backend.api.schema.mutation.get_manager",
        return_value=prefect_manager_mock,
    )
    return prefect_manager_mock


@pytest.fixture(autouse=True)
def patch_crd(mocker) -> AsyncMock:
    return mocker.patch(
        "styrmin_backend.services.deployment.patch_custom_resource",
        new_callable=AsyncMock,
    )


@dataclass(frozen=True)
class Busy:
    """A running deployment with an instance, reserved by a pending upgrade task."""

    deployment_id: UUID
    deployment_name: str
    instance_id: UUID
    holder_id: UUID


async def _reserve(session: AsyncSession, deployment: Deployment) -> UUID:
    holder = await seed_task(
        session,
        deployment=deployment,
        task_type=TaskType.UPGRADE_INSTANCE,
        status=TaskStatus.PENDING,
    )
    await SQLModelDeploymentReservationRepository(session).acquire(
        deployment.id, DeploymentReservationHolderKind.TASK, holder.id
    )
    await session.commit()
    return holder.id


@pytest.fixture
async def busy(session: AsyncSession) -> Busy:
    instance = await seed_application_instance(session)
    instance.context = global_context_dict()
    session.add(instance)
    deployment = await session.get(Deployment, instance.deployment_id)
    assert deployment is not None
    deployment.status = DeploymentState.RUNNING
    deployment.active_application_instance_id = instance.id
    session.add(deployment)
    await session.commit()
    return Busy(
        deployment_id=deployment.id,
        deployment_name=deployment.name,
        instance_id=instance.id,
        holder_id=await _reserve(session, deployment),
    )


async def _post(
    client: AsyncClient, operation: str, variables: dict[str, Any]
) -> dict[str, Any]:
    response = await client.post(
        "/graphql",
        json={"query": load_query(operation), "variables": variables},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _assert_busy(payload: dict[str, Any], busy: Busy) -> None:
    """The request is refused with DEPLOYMENT_BUSY naming the holder and its work."""
    data = payload.get("data") or {}
    assert all(value is None for value in data.values()), payload
    [error] = payload["errors"]
    assert error["extensions"] == {
        "code": "DEPLOYMENT_BUSY",
        "deployment_id": str(busy.deployment_id),
        "holder_kind": "task",
        "holder_id": str(busy.holder_id),
        "work": "upgrade_instance",
    }, error
    assert str(busy.holder_id) in error["message"], error
    assert "upgrade_instance" in error["message"], error


async def _assert_unchanged(session: AsyncSession, busy: Busy) -> None:
    """FR-024: the refused request wrote nothing."""
    session.expire_all()
    deployment = await session.get(Deployment, busy.deployment_id)
    assert deployment is not None
    assert deployment.name == busy.deployment_name
    assert deployment.status == DeploymentState.RUNNING
    assert deployment.deleted_at is None
    assert deployment.active_application_instance_id == busy.instance_id
    tasks = (
        await session.exec(select(Task).where(Task.deployment_id == busy.deployment_id))
    ).all()
    assert [task.id for task in tasks] == [busy.holder_id]
    assert (await session.exec(select(Restore))).all() == []
    reservation = await session.get(DeploymentReservation, busy.deployment_id)
    assert reservation is not None
    assert reservation.holder_id == busy.holder_id


async def test_update_deployment_of_a_busy_deployment_is_refused(
    client: AsyncClient, session: AsyncSession, busy: Busy, prefect: MagicMock
) -> None:
    payload = await _post(
        client,
        "update_deployment",
        {
            "deploymentId": str(busy.deployment_id),
            "input": {"name": "renamed-while-busy"},
        },
    )

    _assert_busy(payload, busy)
    await _assert_unchanged(session, busy)
    prefect.run_action.assert_not_called()


async def test_delete_deployment_of_a_busy_deployment_is_refused(
    client: AsyncClient,
    session: AsyncSession,
    busy: Busy,
    patch_crd: AsyncMock,
) -> None:
    payload = await _post(
        client, "delete_deployment", {"deploymentId": str(busy.deployment_id)}
    )

    _assert_busy(payload, busy)
    await _assert_unchanged(session, busy)
    patch_crd.assert_not_called()


async def test_restore_onto_a_busy_deployment_is_refused(
    client: AsyncClient, session: AsyncSession, busy: Busy, prefect: MagicMock
) -> None:
    backup = Backup(
        name=f"busy-{uuid4().hex[:8]}",
        status=BackupStatus.COMPLETED,
        instance_id=busy.instance_id,
    )
    session.add(backup)
    await session.commit()

    payload = await _post(client, "create_restore", {"backupId": str(backup.id)})

    _assert_busy(payload, busy)
    await _assert_unchanged(session, busy)
    prefect.run_action.assert_not_called()


async def test_cluster_update_reports_a_busy_deployment_as_failed_to_start(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Review finding tests M4: the fan-out reports the busy deployment, and redeploys the other one."""
    cluster = await seed_cluster(session)
    environment = await seed_environment(session, cluster=cluster)
    adv = await seed_application_driver_version(session)
    free = await seed_deployment(session, environment=environment, adv=adv)
    reserved = await seed_deployment(session, environment=environment, adv=adv)
    holder_id = await _reserve(session, reserved)
    free_id, reserved_id = free.id, reserved.id

    data = await gql(
        client,
        "update_cluster",
        {"clusterId": str(cluster.id), "input": {"fqdnSuffix": "apps.example.com"}},
    )

    result = data["updateCluster"]
    assert [entry["deploymentId"] for entry in result["redeployed"]] == [str(free_id)]
    assert [entry["deploymentId"] for entry in result["failedToStart"]] == [
        str(reserved_id)
    ]
    assert result["failedToStart"][0]["taskId"] is None
    session.expire_all()
    reserved_tasks = (
        await session.exec(select(Task).where(Task.deployment_id == reserved_id))
    ).all()
    assert [task.id for task in reserved_tasks] == [holder_id]


async def test_environment_update_skips_a_busy_deployment_and_counts_it_as_failed(
    client: AsyncClient, session: AsyncSession, mocker
) -> None:
    """Review finding tests M4, for ``updateEnvironment``.

    The busy deployment gets no task and the other one is redeployed. The
    ``updateEnvironment`` response returns only the environment, so the busy
    deployment is reported in the ``dispatch_failed`` fan-out metric and log
    line, not to the caller (unlike ``updateCluster``'s ``failedToStart``).
    """
    from styrmin_backend.services import environments

    emitted = mocker.patch.object(environments, "_emit_fanout_metric")
    environment = await seed_environment(session)
    adv = await seed_application_driver_version(session)
    free = await seed_deployment(session, environment=environment, adv=adv)
    reserved = await seed_deployment(session, environment=environment, adv=adv)
    holder_id = await _reserve(session, reserved)
    free_id, reserved_id, environment_id = free.id, reserved.id, environment.id

    await gql(
        client,
        "update_environment",
        {
            "environmentId": str(environment_id),
            "input": {"envVars": [{"name": "LOG_LEVEL", "value": "debug"}]},
        },
    )

    session.expire_all()
    free_tasks = (
        await session.exec(select(Task).where(Task.deployment_id == free_id))
    ).all()
    assert len(free_tasks) == 1
    reserved_tasks = (
        await session.exec(select(Task).where(Task.deployment_id == reserved_id))
    ).all()
    assert [task.id for task in reserved_tasks] == [holder_id]
    outcomes = {call.args[1]: call.args[2] for call in emitted.call_args_list}
    assert outcomes == {"dispatched": 1, "dispatch_failed": 1}
