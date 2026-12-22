"""A resumed Velero handler observes first and follows the server's decision (T081).

Each test runs a second attempt of ``velero_backup`` or ``velero_restore``
against the in-memory cluster of ``velero_fakes``. The fake agent API
answers ``observeAgentOperation`` with the server's real recovery function
(``services/agent_operations/recovery.py``), so the tests cover the whole
path: the agent reports what it sees, the server decides, the agent continues
from that stage.

The handler must call ``observeAgentOperation`` before any checkpoint or
cluster call, and must never delete the namespace again once the decision
continues from ``create_restore`` or a later stage (FR-027).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from styrmin_backend.agent.runtime.client import (
    AgentOperationInput,
    RecoveryDecision,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    VeleroBackupObservation,
    VeleroRestoreObservation,
)
from styrmin_backend.services.agent_operations import recovery

from .conftest import OperationRun
from .velero_fakes import (
    BACKUP_BODY,
    BACKUP_NAME,
    RESTORE_BODY,
    RESTORE_NAME,
    FakeCluster,
    backup_arguments,
    order_of,
    restore_arguments,
)


def _decide_on_the_server(
    run: OperationRun,
    kind: AgentOperationKind,
    checkpoint: str | None,
    in_place: bool,
) -> list[RecoveryDecision]:
    """Answer ``observeAgentOperation`` with the server's recovery function."""
    decisions: list[RecoveryDecision] = []
    model = (
        VeleroBackupObservation
        if kind is AgentOperationKind.VELERO_BACKUP
        else VeleroRestoreObservation
    )

    async def observe(
        operation_id: UUID, lease_id: UUID, facts: dict[str, Any]
    ) -> RecoveryDecision:
        run.api.observations.append(facts)
        run.api.timeline.append("observe")
        decided = recovery.decide(
            kind, checkpoint, model.model_validate(facts), in_place
        )
        decision = RecoveryDecision(
            continue_from=decided.continue_from, fail_reason=decided.fail
        )
        decisions.append(decision)
        return decision

    run.api.observe = observe  # type: ignore[method-assign]
    return decisions


async def _resume_restore(
    run: OperationRun, checkpoint: str, *, in_place: bool = True
) -> tuple[dict[str, Any], RecoveryDecision]:
    run.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)
    decisions = _decide_on_the_server(
        run, AgentOperationKind.VELERO_RESTORE, checkpoint, in_place
    )
    completion = await run.resume(
        AgentOperationKind.VELERO_RESTORE,
        restore_arguments(in_place=in_place),
        checkpoint,
    )
    (decision,) = decisions
    return completion, decision


def _restore_with(cluster: FakeCluster, phase: str) -> None:
    cluster.restores[RESTORE_NAME] = {**RESTORE_BODY, "status": {"phase": phase}}


# velero_restore --------------------------------------------------------------


@pytest.mark.parametrize(
    "checkpoint", ["namespace_delete_requested", "namespace_deleted"]
)
async def test_restore_after_the_namespace_is_gone_creates_the_restore_once(
    run_operation: OperationRun, cluster: FakeCluster, checkpoint: str
) -> None:
    cluster.namespace_present = False

    completion, decision = await _resume_restore(run_operation, checkpoint)

    assert decision.continue_from == "create_restore"
    assert completion["succeeded"], completion
    order = order_of(run_operation.api)
    assert order[0] == "observe"
    assert "delete namespace" not in order
    assert order.count("create restore") == 1
    assert len(cluster.restores) == 1
    # The namespace step the first attempt left running ends before the restore.
    events = run_operation.step_events()
    assert events.index(("SUCCEEDED", "restore:namespace")) < events.index(
        ("STARTED", "restore:velero")
    )


async def test_restore_whose_create_was_requested_creates_it_without_deleting(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_present = False

    completion, decision = await _resume_restore(
        run_operation, "restore_create_requested"
    )

    assert decision.continue_from == "create_restore"
    assert completion["succeeded"], completion
    order = order_of(run_operation.api)
    assert order[0] == "observe"
    assert "delete namespace" not in order
    assert order.count("create restore") == 1


@pytest.mark.parametrize("checkpoint", ["restore_create_requested", "restore_created"])
async def test_running_restore_is_monitored_not_created_again(
    run_operation: OperationRun, cluster: FakeCluster, checkpoint: str
) -> None:
    cluster.namespace_present = False
    _restore_with(cluster, "InProgress")

    completion, decision = await _resume_restore(run_operation, checkpoint)

    assert decision.continue_from == "monitor"
    assert completion["succeeded"], completion
    assert completion["result"]["recovered"] is True
    order = order_of(run_operation.api)
    assert order[0] == "observe"
    assert "delete namespace" not in order
    assert "create restore" not in order
    assert "poll restore" in order


@pytest.mark.parametrize("checkpoint", ["restore_terminal", "finalize_requested"])
async def test_completed_restore_is_finalized_again(
    run_operation: OperationRun, cluster: FakeCluster, checkpoint: str
) -> None:
    _restore_with(cluster, "Completed")
    cluster.styrmin_deployment_phase = "Restoring"

    completion, decision = await _resume_restore(run_operation, checkpoint)

    assert decision.continue_from == "finalize"
    assert completion["succeeded"], completion
    assert completion["result"]["recovered"] is True
    order = order_of(run_operation.api)
    assert order[0] == "observe"
    assert "delete namespace" not in order
    assert "create restore" not in order
    assert "poll restore" not in order
    assert order[-3:] == ["mark restoring", "reapply", "checkpoint finalized"]
    # The Velero step the first attempt left running ends with Velero's phase.
    events = run_operation.step_events()
    assert events.index(("SUCCEEDED", "restore:velero")) < events.index(
        ("STARTED", "restore:recovery")
    )
    assert run_operation.api.observations[0]["styrmin_deployment_phase"] == "Restoring"


async def test_failed_restore_reports_the_failure_without_finalizing(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    _restore_with(cluster, "PartiallyFailed")

    completion, decision = await _resume_restore(run_operation, "restore_terminal")

    assert decision.continue_from == "report_failure"
    assert completion["succeeded"], completion
    assert completion["result"]["phase"] == "PartiallyFailed"
    order = order_of(run_operation.api)
    assert order[0] == "observe"
    assert "delete namespace" not in order
    assert "reapply" not in order
    assert cluster.marked_failed
    assert ("FAILED", "restore:velero") in run_operation.step_events()


async def test_finalized_restore_only_collects_its_result(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    _restore_with(cluster, "Completed")

    completion, decision = await _resume_restore(run_operation, "finalized")

    assert decision.continue_from == "collect_result"
    assert completion["succeeded"], completion
    assert completion["result"]["recovered"] is True
    assert order_of(run_operation.api) == ["observe"]


async def test_terminating_namespace_is_waited_for_not_deleted_again(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_deletion_timestamp = "2026-12-21T10:00:00Z"

    completion, decision = await _resume_restore(
        run_operation, "namespace_delete_requested"
    )

    assert decision.continue_from == "wait_namespace_gone"
    assert completion["succeeded"], completion
    assert run_operation.api.observations[0]["namespace_terminating"] is True
    order = order_of(run_operation.api)
    assert order[0] == "observe"
    assert "delete namespace" not in order
    assert order.count("create restore") == 1


async def test_in_place_restore_with_no_checkpoint_and_no_namespace_stops(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.namespace_present = False

    run_operation.api.input_value = AgentOperationInput(velero_body=RESTORE_BODY)
    decisions = _decide_on_the_server(
        run_operation, AgentOperationKind.VELERO_RESTORE, None, in_place=True
    )
    # A first attempt recorded no checkpoint: the lease carries None.
    completion = await run_operation.resume(
        AgentOperationKind.VELERO_RESTORE, restore_arguments(), None
    )

    assert decisions[0].fail_reason is not None
    assert "Manual recovery is required" in decisions[0].fail_reason
    assert completion["error_code"] == "RECOVERY_AMBIGUOUS"
    assert order_of(run_operation.api) == ["observe"]
    assert cluster.restores == {}


# velero_backup ---------------------------------------------------------------


async def test_running_backup_is_monitored_not_created_again(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    cluster.backups[BACKUP_NAME] = {**BACKUP_BODY, "status": {"phase": "InProgress"}}
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)
    decisions = _decide_on_the_server(
        run_operation, AgentOperationKind.VELERO_BACKUP, "backup_created", True
    )

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_BACKUP, backup_arguments(), "backup_created"
    )

    assert decisions[0].continue_from == "monitor"
    assert completion["succeeded"], completion
    assert completion["result"]["phase"] == "Completed"
    order = order_of(run_operation.api)
    assert order[0] == "observe"
    assert "create backup" not in order
    assert len(cluster.backups) == 1


async def test_backup_whose_create_did_not_happen_is_created_once(
    run_operation: OperationRun, cluster: FakeCluster
) -> None:
    run_operation.api.input_value = AgentOperationInput(velero_body=BACKUP_BODY)
    decisions = _decide_on_the_server(
        run_operation,
        AgentOperationKind.VELERO_BACKUP,
        "backup_create_requested",
        True,
    )

    completion = await run_operation.resume(
        AgentOperationKind.VELERO_BACKUP,
        backup_arguments(),
        "backup_create_requested",
    )

    assert decisions[0].continue_from == "create"
    assert completion["succeeded"], completion
    order = order_of(run_operation.api)
    assert order[0] == "observe"
    assert order.count("create backup") == 1
