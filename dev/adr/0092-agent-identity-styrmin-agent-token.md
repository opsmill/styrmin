# ADR-092: The Agent Calls the API as the Built-In `styrmin-agent` User With a Token From a Helm Secret

**Status**: Accepted; amended by [ADR-097](0097-stafett-replaces-prefect.md) (2026-12-28): the same token authenticates the agent on the worker
API of Stafett
**Date**: 2026-12-20
**Source**: [specs/agent-without-prefect/research.md](../../specs/agent-without-prefect/research.md)
(R2, R9, R11); [issue #396](https://github.com/opsmill/styrmin/issues/396)
**Related**: supersedes [ADR-059](0059-driver-action-api-tokens.md);
[ADR-016](0016-authentication-and-sessions.md) (sessions and bearer tokens),
[ADR-017](0017-authorization-model.md) (default-deny gate and allow-list),
[ADR-091](0091-agent-work-as-agent-operations-under-a-lease.md) (agent operations)

## Context

ADR-059 gave driver actions a short-lived token of the `styrmin-actions` user, passed in
`STYRMIN_TOKEN` through Prefect job variables, so that the primitives could call the API. With
agent operations (ADR-091), the agent itself calls the agent API, and the primitives run in the
agent and call it under the operation's lease. The agent needs an identity of its own.

Issue #396 also lists entry points that the agent and the task-worker called without credentials:
`reportPodStatuses`, `reportDeploymentStatuses`, `Query.environments` (read by the status
reporter), `Mutation.callback` and `GET /deployments/{id}/context`.

## Decision drivers

- Least privilege (FR-006): the agent identity cannot change deployments, manage users or read
  administrative data.
- The bundled install needs no manual step.
- The token never reaches a driver action or the task-worker.
- An administrator can rotate and revoke the token.
- Every unauthenticated agent-facing request is refused (SC-005).

## Considered options

1. A built-in user `styrmin-agent` with a token from a Helm Secret, and a permission class that
   admits only that user to the agent fields.
2. A new role for the agent.
3. An admin mutation and a `styrminctl` command that create and revoke agent tokens.
4. Kubernetes service-account token review.

## Decision

Option 1.

- **The user.** `ensure_agent_service_account` (`services/auth/bootstrap.py`) creates
  `styrmin-agent` with the `READ_ONLY` role and an unusable password hash. `login`, `createUser`,
  `resetUserPassword` and `changePassword` refuse it, as they refuse `styrmin-actions`. An existing
  row is kept as it is, so an administrator who deactivates it keeps that choice.
- **The permission.** `IsAgentServiceAccount` (`api/auth/permissions.py`) admits only that user,
  after `RequiresRole(Role.READ_ONLY)`. It guards the agent API, `agentDeployments`,
  `reportPodStatuses` and `reportDeploymentStatuses`. Every other field keeps its role check.
- **The token.** The `styrmin` chart creates the key `agent-token` in its Secret with a random
  value on first install, and keeps the value on upgrade through Helm `lookup`. With
  `secrets.existingSecret`, the administrator provides the key. Only the API server receives it,
  as `STYRMIN_AGENT_TOKEN`; the task-worker does not. At startup, when the setting is present, the
  server makes that token the only session of `styrmin-agent`, with an expiry of 365 days from the
  start, and deletes every other session of the user.
- **The agent side.** The agent chart mounts the key read-only at `/var/run/styrmin/agent-token`
  from the Secret named by `agent.token.existingSecret` (default `styrmin-secrets`) and
  `agent.token.key` (default `agent-token`). The agent reads the file
  (`STYRMIN_AGENT_TOKEN_FILE`). The token is never an environment value, so the Monty worker
  processes, which start with an empty environment, do not inherit it.
- **Rotation.** Change the `agent-token` value, then restart the server and the agent.
- **Revocation.** Rotate the token, or deactivate `styrmin-agent`: deactivation deletes all of the
  user's sessions.
- **The other entry points of #396.** The status reporter reads `agentDeployments` instead of
  `environments`, which now requires `READ_ONLY`. `Mutation.callback` requires the
  `styrmin-actions` user (`IsActionsServiceAccount`), and the task-worker's
  `orchestration_callback` sends the action token. `GET /deployments/{id}/context` returns 401
  without a token and 403 unless the caller is `styrmin-agent` or has at least `READ_WRITE`. The
  allow-list holds only `login`, `logout`, `currentUser` and `ok`.
- **The action token.** Driver actions no longer receive a token. The `styrmin-actions` user and
  its per-reconcile session remain for the server-side flows on the task-worker, which use it for
  `recordStep` and `callback`.

Option 2 does not fit: roles are ordered, so an agent role would include every lower role.
Option 3 adds GraphQL surface for a case that changing the Secret already covers. Option 4 needs
the server to call the cluster's TokenReview API, which an agent on another cluster would need to
reach.

## Consequences

- Good, because the bundled install creates and wires the token with no manual step.
- Good, because the agent identity can call only the agent fields and the fields that
  `READ_ONLY` allows.
- Good, because no field the agent or the task-worker calls is open without a token.
- Bad, because a token that leaks stays valid until the Secret is rotated and the server
  restarts, or until the user is deactivated. The session lasts 365 days and is refreshed at each
  start.
- Bad, because a Kubernetes Secret can be mounted only in its own namespace: an agent installed in
  another namespace needs a copy of the token in a Secret there.
- Bad, because every agent of the installation shares one token. A token per cluster needs a scope
  column on `Session`; Styrmin supports one cluster.
- An agent from before this change sends no token and no protocol header, so the server refuses
  it.

## Confirmation

- `backend/tests/unit/api/test_mutation_authz_coverage.py` fails when a field is added to the
  allow-list or left without a guard.
- The E2E test `test_agent_auth.py` checks that agent API requests without the agent token are
  refused.
