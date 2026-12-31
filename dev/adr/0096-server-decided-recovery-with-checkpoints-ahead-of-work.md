# ADR-096: The Server Decides How Interrupted Agent Work Continues, From Checkpoints the Agent Writes Before Each Step

**Status**: Accepted; amended by [ADR-097](0097-stafett-replaces-prefect.md) (2026-12-28): the rules did not change, but the agent applies them
(`agent/runtime/recovery.py`), the checkpoint is part of the Stafett run, and an operation fails
after more than 5 lost agents instead of 3 attempts
**Date**: 2026-12-20
**Source**: [specs/agent-without-prefect/research.md](../../specs/agent-without-prefect/research.md)
(R5, and the finding "A restore cannot be resumed safely from cluster state alone"),
[contracts/operation-kinds.md](../../specs/agent-without-prefect/contracts/operation-kinds.md)
("Checkpoints and recovery rules")
**Related**: [ADR-091](0091-agent-work-as-agent-operations-under-a-lease.md) (agent operations and
leases), [ADR-073](0073-kubernetes-objects-named-and-found-by-record-id.md) (objects found by
record id), [ADR-087](0087-restore-of-earlier-instance-backup-activates-that-instance.md)
(adoption after an in-place restore)

## Context

When an agent stops while it runs an operation, its lease expires (ADR-091) and someone must
decide what happens to the work. Replaying a driver hook can repeat a migration. A restore cannot
be resumed from cluster state alone: when the namespace is absent and no Velero Restore exists,
the cluster does not show whether this restore deleted the namespace, and the steps the agent
wrote are best effort. Velero objects carried no record-id label, and a user can name a backup.

## Decision drivers

- The server decides; the agent observes and executes (constitution §III).
- A hook is never replayed (FR-025).
- A backup or a restore resumes when its state is unambiguous (FR-026), and never deletes a
  namespace twice (FR-027).
- When the state is ambiguous, Styrmin changes nothing more and asks for manual recovery.

## Considered options

1. A fixed recovery class per kind. Resumable kinds write a checkpoint before each destructive or
   creating step, and the server decides from the last checkpoint and what the agent observes.
2. Derive the stage from cluster state alone.
3. Save and resume interpreter sessions.

## Decision

Option 1.

- **Recovery class per kind** (`domain/agent_operations.py`). `create_instance`,
  `update_instance`, `upgrade_instance`, `run_job_command` and `sync_bsl` are `fail`: on lease
  expiry the operation fails with `AGENT_LOST`. The waiting server flow fails the open steps and
  the task. Completed steps stay, a Job that a hook started keeps running, and the hook is not run
  again. `velero_backup` and `velero_restore` are `resume`: the operation goes back to `pending`
  with `attempt + 1`, the same id, the same arguments and its last checkpoint. After 3 attempts it
  fails with `AGENT_LOST`.
- **Checkpoints written ahead of the work.** Before each step that creates or deletes something,
  the agent records a checkpoint with `recordAgentOperationCheckpoint` and waits for the server to
  accept it; after it confirms the result, it records the next one. Backup:
  `backup_create_requested`, `backup_created`, `backup_terminal`. Restore:
  `namespace_delete_requested`, `namespace_deleted`, `restore_create_requested`,
  `restore_created`, `restore_terminal`, `finalize_requested`, `finalized`.
- **Observation and decision.** A resumed operation reports what it reads in the cluster with
  `observeAgentOperation`: whether the Velero object exists and its phase, and for a restore
  whether the namespace exists and is terminating. The server's pure function `decide`
  (`services/agent_operations/recovery.py`) returns the stage to continue from, or fails the
  operation with `RECOVERY_AMBIGUOUS` and the reason "Manual recovery is required". Examples:
  - a backup whose Velero Backup exists and is not finished: continue monitoring it;
  - a restore that asked to delete the namespace, with the namespace absent and no Restore:
    continue at the creation of the Restore, without deleting the namespace again;
  - a restore with the namespace still terminating: wait until it is gone;
  - a restore whose namespace is active after `namespace_delete_requested`: fail;
  - a Restore in phase `Completed`: continue at finalization, which re-applies the restored
    resources and is safe to repeat;
  - a `finalized` checkpoint: only collect the result;
  - any combination that no rule names: fail with `RECOVERY_AMBIGUOUS`.
- **Labels.** Velero Backups and Restores carry `styrmin.io/backup-id` and `styrmin.io/restore-id`.
  Recovery finds them by label, as ADR-073 requires.
- **After the agent.** For an in-place restore, the server-side `execute_restore` flow still runs
  `adopt_restored_instance` (ADR-087).

Option 2 cannot tell "this restore deleted the namespace" from "the namespace never existed".
Option 3 is out of the brief's scope.

## Consequences

- Good, because a backup or a restore interrupted by an agent replacement finishes on the new
  agent when its state is clear, without a person.
- Good, because the one ambiguous restore stage is decided by a checkpoint the server has
  accepted, not by best-effort steps.
- Bad, because an interrupted hook is not resumed: the task fails with `AGENT_LOST`, a Job the hook
  started can keep running, and the user must check the cluster and start the upgrade or the
  create again.
- Bad, because `RECOVERY_AMBIGUOUS` needs a person to inspect the namespace and the Velero objects.
- Bad, because each checkpoint is a round trip to the server before the step, which adds latency
  to every backup and restore.
- The recovery rules live on the server, so a change to them needs no new agent.

## Confirmation

- `backend/tests/unit/services/agent_operations/test_recovery_decisions.py` has one test per rule.
- `backend/tests/unit/test_restore_recovery_cross_target.py` covers a cross-target restore.
- The E2E test `test_agent_replacement_recovery.py` deletes the agent pod at each recovery stage.
