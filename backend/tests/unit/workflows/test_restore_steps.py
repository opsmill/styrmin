"""The INTERNAL flow ``execute_restore_workflow`` (spec 019, research D13).

It queues a ``velero_restore`` agent operation for the restore and fails its
open steps when it dies. The agent's handler records the restore steps
(``tests/unit/agent/handlers/test_velero_handlers.py``). A refused alias write
fails the restore and keeps the deployment ``RUNNING``, because its workloads
were recovered (#530).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from styrmin_backend.agent.handlers.velero_restore import VeleroRestoreRun
from styrmin_backend.agent.runtime.client import AgentOperationInput
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.db.models import Backup, RestoreStatus
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    VeleroRestoreArguments,
    VeleroRestoreResult,
)
from styrmin_backend.domain.models import Deployment, StepParent
from styrmin_backend.orchestration.dispatch import (
    AgentOperationFailedError,
)
from styrmin_backend.workflows.templates.backup import (
    _build_counterpart_crd_body,
    execute_restore_workflow,
)
from tests.helpers.unit_of_work import yield_unit_of_work
from tests.unit.counterpart_crd_fixtures import (
    COUNTERPART_NAMESPACE,
    counterpart_deployment,
)

MODULE = "styrmin_backend.workflows.templates.backup"
SERVICE_MODULE = "styrmin_backend.services.backup.service"
RECOVERY_MODULE = "styrmin_backend.operator.restore_recovery"
TARGET_NAMESPACE = "styrmin-app"
#: The deployment an in-place restore of ``execute_restore_workflow`` lands in.
DEPLOYMENT_ID = UUID("0d5a1c3e-7b2f-4e8a-9c61-2f4b8d7e3a10")

Event = tuple[Any, ...]


@pytest.fixture
def events() -> list[Event]:
    return []


#: The recovery error that a refused alias write gives the restore.
ALIAS_ERROR = (
    "Create and delete service aliases: the Kubernetes API answered 500: Internal "
    "Server Error. To write the aliases, change the configuration or the parameters "
    "of the deployment, or upgrade it."
)


# execute_restore_workflow (INTERNAL) -----------------------------------------


@asynccontextmanager
async def _internal_restore_flow(
    events: list[Event],
    *,
    operation_error: Exception | None = None,
    velero_result: VeleroRestoreResult | None = None,
    counterpart: Deployment | None = None,
    deployment_id: UUID = DEPLOYMENT_ID,
    backup_metadata: dict[str, Any] | None = None,
    backup: Backup | None = None,
) -> AsyncIterator[SimpleNamespace]:
    """Fake every boundary of ``execute_restore_workflow``.

    The restore row records the namespace of the deployment the restore
    lands in: the counterpart's when one is given, ``deployment_id``'s
    otherwise. Pass the same deployment to ``_run_restore_workflow``.
    Pass ``backup`` to have the flow read that row instead of a mock.
    """
    if backup is None:
        backup = MagicMock()
        # Not the Velero name: the Velero object is named after the id (#39).
        backup.name = "nightly"
        backup.id = uuid4()
        backup.metadata_ = backup_metadata
        backup.instance_id = uuid4()
        backup.component_statuses = None
    restore = MagicMock()
    restore.name = "styrmin-restore-1"
    restore.metadata_ = {"timeout": 1800}
    restore.target_instance_id = None
    restore.target_namespace = (
        f"styrmin-{counterpart.id if counterpart is not None else deployment_id}"
    )

    async def _dispatch(
        kind: AgentOperationKind, arguments: Any, **kwargs: Any
    ) -> VeleroRestoreResult:
        events.append(("agent operation", kind.value))
        if operation_error is not None:
            raise operation_error
        return velero_result or VeleroRestoreResult(phase="Completed", recovered=True)

    async def _fail_open_steps(parent: StepParent, message: str) -> None:
        events.append(("open steps failed", parent, message))

    uow = MagicMock()
    uow.deployments.find = AsyncMock(return_value=counterpart)
    uow.restores.get = AsyncMock(return_value=MagicMock(status=RestoreStatus.PENDING))

    dispatch = AsyncMock(side_effect=_dispatch)
    status = AsyncMock()
    fail_open = AsyncMock(side_effect=_fail_open_steps)
    deployment_running = AsyncMock()
    deployment_failed = AsyncMock()
    with (
        patch(f"{MODULE}.get_run_logger", return_value=MagicMock()),
        patch(f"{MODULE}.get_unit_of_work", yield_unit_of_work(uow)),
        patch(f"{MODULE}.get_backup", AsyncMock(return_value=backup)),
        patch(f"{SERVICE_MODULE}.get_restore", AsyncMock(return_value=restore)),
        patch(f"{MODULE}.update_restore_status", status),
        patch(f"{MODULE}.run_agent_operation", dispatch),
        patch(f"{MODULE}._set_deployment_status_running", deployment_running),
        patch(f"{MODULE}._set_deployment_status_failed", deployment_failed),
        patch(f"{MODULE}.fail_open_steps", fail_open),
    ):
        yield SimpleNamespace(
            dispatch=dispatch,
            status=status,
            fail_open=fail_open,
            deployment_running=deployment_running,
            deployment_failed=deployment_failed,
            backup=backup,
        )


async def _run_restore_workflow(
    restore_id: UUID,
    *,
    deployment_id: UUID = DEPLOYMENT_ID,
    source_deployment_id: UUID | None = None,
) -> None:
    await execute_restore_workflow(
        restore_id=str(restore_id),
        backup_id=str(uuid4()),
        deployment_id=str(deployment_id),
        target_namespace=f"styrmin-{deployment_id}",
        source_deployment_id=(
            str(source_deployment_id) if source_deployment_id is not None else None
        ),
    )


async def test_restore_workflow_queues_a_velero_restore_for_the_restore(
    events: list[Event],
) -> None:
    restore_id = uuid4()

    async with _internal_restore_flow(events) as flow:
        await _run_restore_workflow(restore_id)

    call = flow.dispatch.await_args
    arguments = call.args[1]
    assert arguments.restore_id == restore_id
    assert arguments.in_place is True
    assert arguments.timeout == 1800
    # The agent records the restore steps on the restore itself.
    assert call.kwargs["parent"] == StepParent.of_restore(restore_id)
    assert events == [("agent operation", "velero_restore")]
    flow.fail_open.assert_not_awaited()


async def test_restore_workflow_fails_open_steps_when_the_operation_fails(
    events: list[Event],
) -> None:
    restore_id = uuid4()
    error = AgentOperationFailedError(
        uuid4(),
        AgentOperationKind.VELERO_RESTORE,
        "HANDLER_ERROR",
        "TimeoutError: Namespace styrmin-app was not deleted within 600s",
    )

    async with _internal_restore_flow(events, operation_error=error) as flow:
        with pytest.raises(RuntimeError):
            await _run_restore_workflow(restore_id)

    flow.fail_open.assert_awaited_once_with(
        StepParent.of_restore(restore_id), str(error)
    )
    # The restore is still marked FAILED with the same message.
    assert flow.status.await_args.kwargs["error_message"] == str(error)


@pytest.mark.parametrize(
    ("failure_reason", "message"),
    [
        pytest.param(
            "Velero restore failed validation: backup not found",
            "Velero restore failed validation: backup not found",
            id="reason",
        ),
        # A result without a reason still gives the restore an error message.
        pytest.param(None, "Velero restore phase: FailedValidation", id="empty"),
    ],
)
async def test_failed_velero_restore_gives_the_restore_an_error_message(
    events: list[Event], failure_reason: str | None, message: str
) -> None:
    velero_result = VeleroRestoreResult(
        phase="FailedValidation", failure_reason=failure_reason
    )

    async with _internal_restore_flow(events, velero_result=velero_result) as flow:
        await _run_restore_workflow(uuid4())

    kwargs = flow.status.await_args.kwargs
    assert (kwargs["status"].name, kwargs["error_message"]) == ("FAILED", message)


async def test_a_refused_alias_write_fails_the_restore_and_keeps_the_counterpart_running(
    events: list[Event],
) -> None:
    """Critique E4: the restore's error is the alias error that the clone entry shows.

    Finding 6 of the #531 review: the counterpart's workloads were recovered,
    so the deployment is RUNNING and only the restore records the failure.
    """
    counterpart = counterpart_deployment()
    velero_result = VeleroRestoreResult(
        phase="Completed", recovered=True, aliases_error=ALIAS_ERROR
    )

    async with _internal_restore_flow(
        events, velero_result=velero_result, counterpart=counterpart
    ) as flow:
        await _run_restore_workflow(
            uuid4(), deployment_id=counterpart.id, source_deployment_id=uuid4()
        )

    kwargs = flow.status.await_args.kwargs
    assert (kwargs["status"], kwargs["error_message"]) == (
        RestoreStatus.FAILED,
        ALIAS_ERROR,
    )
    flow.deployment_running.assert_awaited_once()
    assert flow.deployment_running.await_args.kwargs["deployment_id"] == counterpart.id
    flow.deployment_failed.assert_not_awaited()
    flow.fail_open.assert_not_awaited()


async def test_a_failed_recovery_fails_the_restore_and_the_deployment(
    events: list[Event],
) -> None:
    """A failed recovery keeps failing both, whatever the alias error says."""
    deployment_id = uuid4()
    error = "Restore reapply failed: CR is gone"
    velero_result = VeleroRestoreResult(
        phase="Completed", recovered=False, recovery_error=error
    )

    async with _internal_restore_flow(
        events, velero_result=velero_result, deployment_id=deployment_id
    ) as flow:
        await _run_restore_workflow(uuid4(), deployment_id=deployment_id)

    kwargs = flow.status.await_args.kwargs
    assert (kwargs["status"], kwargs["error_message"]) == (RestoreStatus.FAILED, error)
    failed = flow.deployment_failed.await_args.kwargs
    assert (failed["deployment_id"], failed["error_message"]) == (deployment_id, error)
    flow.deployment_running.assert_not_awaited()


async def test_a_completed_restore_without_an_alias_error_completes(
    events: list[Event],
) -> None:
    velero_result = VeleroRestoreResult(phase="Completed", recovered=True)

    async with _internal_restore_flow(events, velero_result=velero_result) as flow:
        await _run_restore_workflow(uuid4())

    kwargs = flow.status.await_args.kwargs
    assert kwargs["status"] is RestoreStatus.COMPLETED
    assert "error_message" not in kwargs
    flow.deployment_running.assert_awaited_once()
    flow.deployment_failed.assert_not_awaited()


async def test_a_cross_target_restore_is_not_in_place(events: list[Event]) -> None:
    counterpart = counterpart_deployment()

    async with _internal_restore_flow(events, counterpart=counterpart) as flow:
        await _run_restore_workflow(
            uuid4(), deployment_id=counterpart.id, source_deployment_id=uuid4()
        )

    arguments = flow.dispatch.await_args.args[1]
    assert arguments.in_place is False
    assert arguments.target_namespace == COUNTERPART_NAMESPACE


async def test_the_counterpart_crd_body_embeds_the_counterpart_context() -> None:
    """The body that ``agentOperationInput`` serves for a cross-target restore."""
    counterpart = counterpart_deployment()
    assert counterpart.active_instance is not None
    uow = MagicMock()
    uow.deployments.find = AsyncMock(return_value=counterpart)
    uow.restores.get = AsyncMock(return_value=MagicMock(status=RestoreStatus.PENDING))
    uow.__aenter__ = AsyncMock(return_value=uow)
    uow.__aexit__ = AsyncMock(return_value=None)

    body = await _build_counterpart_crd_body(counterpart.id, uow)

    assert body["metadata"]["name"] == COUNTERPART_NAMESPACE
    assert GlobalContext.model_validate(body["spec"]["context"]) == (
        counterpart.active_instance.context
    )


async def test_the_agent_reads_the_counterpart_context_from_the_body_sent() -> None:
    """The server sends the body as JSON; the agent's handler reads the context back."""
    counterpart = counterpart_deployment()
    assert counterpart.active_instance is not None
    uow = MagicMock()
    uow.deployments.find = AsyncMock(return_value=counterpart)
    uow.restores.get = AsyncMock(return_value=MagicMock(status=RestoreStatus.PENDING))
    uow.__aenter__ = AsyncMock(return_value=uow)
    uow.__aexit__ = AsyncMock(return_value=None)
    body = await _build_counterpart_crd_body(counterpart.id, uow)
    sent = json.loads(
        json.dumps({"veleroBody": {"kind": "Restore"}, "counterpartCrdBody": body})
    )
    received = AgentOperationInput.model_validate(sent)
    context = SimpleNamespace(
        operation_input=AsyncMock(return_value=received), operation_id=uuid4()
    )
    run = VeleroRestoreRun(
        context,  # type: ignore[arg-type]
        VeleroRestoreArguments(
            restore_id=uuid4(),
            velero_restore_name="r",
            velero_namespace="styrmin",
            target_namespace=COUNTERPART_NAMESPACE,
            in_place=False,
        ),
        MagicMock(),
    )

    await run.load_input()

    assert run.counterpart_context == counterpart.active_instance.context
