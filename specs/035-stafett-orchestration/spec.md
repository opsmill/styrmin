# Feature Specification: Orchestration with Stafett

**Feature Branch**: `claude/loving-curie-fszmig`
**Created**: 2026-12-28
**Status**: Implemented on the branch, not reviewed
**Input**: "Replace Prefect with Stafett. Reimplement the idea that was started in [pull request 661](https://github.com/opsmill/styrmin/pull/661) with a better implementation. Keep Monty on the remote agent to secure the execution of the remote code. Use Stafett for the server-side worker as well, and completely replace Prefect."

## Summary

Platform operators run a Prefect server, a Prefect database and a task worker beside Styrmin. Work is lost or stays unfinished when one of these processes stops at the wrong time, and [pull request 661](https://github.com/opsmill/styrmin/pull/661) solves this for the agent only, with a large amount of code that Styrmin would maintain.

Needed: one Styrmin server and one agent for each cluster, no Prefect, and work that continues or fails with a clear error after a restart. Driver code keeps running in the Monty sandbox.

Not decided: the licence and the visibility of the Stafett repository.

## User Scenarios & Testing

### User Story 1 - Deploy and upgrade an application without Prefect (Priority: P1)

A user creates a deployment or changes its version. They view the task and its steps while the agent applies the change, and the driver hooks run in the sandbox.

**Why this priority**: every other use of Styrmin depends on it.

**Independent Test**: install Styrmin without Prefect, create a deployment, change its version, and read the task and its steps.

**Acceptance Scenarios**:

1. **Given** an installation without Prefect, **When** a user creates a deployment, **Then** the task succeeds and the deployment becomes `RUNNING`.
2. **Given** a driver whose upgrade hook stops components, **When** a user upgrades the deployment, **Then** the child task appears below the hook step, and the hook continues after the child task succeeds.
3. **Given** a hook that raises an error, **When** a user upgrades, **Then** the hook step and the task fail with that error, and the deployment accepts a new request.
4. **Given** a task in progress, **When** a user changes the same deployment, **Then** the request is refused with `DEPLOYMENT_BUSY`.

### User Story 2 - Continue after the server restarts (Priority: P1)

An operator upgrades or restarts the Styrmin server while a task, a backup or a restore is in progress.

**Why this priority**: the server now executes the workflows itself, so each upgrade of Styrmin restarts them.

**Independent Test**: start a task whose agent work takes several minutes, delete the server pod, and check that the task ends with the result of the agent work and that the agent executed the work once.

**Acceptance Scenarios**:

1. **Given** agent work in progress, **When** the server restarts, **Then** the agent continues, and the task ends with the result of the same work.
2. **Given** a backup whose Velero object is being created, **When** the server restarts, **Then** Styrmin does not create a second Velero object.
3. **Given** an environment clone that has created some of its deployments, **When** the server restarts, **Then** the clone ends with an error for each deployment that it did not create.

### User Story 3 - Recover after the agent is lost (Priority: P1)

The agent pod is deleted or its node stops.

**Independent Test**: delete the agent pod during an upgrade hook and during a backup.

**Acceptance Scenarios**:

1. **Given** an upgrade hook in progress, **When** the agent is lost, **Then** the task fails within two minutes, the hook is not executed again, and the deployment accepts a new request.
2. **Given** a backup in progress, **When** the agent is replaced, **Then** the new agent continues with the same Velero backup.
3. **Given** a restore that has deleted the namespace and not recorded the next stage, **When** the agent is replaced, **Then** the restore fails with the reason when Styrmin cannot tell how far it got.
4. **Given** no agent, **When** a user changes a deployment, **Then** the task fails after 10 minutes with an error that says that no agent took the work.

### User Story 4 - Install and operate fewer components (Priority: P2)

An operator installs Styrmin with Helm or Docker Compose.

**Acceptance Scenarios**:

1. **Given** the default Helm values, **When** an operator installs Styrmin, **Then** the release has no Prefect server, no Prefect database and no task worker.
2. **Given** an installation that used Prefect, **When** the operator upgrades, **Then** the server adds its new tables, marks work that Prefect had not finished as failed, and releases the deployments.
3. **Given** a deployment of the application Infrahub, which has its own Prefect server, **When** the operator upgrades Styrmin, **Then** that Prefect server does not change.

### User Story 5 - Keep driver code isolated (Priority: P1)

A driver author supplies `actions.py`. The agent executes it in Monty, with the primitives of Styrmin only.

**Acceptance Scenarios**:

1. **Given** a hook that opens a file or imports a module that is not allowed, **When** the agent executes it, **Then** the hook fails.
2. **Given** a hook that starts a child task, **When** the server receives the request, **Then** the child task acts on the deployment of the hook, whatever the hook supplies.

### Edge Cases

- The server loses its lease on a workflow while the agent works: the new attempt receives the same agent run.
- The agent works on a run that the server has given up: each request of the agent is refused, and the agent stops the work.
- An agent of another release connects: it asks for a queue that the server does not serve, and the server refuses it.
- A job has environment values: they are not saved in the Stafett tables, in a step or in a log.
- A user cancels nothing today: Styrmin has no cancel request, and this feature adds none.

## Requirements

### Functional Requirements

- **FR-001**: Styrmin MUST NOT import, install or start Prefect on the server, the agent, the CLI or the SDK.
- **FR-002**: The server MUST execute its workflows with Stafett in the API server process.
- **FR-003**: The agent MUST receive its work with the Stafett worker API, over HTTPS, from the queue of its own protocol version.
- **FR-004**: The record of a task, backup, restore or clone and the run that executes it MUST be saved in one transaction where the service creates both, so that neither exists without the other. Backups, restores and clones are saved first, and a record whose run does not start is failed (D10).
- **FR-005**: A server workflow that is interrupted MUST be executed again, and MUST NOT repeat agent work that was started.
- **FR-006**: A driver hook and a job command MUST NOT be executed a second time after the agent is lost.
- **FR-007**: A Velero backup or restore MUST continue from its last recorded stage, or fail when the cluster state does not match any stage.
- **FR-008**: Driver code MUST run only in the Monty sandbox of the agent.
- **FR-009**: A child task that a hook starts MUST act only on the deployment of that hook.
- **FR-010**: Values of credentials MUST NOT be inputs, results, logs or checkpoints of a run. The agent MUST read them from Styrmin while it holds the run.
- **FR-011**: Each request of the agent that changes a record MUST be refused when the agent no longer holds the run.
- **FR-012**: A task, backup or restore whose run fails without recording a result MUST become failed, with the reason, and its deployment MUST accept new requests once no agent run on the deployment executes.
- **FR-013**: Agent work that no agent takes in 10 minutes MUST fail.
- **FR-014**: The daily removal of expired sessions and the daily telemetry report MUST continue.
- **FR-015**: An upgrade from a release with Prefect MUST mark unfinished work as failed and release its deployments.
- **FR-016**: Stafett MUST be a git submodule at a fixed commit.

### Key Entities

- **Run**: one execution of a workflow or of agent work. Stafett owns it.
- **Task, Backup, Restore, Environment clone**: what users view. Each one refers to its run where a user or operator needs it.
- **Deployment reservation**: the holder of a deployment while it changes.
- **Job environment**: the environment values of a job, until the job ends.

## Success Criteria

- **SC-001**: A default Helm installation has at least three workloads fewer: the Prefect server, its database and the task worker.
- **SC-002**: The lock file of Styrmin contains no Prefect package.
- **SC-003**: A server restart during agent work ends in the correct final state, in a test that stops the server process.
- **SC-004**: The loss of an agent during a hook ends the task in less than two minutes.
- **SC-005**: Styrmin contains less orchestration code than pull request 661.

## Assumptions

- One agent executes the work of one Styrmin server, because Styrmin supports one cluster.
- The API server and the agent are upgraded together, as the installation guide says.
- Each person and each CI job that builds Styrmin has read access to the Stafett repository.
