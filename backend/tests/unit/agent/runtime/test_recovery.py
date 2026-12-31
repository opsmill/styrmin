"""The agent's recovery decisions for Velero operations that it executes again (T080, FR-026, FR-027).

One case per row of the ``velero_backup`` and ``velero_restore`` tables of
``specs/agent-without-prefect/contracts/operation-kinds.md``. A row that
names several checkpoints, or "any", gets one case per value that matters.
"""

from __future__ import annotations

import pytest

from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RecoveryDecision,
    VeleroBackupObservation,
    VeleroRestoreObservation,
)
from styrmin_backend.agent.runtime import recovery

FAIL = "fail"

BACKUP = AgentOperationKind.VELERO_BACKUP
RESTORE = AgentOperationKind.VELERO_RESTORE


def _expect(decision: RecoveryDecision, expected: str) -> None:
    if expected == FAIL:
        assert decision.continue_from is None, decision
        assert decision.fail is not None
        assert "Manual recovery is required" in decision.fail
    else:
        assert decision.fail is None, decision
        assert decision.continue_from == expected


# velero_backup ---------------------------------------------------------------


def _backup(present: bool, phase: str | None = None) -> VeleroBackupObservation:
    return VeleroBackupObservation(backup_present=present, backup_phase=phase)


BACKUP_ROWS = [
    # none | Backup absent | continue from create
    pytest.param(None, _backup(False), "create", id="none-absent"),
    # none | Backup present | fail (created outside this operation)
    pytest.param(None, _backup(True, "InProgress"), FAIL, id="none-present"),
    pytest.param(None, _backup(True, "Completed"), FAIL, id="none-present-terminal"),
    # backup_create_requested or backup_created | present, not terminal | monitor
    pytest.param(
        "backup_create_requested",
        _backup(True, "InProgress"),
        "monitor",
        id="create_requested-running",
    ),
    pytest.param(
        "backup_created", _backup(True, "InProgress"), "monitor", id="created-running"
    ),
    pytest.param(
        "backup_created", _backup(True, None), "monitor", id="created-no-phase-yet"
    ),
    # backup_create_requested | absent | continue from create
    pytest.param(
        "backup_create_requested",
        _backup(False),
        "create",
        id="create_requested-absent",
    ),
    # backup_created | absent | fail
    pytest.param("backup_created", _backup(False), FAIL, id="created-absent"),
    # any | present, terminal | collect_result
    pytest.param(
        "backup_create_requested",
        _backup(True, "Completed"),
        "collect_result",
        id="create_requested-terminal",
    ),
    pytest.param(
        "backup_created",
        _backup(True, "PartiallyFailed"),
        "collect_result",
        id="created-terminal",
    ),
    pytest.param(
        "backup_terminal",
        _backup(True, "Failed"),
        "collect_result",
        id="terminal-terminal",
    ),
    # Not in the table: anything else fails.
    pytest.param("backup_terminal", _backup(False), FAIL, id="terminal-absent"),
]


@pytest.mark.parametrize(("checkpoint", "observed", "expected"), BACKUP_ROWS)
def test_velero_backup_decision(
    checkpoint: str | None, observed: VeleroBackupObservation, expected: str
) -> None:
    _expect(recovery.decide(BACKUP, checkpoint, observed, True), expected)


# velero_restore --------------------------------------------------------------


def _restore(
    *,
    namespace: str,
    restore: str | None = None,
) -> VeleroRestoreObservation:
    """``namespace``: active, terminating or absent. ``restore``: None or a phase."""
    return VeleroRestoreObservation(
        namespace_present=namespace != "absent",
        namespace_terminating=namespace == "terminating",
        restore_present=restore is not None,
        restore_phase=restore or None,
    )


RESTORE_ROWS = [
    # none | present, not terminating | absent | delete_namespace
    pytest.param(
        None, _restore(namespace="active"), True, "delete_namespace", id="none-active"
    ),
    # none | absent | absent | in place: fail
    pytest.param(
        None,
        _restore(namespace="absent"),
        True,
        FAIL,
        id="none-absent-in-place-ambiguous",
    ),
    # none | absent | absent | cross-target: create_restore
    pytest.param(
        None,
        _restore(namespace="absent"),
        False,
        "create_restore",
        id="none-absent-cross-target",
    ),
    # namespace_delete_requested | terminating | absent | wait_namespace_gone
    pytest.param(
        "namespace_delete_requested",
        _restore(namespace="terminating"),
        True,
        "wait_namespace_gone",
        id="delete_requested-terminating",
    ),
    # namespace_delete_requested or namespace_deleted | absent | absent | create_restore
    pytest.param(
        "namespace_delete_requested",
        _restore(namespace="absent"),
        True,
        "create_restore",
        id="delete_requested-absent",
    ),
    pytest.param(
        "namespace_deleted",
        _restore(namespace="absent"),
        True,
        "create_restore",
        id="deleted-absent",
    ),
    # namespace_delete_requested or namespace_deleted | active | absent | fail
    pytest.param(
        "namespace_delete_requested",
        _restore(namespace="active"),
        True,
        FAIL,
        id="delete_requested-active",
    ),
    pytest.param(
        "namespace_deleted",
        _restore(namespace="active"),
        True,
        FAIL,
        id="deleted-active",
    ),
    # restore_create_requested | any | absent | create_restore
    pytest.param(
        "restore_create_requested",
        _restore(namespace="absent"),
        True,
        "create_restore",
        id="create_requested-absent",
    ),
    pytest.param(
        "restore_create_requested",
        _restore(namespace="active"),
        True,
        "create_restore",
        id="create_requested-absent-namespace-active",
    ),
    # restore_create_requested or restore_created | any | present, not terminal | monitor
    pytest.param(
        "restore_create_requested",
        _restore(namespace="active", restore="InProgress"),
        True,
        "monitor",
        id="create_requested-running",
    ),
    pytest.param(
        "restore_created",
        _restore(namespace="active", restore="InProgress"),
        True,
        "monitor",
        id="created-running",
    ),
    # restore_created | any | absent | fail
    pytest.param(
        "restore_created",
        _restore(namespace="active"),
        True,
        FAIL,
        id="created-absent",
    ),
    # any | any | present, Completed | finalize
    pytest.param(
        "restore_created",
        _restore(namespace="active", restore="Completed"),
        True,
        "finalize",
        id="created-completed",
    ),
    pytest.param(
        "restore_terminal",
        _restore(namespace="active", restore="Completed"),
        True,
        "finalize",
        id="terminal-completed",
    ),
    pytest.param(
        "finalize_requested",
        _restore(namespace="active", restore="Completed"),
        True,
        "finalize",
        id="finalize_requested-completed",
    ),
    # any | any | present, terminal and not Completed | report_failure
    pytest.param(
        "restore_created",
        _restore(namespace="active", restore="PartiallyFailed"),
        True,
        "report_failure",
        id="created-partially-failed",
    ),
    pytest.param(
        "restore_terminal",
        _restore(namespace="active", restore="Failed"),
        True,
        "report_failure",
        id="terminal-failed",
    ),
    # finalized | any | any | collect_result
    pytest.param(
        "finalized",
        _restore(namespace="active", restore="Completed"),
        True,
        "collect_result",
        id="finalized-completed",
    ),
    pytest.param(
        "finalized",
        _restore(namespace="active", restore="PartiallyFailed"),
        True,
        "collect_result",
        id="finalized-other",
    ),
    # Not in the table: anything else fails.
    pytest.param(
        None,
        _restore(namespace="terminating"),
        True,
        FAIL,
        id="none-terminating",
    ),
    pytest.param(
        "namespace_deleted",
        _restore(namespace="absent", restore="InProgress"),
        True,
        FAIL,
        id="deleted-restore-running",
    ),
    pytest.param(
        "restore_terminal",
        _restore(namespace="active"),
        True,
        FAIL,
        id="terminal-absent",
    ),
]


@pytest.mark.parametrize(
    ("checkpoint", "observed", "in_place", "expected"), RESTORE_ROWS
)
def test_velero_restore_decision(
    checkpoint: str | None,
    observed: VeleroRestoreObservation,
    in_place: bool,
    expected: str,
) -> None:
    _expect(recovery.decide(RESTORE, checkpoint, observed, in_place), expected)


def test_namespace_absent_and_restore_absent_with_no_checkpoint_in_place_is_ambiguous() -> (
    None
):
    """The case the checkpoints exist for: nothing says this restore deleted the namespace."""
    decision = recovery.decide(
        RESTORE,
        None,
        VeleroRestoreObservation(namespace_present=False, restore_present=False),
        in_place=True,
    )

    assert decision.continue_from is None
    assert decision.fail is not None
    assert "Manual recovery is required" in decision.fail


@pytest.mark.parametrize(
    "kind",
    [
        AgentOperationKind.CREATE_INSTANCE,
        AgentOperationKind.UPGRADE_INSTANCE,
        AgentOperationKind.RUN_JOB_COMMAND,
    ],
)
def test_a_kind_that_is_not_resumed_never_continues(kind: AgentOperationKind) -> None:
    _expect(recovery.decide(kind, None, _backup(False), True), FAIL)
