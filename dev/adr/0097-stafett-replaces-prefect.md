# ADR-097: Styrmin Runs Its Asynchronous Work on Stafett, Inside the Server and the Agent

**Status**: Accepted
**Date**: 2026-12-28
**Source**: [specs/035-stafett-orchestration/spec.md](../../specs/035-stafett-orchestration/spec.md),
[research.md](../../specs/035-stafett-orchestration/research.md) (D1 to D26),
[pull request 661](https://github.com/opsmill/styrmin/pull/661)
**Related**: supersedes [ADR-074](0074-bsl-keys-passed-to-flows-in-prefect-secret-block.md) and the
transport of [ADR-091](0091-agent-work-as-agent-operations-under-a-lease.md); amends
[ADR-092](0092-agent-identity-styrmin-agent-token.md),
[ADR-095](0095-one-top-level-operation-per-deployment-reservation.md) and
[ADR-096](0096-server-decided-recovery-with-checkpoints-ahead-of-work.md); keeps
[ADR-093](0093-driver-actions-run-in-monty-in-the-agent.md) and
[ADR-094](0094-component-profiles-for-previous-and-target.md)

## Context

Styrmin ran its asynchronous work on Prefect. An operator had to run and monitor a Prefect server,
a Prefect database and a `task-worker`, next to the Styrmin server. Pull request 661 removed Prefect
from the agent, but it kept Prefect for the workflows of the server and added a second mechanism of
its own for the agent: a table of operations, a lease, a sweeper and eight GraphQL operations.

The work of Prefect and the records of Styrmin were in two databases. When a process stopped between
the two writes, a task stayed without a flow run, or a flow run waited for a task that did not exist.

## Decision drivers

- One mechanism for the server and the agent.
- A request and the work that it starts are saved together or not at all.
- The server never calls the agent.
- A driver action runs only in the Monty sandbox and cannot name another deployment.
- An operator runs no process and no database for the workflows in addition to Styrmin.

## Considered options

1. Stafett in the server process, and a remote Stafett worker in the agent.
2. Stafett with a separate worker Deployment for the workflows of the server.
3. Prefect in the server and the mechanism of pull request 661 for the agent.

## Decision

Option 1.

- **Storage.** Stafett stores its runs, events and schedules in the database of Styrmin, in tables
  with the prefix `stafett_`. An Alembic revision creates them.
- **Workflows.** The server executes them in its own process, on the queue `server`, with 50 slots.
  A run that waits for another run uses no slot. When the server restarts, an unfinished workflow
  runs again from its start. Each child run has a fixed key, so the second execution finds the first
  child.
- **Start in a transaction.** A service starts a workflow with `WorkflowStarter`, in the transaction
  that writes the task and the instance. The run starts when the transaction commits.
- **Agent operations.** An agent operation is a child run on the queue `agent-v2`. The agent claims
  it through the worker API of Stafett, which the server mounts at `/stafett`. The claim is a request
  that the server holds for up to 20 s. The lease lasts 45 s and the agent extends it every 5 s.
- **Identity.** `AgentSessionAuth` accepts only a session of `styrmin-agent`, and only for the agent
  queue of the server's release. The version in the queue name keeps an agent of another release from
  receiving work.
- **GraphQL for sensitive data.** Stafett stores inputs, results and logs in plain text. The agent
  therefore reads instance contexts and credentials with `agentOperationInput` and
  `agentOperationCredentials`, and writes steps with `recordAgentOperationStep`. The server answers
  only while the agent executes the current attempt of the run.
- **Driver hooks.** A primitive that changes the deployment starts the server task
  `run_hook_primitive` as a child run. The server takes the deployment from the run, so a hook
  cannot act on another one.
- **Recovery.** `velero_backup` and `velero_restore` run again after a lost agent, for up to 5
  losses. The agent decides the stage from the last checkpoint and the state of the cluster, with
  the rules of ADR-096. Every other kind fails with `AGENT_LOST`, and a hook never runs twice.
- **End of the records.** A workflow writes the final state of its task, backup or restore. When it
  cannot, a trigger on the failure or the cancellation of the run starts `settle_run`, which stops
  the open child runs, fails the record and releases the deployment. `repair_orphans` does the same
  every 5 minutes for a record without a run.
- **Credentials.** The server reads the S3 keys from the row of the backup storage location. The
  environment values of a `runJob` task are in the table `jobenvironment` until the task ends.
- **Observation.** An administrator reads the runs with the read-only API at `/stafett/api/v1/runs`.
- **Source.** `opsmill/stafett` is the Git submodule `vendor/stafett`.

Option 2 keeps a Deployment that an operator has to size and monitor. The tasks do not change when it
is added later, so it stays possible. Option 3 keeps both mechanisms.

## Consequences

- Good, because an install has two fewer Deployments and one database fewer.
- Good, because a request and its work are one transaction. A task without a run can no longer appear
  when the server stops.
- Good, because a server restart continues the work. With Prefect, the flow run failed.
- Good, because the agent needs only the Styrmin URL and its token.
- Bad, because the workflows share the process of the API server. A restart of the server interrupts
  all of them, and one that blocks the event loop delays the API.
- Bad, because the web interface of Prefect is gone. Users view steps on the deployment page, and
  administrators read runs as JSON.
- Bad, because `opsmill/stafett` is private. Each clone, image build and CI job needs read access to
  it. CI reads the secret `STAFETT_READ_TOKEN`.
- Bad, because Stafett is a prototype that no other product runs in production yet.
- Bad, because the S3 keys and the job values are plain text in the database. The keys were before,
  in the same column; the job values were encrypted by Prefect.
- Bad, because work that Prefect ran at the time of the upgrade cannot continue. The revision marks
  it as failed.
- The columns `task.prefect_flow_run_id` and `backupschedule.prefect_deployment_id` stay for one
  release, because the previous release serves requests while the new one starts. A revision of the
  next release drops them.
- An environment clone that stops after it started to create deployments does not repeat that part.
  It records an error for each missing deployment.

## Confirmation

- `backend/tests/integration/orchestration/` runs the workflows on SQLite and PostgreSQL: restart,
  cancellation, lost agent, trigger and repair.
- `backend/tests/integration/db/test_migrations_match_models.py` applies the revision.
- The E2E tests `test_server_restart_recovery.py`, `test_agent_work.py`, `test_agent_auth.py` and
  `test_agent_replacement_recovery.py`. The results are in
  [local-validation.md](../../specs/035-stafett-orchestration/local-validation.md).
