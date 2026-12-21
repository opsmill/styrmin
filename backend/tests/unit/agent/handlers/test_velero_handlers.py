"""The ``velero_backup`` and ``velero_restore`` handlers (specs/agent-without-prefect T069).

Each handler records a checkpoint before each call that creates or deletes
something in the cluster, and the following one after it confirms the
result, in the order of ``contracts/operation-kinds.md``. The handler returns
its result as the operation's result. A resumed run reports what it observes
and starts at the stage the server names.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from kubernetes_asyncio.client import ApiException

from styrmin_backend.agent.handlers import velero_restore
from styrmin_backend.agent.runtime.client import (
    AgentOperationInput,
    RecoveryDecision,
)
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.operator.crd.builder import build_styrmin_deployment_body
from tests.unit.counterpart_crd_fixtures import (
    SOURCE_RELEASE_REFERENCE,
    counterpart_context,
)

from .conftest import OperationRun
from .velero_fakes import (
    BACKUP_BODY,
    BACKUP_NAME,
    RESTORE_BODY,
    RESTORE_NAME,
    TARGET_NAMESPACE,
    FakeCluster,
    backup_arguments,
    order_of,
    restore_arguments,
)


# velero_backup ---------------------------------------------------------------


async def test_backup_records_checkpoints_around_create_and_poll(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_BACKUP, backup_arguments()
    )

    assert completion["succeeded"], completion
    assert order_of(run_operation.api) == [
        "checkpoint backup_create_requested",
        "create backup",
        "checkpoint backup_created",
        "poll backup",
        "checkpoint backup_terminal",
    ]
    assert completion["result"] == {
        "volume_bytes": 2048,
        "phase": "Completed",
        "failure_reason": None,
        "expiration": "2027-01-01T00:00:00Z",
    }


async def test_backup_keeps_one_step_per_component(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)

    await run_operation(AgentOperationKind.VELERO_BACKUP, backup_arguments())

    assert ("STARTED", "backup:component:database") in run_operation.step_events()
    assert ("SUCCEEDED", "backup:component:database") in run_operation.step_events()


async def test_backup_uses_the_storage_location_found_by_its_id(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    bsl_id = str(uuid4())
    cluster.bsl_names[bsl_id] = "renamed-location"
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)

    await run_operation(
        AgentOperationKind.VELERO_BACKUP, backup_arguments(bsl_id=bsl_id)
    )

    assert cluster.backups[BACKUP_NAME]["spec"]["storageLocation"] == "renamed-location"


async def test_failed_backup_returns_the_failure_reason(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.final_phase = "Failed"
    cluster.failure_reason = "the storage location is unavailable"
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_BACKUP, backup_arguments()
    )

    assert completion["succeeded"]
    assert completion["result"]["phase"] == "Failed"
    assert (
        completion["result"]["failure_reason"] == "the storage location is unavailable"
    )
    assert completion["result"]["volume_bytes"] is None


async def test_backup_without_a_body_fails_before_any_checkpoint(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    completion = await run_operation(
        AgentOperationKind.VELERO_BACKUP, backup_arguments()
    )

    assert not completion["succeeded"]
    assert completion["error_code"] == "VELERO_INPUT_MISSING"
    assert run_operation.api.checkpoints == []
    assert cluster.backups == {}


async def test_resumed_backup_continues_from_the_stage_the_server_names(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.backups[BACKUP_NAME] = {**BACKUP_BODY, "status": {"phase": "InProgress"}}
    run_operation.api.decision = RecoveryDecision(continue_from="monitor")

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_BACKUP, backup_arguments(), "backup_created"
    )

    assert completion["succeeded"], completion
    assert run_operation.api.observations == [
        {"backup_present": True, "backup_phase": "InProgress"}
    ]
    assert order_of(run_operation.api) == [
        "observe",
        "poll backup",
        "checkpoint backup_terminal",
    ]


async def test_resumed_backup_stops_when_the_server_cannot_tell(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.decision = RecoveryDecision(fail_reason="Manual recovery")

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_BACKUP, backup_arguments(), "backup_created"
    )

    assert completion["error_code"] == "RECOVERY_AMBIGUOUS"
    assert order_of(run_operation.api) == ["observe"]


# velero_restore --------------------------------------------------------------


async def test_restore_records_checkpoints_in_contractorder_of(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, restore_arguments()
    )

    assert completion["succeeded"], completion
    assert order_of(run_operation.api) == [
        "checkpoint namespace_delete_requested",
        "delete namespace",
        "checkpoint namespace_deleted",
        "checkpoint restore_create_requested",
        "create restore",
        "checkpoint restore_created",
        "poll restore",
        "checkpoint restore_terminal",
        "checkpoint finalize_requested",
        "mark restoring",
        "reapply",
        "checkpoint finalized",
    ]
    assert completion["result"] == {
        "phase": "Completed",
        "failure_reason": None,
        "recovered": True,
        "recovery_error": None,
        "aliases_error": None,
    }
    assert run_operation.step_events() == [
        ("STARTED", "restore:namespace"),
        ("SUCCEEDED", "restore:namespace"),
        ("STARTED", "restore:velero"),
        ("SUCCEEDED", "restore:velero"),
        ("STARTED", "restore:recovery"),
        ("SUCCEEDED", "restore:recovery"),
    ]


async def test_restore_into_an_absent_namespace_goes_on(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_present = False
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, restore_arguments()
    )

    assert completion["succeeded"], completion
    assert completion["result"]["recovered"] is True


async def test_failed_velero_restore_marks_the_deployment_failed(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.final_phase = "PartiallyFailed"
    cluster.failure_reason = "volume restore failed"
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, restore_arguments()
    )

    assert completion["succeeded"], completion
    assert completion["result"]["phase"] == "PartiallyFailed"
    assert completion["result"]["failure_reason"] == "volume restore failed"
    assert completion["result"]["recovered"] is False
    assert "checkpoint finalize_requested" not in order_of(run_operation.api)
    assert cluster.marked_failed == [
        (TARGET_NAMESPACE, "Velero restore failed: volume restore failed")
    ]
    assert ("FAILED", "restore:velero") in run_operation.step_events()


async def test_failed_recovery_is_in_the_result_and_not_finalized(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.recovery_error = RuntimeError("the operator is not ready")
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, restore_arguments()
    )

    assert completion["succeeded"], completion
    result = completion["result"]
    assert result["recovered"] is False
    assert (
        result["recovery_error"] == "Restore reapply failed: the operator is not ready"
    )
    order = order_of(run_operation.api)
    assert order[-4:] == [
        "checkpoint finalize_requested",
        "mark restoring",
        "reapply",
        "mark failed",
    ]
    assert "checkpoint finalized" not in order
    assert ("FAILED", "restore:recovery") in run_operation.step_events()


async def test_cross_target_restore_with_a_malformed_counterpart_changes_nothing(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(
        velero_body=RESTORE_BODY,
        counterpart_crd_body={"metadata": {"name": "counterpart"}, "spec": {}},
    )

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE,
        restore_arguments(in_place=False, restored_crd_name="source"),
    )

    assert not completion["succeeded"]
    assert run_operation.api.checkpoints == []
    assert cluster.namespace_present


async def test_resumed_restore_never_deletes_the_namespace_again(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_present = False
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)
    run_operation.api.decision = RecoveryDecision(continue_from="create_restore")

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_RESTORE,
        restore_arguments(),
        "namespace_deleted",
    )

    assert completion["succeeded"], completion
    assert run_operation.api.observations == [
        {
            "namespace_present": False,
            "namespace_terminating": False,
            "restore_present": False,
            "restore_phase": None,
            "styrmin_deployment_phase": None,
        }
    ]
    order = order_of(run_operation.api)
    assert "delete namespace" not in order
    assert order[:3] == [
        "observe",
        "checkpoint restore_create_requested",
        "create restore",
    ]


async def test_restore_resumed_after_finalized_only_collects_the_result(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_present = False
    cluster.restores[RESTORE_NAME] = {**RESTORE_BODY, "status": {"phase": "Completed"}}
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)
    run_operation.api.decision = RecoveryDecision(continue_from="collect_result")

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_RESTORE, restore_arguments(), "finalized"
    )

    assert completion["succeeded"], completion
    assert order_of(run_operation.api) == ["observe"]
    assert completion["result"]["recovered"] is True


@pytest.mark.parametrize(
    ("stage", "expected"),
    [
        ("finalize", ["observe", "checkpoint finalize_requested", "mark restoring"]),
        ("report_failure", ["observe", "mark failed"]),
    ],
)
async def test_restore_resumes_after_velero_ended(
    run_operation: OperationRun, cluster: FakeCluster, stage: str, expected: list[str]
) -> None:
    phase = "Completed" if stage == "finalize" else "Failed"
    cluster.restores[RESTORE_NAME] = {**RESTORE_BODY, "status": {"phase": phase}}
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)
    run_operation.api.decision = RecoveryDecision(continue_from=stage)

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_RESTORE, restore_arguments(), "restore_terminal"
    )

    assert completion["succeeded"], completion
    assert order_of(run_operation.api)[: len(expected)] == expected
    assert completion["result"]["phase"] == phase


# velero_restore: service aliases of a cross-target restore (#530) -------------
# Moved from the tests of the removed USER flow ``execute_velero_restore``
# (specs/agent-without-prefect T088).

#: The restore's error when the alias step was refused with a 500.
ALIAS_ERROR = (
    "Create and delete service aliases: the Kubernetes API answered 500: Internal "
    "Server Error. To write the aliases, change the configuration or the parameters "
    "of the deployment, or upgrade it."
)

#: The message of the ``Status`` that the API answers to an agent without RBAC rights.
FORBIDDEN_MESSAGE = (
    'services is forbidden: User "system:serviceaccount:styrmin:agent" cannot '
    'create resource "services" in API group "" in the namespace '
    '"styrmin-0b0bded8-4a1e-4c55-9b39-5e1c8a2a7f10"'
)


class _ForbiddenResponse:
    """An HTTP answer as ``ApiException(http_resp=...)`` reads it."""

    status = 403
    reason = "Forbidden"
    data = json.dumps(
        {
            "kind": "Status",
            "apiVersion": "v1",
            "status": "Failure",
            "message": FORBIDDEN_MESSAGE,
            "reason": "Forbidden",
            "code": 403,
        }
    ).encode()

    def getheaders(self) -> dict[str, str]:
        return {"Content-Type": "application/json"}


def _cross_target_input() -> tuple[AgentOperationInput, dict[str, Any]]:
    context = counterpart_context()
    body = build_styrmin_deployment_body(
        context=context,
        release_reference=context.instance.release_reference,
        namespace=context.instance.namespace,
    )
    arguments = restore_arguments(
        in_place=False, restored_crd_name=SOURCE_RELEASE_REFERENCE
    )
    return (
        AgentOperationInput(velero_body=RESTORE_BODY, counterpart_crd_body=body),
        arguments,
    )


@pytest.fixture
def alias_step(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    step = AsyncMock()
    monkeypatch.setattr(velero_restore, "apply_service_aliases_step", step)
    return step


async def test_cross_target_restore_writes_the_aliases_after_the_recovery(
    run_operation: OperationRun, cluster: FakeCluster, alias_step: AsyncMock
) -> None:
    run_operation.api.input_value, arguments = _cross_target_input()
    alias_step.side_effect = lambda *_a, **_k: run_operation.api.timeline.append(
        "aliases"
    )

    completion = await run_operation(AgentOperationKind.VELERO_RESTORE, arguments)

    assert completion["succeeded"], completion
    assert order_of(run_operation.api)[-3:] == [
        "reapply",
        "aliases",
        "checkpoint finalized",
    ]
    assert alias_step.await_args is not None
    _reporter, context = alias_step.await_args.args
    assert context.instance.namespace == counterpart_context().instance.namespace
    assert completion["result"]["aliases_error"] is None


async def test_in_place_restore_writes_no_aliases(
    run_operation: OperationRun, cluster: FakeCluster, alias_step: AsyncMock
) -> None:
    """Velero writes back the deployment's own aliases (FR-006)."""
    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)

    completion = await run_operation(
        AgentOperationKind.VELERO_RESTORE, restore_arguments()
    )

    assert completion["succeeded"], completion
    alias_step.assert_not_awaited()


async def test_refused_alias_write_is_in_the_result_but_the_recovery_succeeded(
    run_operation: OperationRun, cluster: FakeCluster, alias_step: AsyncMock
) -> None:
    """SC-004: no StyrminDeployment is marked failed; the workloads were recovered."""
    run_operation.api.input_value, arguments = _cross_target_input()
    alias_step.side_effect = ApiException(status=500, reason="Internal Server Error")

    completion = await run_operation(AgentOperationKind.VELERO_RESTORE, arguments)

    assert completion["succeeded"], completion
    result = completion["result"]
    assert (result["recovered"], result["aliases_error"]) == (True, ALIAS_ERROR)
    assert cluster.marked_failed == []
    assert order_of(run_operation.api)[-1] == "checkpoint finalized"


def test_a_forbidden_alias_write_gives_the_restore_a_one_line_error() -> None:
    """Finding 5 of the #531 review: the error leaves out the HTTP headers and body."""
    error = velero_restore.service_aliases_error(
        ApiException(http_resp=_ForbiddenResponse())
    )

    assert error == (
        "Create and delete service aliases: the Kubernetes API answered 403: "
        f"{FORBIDDEN_MESSAGE}. To write the aliases, change the configuration or "
        "the parameters of the deployment, or upgrade it."
    )
    assert "\n" not in error


@pytest.mark.parametrize(
    ("exc", "cause"),
    [
        pytest.param(
            RuntimeError("the context names no namespace."),
            "RuntimeError: the context names no namespace",
            id="trailing-period",
        ),
        pytest.param(
            ApiException(status=503, reason="Service Unavailable"),
            "the Kubernetes API answered 503: Service Unavailable",
            id="api-error-without-body",
        ),
    ],
)
def test_the_alias_error_names_the_step_the_cause_and_the_repair(
    exc: Exception, cause: str
) -> None:
    assert velero_restore.service_aliases_error(exc) == (
        f"Create and delete service aliases: {cause}. To write the aliases, change "
        "the configuration or the parameters of the deployment, or upgrade it."
    )
