"""The server's decision for a resumed agent operation (research R5, FR-026, FR-027).

A resumed ``velero_backup`` or ``velero_restore`` reports what it observes in
the cluster with ``observeAgentOperation``. :func:`decide` turns the
operation's last checkpoint and those facts into the stage the agent continues
from, or into a failure that asks for manual recovery. It implements the
decision tables of ``specs/agent-without-prefect/contracts/operation-kinds.md``.

The tables are read top to bottom and the first row that matches wins. A
combination that no row names fails with ``RECOVERY_AMBIGUOUS``: the agent
changes nothing more and a person recovers by hand. The function is pure: it
reads nothing and writes nothing, so ``leases.observe`` can call it inside its
transaction.
"""

from __future__ import annotations

from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RecoveryDecision,
    RecoveryObservation,
    VeleroBackupCheckpoint,
    VeleroBackupObservation,
    VeleroRestoreCheckpoint,
    VeleroRestoreObservation,
)

#: The reason given when the server cannot tell how far the operation got.
MANUAL_RECOVERY_REQUIRED = (
    "The server cannot tell how far the interrupted operation got. "
    "Manual recovery is required."
)

#: The phases in which Velero has finished with a Backup or a Restore.
VELERO_TERMINAL_PHASES = frozenset(
    {"Completed", "PartiallyFailed", "Failed", "FailedValidation"}
)

# Stages of ``velero_backup`` (``agent/handlers/velero_backup.py``).
BACKUP_CREATE = "create"
BACKUP_MONITOR = "monitor"
BACKUP_COLLECT_RESULT = "collect_result"

# Stages of ``velero_restore`` (``agent/handlers/velero_restore.py``).
RESTORE_DELETE_NAMESPACE = "delete_namespace"
RESTORE_WAIT_NAMESPACE_GONE = "wait_namespace_gone"
RESTORE_CREATE_RESTORE = "create_restore"
RESTORE_MONITOR = "monitor"
RESTORE_FINALIZE = "finalize"
RESTORE_REPORT_FAILURE = "report_failure"
RESTORE_COLLECT_RESULT = "collect_result"

_B = VeleroBackupCheckpoint
_R = VeleroRestoreCheckpoint


def _ambiguous(detail: str) -> RecoveryDecision:
    return RecoveryDecision.fail_with(f"{MANUAL_RECOVERY_REQUIRED} {detail}")


def _decide_backup(
    checkpoint: str | None, observed: VeleroBackupObservation
) -> RecoveryDecision:
    present = observed.backup_present
    terminal = present and observed.backup_phase in VELERO_TERMINAL_PHASES
    if checkpoint is None:
        if not present:
            return RecoveryDecision.continue_at(BACKUP_CREATE)
        return _ambiguous(
            "A Velero Backup with this backup's id exists, but this operation "
            "never asked to create one."
        )
    if (
        checkpoint in (_B.BACKUP_CREATE_REQUESTED, _B.BACKUP_CREATED)
        and present
        and not terminal
    ):
        return RecoveryDecision.continue_at(BACKUP_MONITOR)
    if checkpoint == _B.BACKUP_CREATE_REQUESTED and not present:
        return RecoveryDecision.continue_at(BACKUP_CREATE)
    if checkpoint == _B.BACKUP_CREATED and not present:
        return _ambiguous(
            "The Velero Backup was created but no longer exists in the cluster."
        )
    if terminal:
        return RecoveryDecision.continue_at(BACKUP_COLLECT_RESULT)
    return _ambiguous(
        f"Checkpoint {checkpoint!r} does not match the Velero Backup in the "
        f"cluster (present: {present}, phase: {observed.backup_phase!r})."
    )


def _decide_restore(
    checkpoint: str | None, observed: VeleroRestoreObservation, in_place: bool
) -> RecoveryDecision:
    namespace_active = observed.namespace_present and not observed.namespace_terminating
    namespace_terminating = (
        observed.namespace_present and observed.namespace_terminating
    )
    restore_present = observed.restore_present
    restore_terminal = (
        restore_present and observed.restore_phase in VELERO_TERMINAL_PHASES
    )
    namespace_requested = checkpoint in (
        _R.NAMESPACE_DELETE_REQUESTED,
        _R.NAMESPACE_DELETED,
    )

    # ``finalized`` is checked first: the recovery succeeded before the agent stopped,
    # so only the result is left, whatever the Restore's phase.
    if checkpoint == _R.FINALIZED:
        return RecoveryDecision.continue_at(RESTORE_COLLECT_RESULT)
    if checkpoint is None and not restore_present:
        if namespace_active:
            return RecoveryDecision.continue_at(RESTORE_DELETE_NAMESPACE)
        if not observed.namespace_present:
            if in_place:
                return _ambiguous(
                    "The namespace is gone and no Velero Restore exists, but this "
                    "operation never asked to delete the namespace."
                )
            # A cross-target restore never created the target namespace.
            return RecoveryDecision.continue_at(RESTORE_CREATE_RESTORE)
    if (
        checkpoint == _R.NAMESPACE_DELETE_REQUESTED
        and namespace_terminating
        and not restore_present
    ):
        return RecoveryDecision.continue_at(RESTORE_WAIT_NAMESPACE_GONE)
    if namespace_requested and not observed.namespace_present and not restore_present:
        # The namespace is never deleted again (FR-027).
        return RecoveryDecision.continue_at(RESTORE_CREATE_RESTORE)
    if namespace_requested and namespace_active and not restore_present:
        return _ambiguous(
            "The namespace is active although this operation asked to delete it."
        )
    if checkpoint == _R.RESTORE_CREATE_REQUESTED and not restore_present:
        return RecoveryDecision.continue_at(RESTORE_CREATE_RESTORE)
    if (
        checkpoint in (_R.RESTORE_CREATE_REQUESTED, _R.RESTORE_CREATED)
        and restore_present
        and not restore_terminal
    ):
        return RecoveryDecision.continue_at(RESTORE_MONITOR)
    if checkpoint == _R.RESTORE_CREATED and not restore_present:
        return _ambiguous(
            "The Velero Restore was created but no longer exists in the cluster."
        )
    if restore_present and observed.restore_phase == "Completed":
        # Finalization re-applies the restored resources and is safe to repeat.
        return RecoveryDecision.continue_at(RESTORE_FINALIZE)
    if restore_terminal:
        return RecoveryDecision.continue_at(RESTORE_REPORT_FAILURE)
    return _ambiguous(
        f"Checkpoint {checkpoint!r} does not match the cluster (namespace present: "
        f"{observed.namespace_present}, terminating: {observed.namespace_terminating}; "
        f"Velero Restore present: {restore_present}, phase: {observed.restore_phase!r})."
    )


def decide(
    kind: AgentOperationKind,
    checkpoint: str | None,
    observation: RecoveryObservation,
    in_place: bool,
) -> RecoveryDecision:
    """Decide whether a resumed operation continues, and from which stage.

    Args:
        kind: The operation's kind. Only ``velero_backup`` and
            ``velero_restore`` resume.
        checkpoint: The last checkpoint the operation recorded, or None.
        observation: What the agent observed in the cluster.
        in_place: For ``velero_restore``, whether the restore replaces the
            deployment's own namespace. Ignored for other kinds.

    Returns:
        ``continue_from`` a stage of the kind's handler, or ``fail`` with a
        reason that says manual recovery is required.
    """
    if kind is AgentOperationKind.VELERO_BACKUP and isinstance(
        observation, VeleroBackupObservation
    ):
        return _decide_backup(checkpoint, observation)
    if kind is AgentOperationKind.VELERO_RESTORE and isinstance(
        observation, VeleroRestoreObservation
    ):
        return _decide_restore(checkpoint, observation, in_place)
    return _ambiguous(f"{kind.value} operations are not resumed.")
