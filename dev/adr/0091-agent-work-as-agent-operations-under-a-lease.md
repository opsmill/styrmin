# ADR-091: The Agent Pulls Its Work as Agent Operations and Holds a Lease While It Runs Each One

**Status**: Accepted; its transport is superseded by [ADR-097](0097-stafett-replaces-prefect.md) (2026-12-28). An agent operation is a Stafett
run, not a row of `agentoperation`. The claim, the lease, the sweeper, the capacity rule and the
protocol header on claims described below no longer exist. The seven kinds, the arguments without
credentials and the direction from the agent to the server stay
**Date**: 2026-12-20
**Source**: [specs/agent-without-prefect/spec.md](../../specs/agent-without-prefect/spec.md),
[research.md](../../specs/agent-without-prefect/research.md) (R1, R3, R6, R9, R12, R13),
[contracts/agent-api.graphql](../../specs/agent-without-prefect/contracts/agent-api.graphql),
[contracts/operation-kinds.md](../../specs/agent-without-prefect/contracts/operation-kinds.md)
**Related**: supersedes [ADR-002](0002-shared-async-event-loop-kopf-prefect.md) and
[ADR-006](0006-prefect-crd-intent-declaration.md); amends
[ADR-074](0074-bsl-keys-passed-to-flows-in-prefect-secret-block.md);
[ADR-092](0092-agent-identity-styrmin-agent-token.md) (agent identity),
[ADR-095](0095-one-top-level-operation-per-deployment-reservation.md) (reservation),
[ADR-096](0096-server-decided-recovery-with-checkpoints-ahead-of-work.md) (recovery)

## Context

Before this decision the agent ran a Prefect process worker on `user-work-pool`, next to the
kopf operator and the status reporter (ADR-002). The server and the task-worker started agent
work with `arun_deployment` or `run_deployment_or_fail`, and agent flows started other agent
flows: one upgrade held three flow runs at once (research, "Findings"). Because of that worker:

- an administrator had to connect every agent to the Prefect server;
- a flow run on the agent did not survive the loss of the worker, and nothing decided what
  happened to the work;
- each flow run got the agent's whole environment, so a token in the agent pod's environment
  would be readable by every driver action.

Constitution §III (1.5.0) requires durable agent operations and a server that never calls the
agent.

## Decision drivers

- The server never calls the agent. The agent only makes outbound requests.
- Agent work survives a restart of the server, the task-worker or the agent.
- Two agent replicas never run the same work.
- A lost agent is detected within 60 s (SC-007).
- Child work of an upgrade can never be blocked by the upgrade that waits for it (FR-023).
- Server-side Prefect (the task-worker, `styrmin-work-pool`, the internal flows) stays.

## Considered options

1. A row per piece of agent work in the database, claimed by the agent through a GraphQL API and
   held under a lease.
2. A custom resource per operation, reconciled by the operator.
3. A second workflow engine on the agent.
4. A long-lived connection on which the server pushes work to the agent.

## Decision

Option 1.

- **Agent operations.** The server stores each piece of agent work as a row of the
  `agentoperation` table. There are seven kinds: `create_instance`, `update_instance`,
  `upgrade_instance`, `run_job_command`, `velero_backup`, `velero_restore` and `sync_bsl`.
  Server-side code calls `run_agent_operation`
  (`services/agent_operations/dispatch.py`), which creates the row and, when the caller waits,
  polls it every 1 s for the first 30 s and every 5 s after that.
- **Arguments hold no credentials.** An operation's arguments are ids and values that are not
  sensitive. The agent fetches contexts, custom resource bodies and the hook source with
  `agentOperationInput`, which the server builds from existing records and does not store. It
  fetches the keys of a backup storage location (`sync_bsl`) and the environment values of a job
  (`run_job_command`) with `agentOperationCredentials`, which reads them from the server-side
  Prefect Secret blocks `styrmin-bsl-<id>-credentials` and `styrmin-job-<task_id>-env` while the
  lease is valid. This amends ADR-074: the keys stay in the block on the server, and the agent no
  longer reads Prefect.
- **Claim.** The agent asks for work every 2 s with `claimAgentOperations`. The claim uses
  `SELECT … FOR UPDATE SKIP LOCKED`, ordered by creation time.
- **Lease.** A claim sets the operation `running`, gives it a random `lease_id`, and sets
  `lease_expires_at` to 30 s after the database clock's `now()`. The agent renews the lease every
  10 s. Every request made under an operation (renew, step, checkpoint, observation, child task,
  input, credentials, complete) names the operation and its `lease_id`, and is refused with
  `AGENT_LEASE_INVALID` unless the operation is `running` and the lease matches and has not
  expired. On that error the agent cancels the handler and writes nothing more about the
  operation.
- **Sweeper.** Every API server process runs a sweeper every 10 s. It applies the recovery rule
  of ADR-096 to operations whose lease has expired, fails `pending` operations that no agent
  claimed within 10 minutes with `AGENT_UNAVAILABLE`, releases reservations that nothing holds any
  more (ADR-095), and logs a warning when operations have waited 5 minutes with no claim.
- **Parent ends first.** When a task, backup or restore reaches a terminal state, the server
  fails its unfinished operations with `PARENT_ENDED` in the same transaction.
- **Capacity.** `agent.maxConcurrentOperations` (default 8) limits only top-level operations.
  The operations of a child task (`counts_toward_capacity = false`) are always returned by a
  claim.
- **Protocol version.** Every agent request carries `X-Styrmin-Agent-Protocol: 1`. The server
  refuses a missing or different value with `AGENT_PROTOCOL_MISMATCH` (HTTP 426), and the agent
  then claims nothing.
- **The agent process.** One event loop runs the kopf operator, the status reporter and the
  operation loop (`entrypoint/combined.py`). The agent has no Prefect code and no Prefect
  settings. The agent keeps no state on disk.
- **Cutover.** At the server's first start after the upgrade, the task-worker setup fails every
  running task that waits on a run of `user-work-pool` with `AGENT_CUTOVER`, then deletes the
  pool's deployments and the pool.

Option 2 gives the server write access to the cluster for every operation and moves the recovery
rules into the operator. Option 3 is out of the brief's scope. Option 4 has the server call the
agent.

The agent still writes intent as `StyrminDeployment` custom resources, and the operator still
owns the Kubernetes resources, as ADR-006 decided. What ADR-006 assigned to Prefect flows on the
agent is now done by the handlers of agent operations (`agent/handlers/`).

## Consequences

- Good, because an agent needs only the Styrmin API URL and a token: no Prefect URL, work pool or
  Prefect access.
- Good, because the work and its state are rows in PostgreSQL, so a restart of any process does
  not lose them, and the server decides what happens to work whose agent stopped.
- Good, because an upgrade cannot block on its own child tasks: their operations do not count
  toward the agent's capacity.
- Bad, because the sweeper and the polling of waiting flows add database queries every few
  seconds, even when nothing runs.
- Bad, because an agent and a server of different releases cannot work together. The upgrade
  instructions require that no task, backup or restore is running before the upgrade.
- Bad, because a task that waited on `user-work-pool` at the time of the upgrade fails with
  `AGENT_CUTOVER` and must be started again.
- The detection time of a lost agent is at most 40 s: 30 s of lease plus up to 10 s until the
  next sweep.

## Confirmation

- Unit tests of `repository/agent_operation.py` and `services/agent_operations/` cover claim,
  renew and complete, the lease rules and the sweeper.
- The E2E suites for create, upgrade, backup, restore, task steps and local driver actions run on
  this transport. `test_concurrent_upgrades_full_capacity.py` runs two upgrades with
  `maxConcurrentOperations=1`. `test_agent_without_prefect_access.py` runs the agent with a
  NetworkPolicy that denies the Prefect server.
