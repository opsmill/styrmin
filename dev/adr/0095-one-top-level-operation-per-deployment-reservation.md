# ADR-095: One Top-Level State-Changing Operation per Deployment, Held by a Deployment Reservation Row

**Status**: Accepted; amended by [ADR-097](0097-stafett-replaces-prefect.md) (2026-12-28): `settle_run` and `repair_orphans` release a
reservation that its holder left, instead of the sweeper
**Date**: 2026-12-20
**Source**: [specs/agent-without-prefect/research.md](../../specs/agent-without-prefect/research.md)
(R4), critique E1 and P4 in
[critique-20261220-1900.md](../../specs/agent-without-prefect/critiques/critique-20261220-1900.md)
**Related**: [ADR-091](0091-agent-work-as-agent-operations-under-a-lease.md) (agent operations),
[ADR-096](0096-server-decided-recovery-with-checkpoints-ahead-of-work.md) (recovery)

## Context

Nothing stopped two requests from changing one deployment at the same time. `apply_state` always
created a task, and the guards of backups and restores were not atomic. An upgrade could run
while a restore deleted the namespace, and the Job of one action could be deleted by another
(ADR-081 refused to delete a running Job for this reason). With agent operations, an operation can
also outlive the server flow that waited for it, so a new request could overlap work that the
agent still runs.

## Decision drivers

- Of two concurrent state-changing requests on one deployment, exactly one wins (FR-022).
- The request that loses changes nothing (FR-024) and tells the user what blocks it.
- The child tasks of a hook (`stop_components`, `start_components`, `upgrade_deployment_version`)
  run under their parent and are not blocked by it (FR-023).
- The lock survives restarts, and a crash does not leave a deployment blocked for good.

## Considered options

1. A `deploymentreservation` table with the deployment id as its primary key, inserted in the
   transaction that creates the task, backup or restore.
2. A `busy_task_id` column on `Deployment`.
3. PostgreSQL advisory locks.

## Decision

Option 1.

- **Reserve.** A state-changing request inserts a reservation row (`holder_kind` `task`,
  `backup` or `restore`, and the holder's id) in the transaction that creates its holder
  (`services/reservations.py`). The primary key makes exactly one of two concurrent inserts win.
  The loser gets `DEPLOYMENT_BUSY` and its transaction rolls back. The message names the blocking
  holder's kind, id and type of work, for example
  `The deployment is busy: task <id> (upgrade_instance) is in progress on it.`
- **Which requests reserve.** Deployment create, update, upgrade and delete; `stopComponents` and
  `startComponents` without `startedByStepId`; `runJob`; backup and restore. Read-only requests
  never reserve.
- **Children.** A task whose `started_by_step_id` leads to a step of the task that holds the
  reservation for the same deployment runs under that reservation and does not reserve.
- **Release.** When a holder reaches a terminal state, the same transaction fails its unfinished
  agent operations with `PARENT_ENDED`, and releases the reservation when no agent operation on
  the deployment is still `running` (or failed with `PARENT_ENDED` under a lease that has not
  expired). Otherwise the sweeper releases it once those operations stop. The sweeper also
  releases a reservation whose holder has ended, when the reservation is at least 60 s old.
- **Environment operations.** Environment backup, environment restore and clone reserve each
  constituent deployment in turn. A busy constituent is recorded as a constituent error or a skip
  (`DEPLOYMENT_BUSY`); the others continue. The target name of a clone is checked but not
  reserved.

Option 2 does not fit holders that are backups or restores, and every flow would edit the
deployment row. Option 3 ties the lock to a connection, which does not live as long as the
holder.

## Consequences

- Good, because overlapping operations on one deployment are refused at the request, with a
  message that names what to wait for, instead of failing later in the cluster.
- Good, because an operation that outlived its waiting flow keeps the deployment reserved until
  the agent stops it, so a new operation cannot run beside it.
- Bad, because a user must wait for the blocking work to end and send the request again; nothing
  queues it.
- Bad, because a reservation can stay up to one lease and one sweep (about 40 s) after the agent
  that ran the work was lost.
- Bad, because environment operations are not atomic across deployments: some constituents can
  run while others are skipped as busy.

## Confirmation

- `backend/tests/unit/services/test_deployment_reservation.py` and
  `backend/tests/unit/agent_operations/test_deployment_reservation_repository.py` cover the
  races, the child rule and the release.
- The E2E test `test_backup_upgrade_restore_isolation.py` runs the combined journey with a second
  deployment.
