# Feature Specification: Agent without Prefect

**Feature Branch**: `dgarros/brain-prefect`

**Created**: 2026-12-20

**Status**: Draft

**Input**: The idea brief [Styrmin — Agent without Prefect](https://app.notion.com/p/opsmill/Styrmin-Agent-without-Prefect-Idea-brief-43c228b8302581edb20bdb6f90feb895) (Notion, 2026-12-20, "Ready for specification"). The earlier draft [`design.md`](design.md) in this directory is technical research for the plan, not a source of decisions.

## Problem

The Styrmin agent runs a Prefect worker next to the operator and the status reporter ([`design.md`](design.md), "How the agent uses Prefect today"). Because of that worker:

- An administrator who installs or replaces an agent must connect it to the Prefect server and give it Prefect access.
- A driver action runs as Python code with the agent's Kubernetes permissions and a Styrmin API token in its environment ([ADR-059](../../dev/adr/0059-driver-action-api-tokens.md)). An action can act on any deployment the agent can reach.
- The agent clones the driver's Git repository, with the driver's Git credentials, before it runs an action ([ADR-079](../../dev/adr/0079-driver-actions-import-only-from-their-driver-directory.md), [ADR-080](../../dev/adr/0080-action-deployments-keyed-by-driver-directory.md), [ADR-081](../../dev/adr/0081-local-driver-actions-check-their-files-at-the-driver-path.md)).
- A driver author who needs to run a migration with the image of the target version must build the image name in the action from the image of the running component (`driver/examples/infrahub/actions.py`).
- The status reporter, the flow callback and the context endpoint that the agent and the operator call accept requests without credentials ([issue #396](https://github.com/opsmill/styrmin/issues/396)).

## Direction

Styrmin removes Prefect from the agent in a single release and keeps workflow orchestration on the server ([constitution §III, version 1.5.0](../../dev/constitution.md)). The server records each piece of work it delegates to the agent as an **agent operation**. The agent authenticates with its own identity, pulls agent operations, holds a **lease** on each one while it runs it, and reports the outcome. The server never calls the agent. The agent keeps no durable local state.

Driver actions are treated as untrusted code. The agent runs each action as a plain Python function with restricted imports, bounded memory and bounded execution time. The action can act only through the primitives that the agent provides, and the agent binds those primitives to the action's own deployment. Command execution names a declared component and, during an upgrade, the `previous` or the `target` version of that component; Styrmin resolves the image, the overrides, the environment and the labels.

The trust boundary covers the primitives that actions call and the Kubernetes Jobs those primitives launch. Administrators still trust the Helm charts, values templates and deployment specifications they install.

Known limit: a Job that an action launches runs as one of the deployment's declared components. It gets the same network reach as that component. Styrmin's NetworkPolicies admit traffic from the namespaces of the same environment on each service's ports (`agent/service/kubernetes/resources/utilities/service_discovery.py`). Such a Job therefore cannot use Styrmin or the Kubernetes API to act on another deployment, but it can connect to the services that the other deployments of its environment expose.

## Responsibility boundary

| Owner | Responsibility in this feature |
| --- | --- |
| Server and server-side Prefect | Sequence workflows, authorize work, grant leases, enforce concurrency and decide recovery. Keep the existing server-side flows and callbacks. |
| Agent | Execute authorized agent operations, run driver actions, enforce the actions' capabilities and report outcomes. Keep no durable local state. |
| Operator | Reconcile the `StyrminDeployment` custom resource and the Kubernetes resources it declares. |
| Status reporter | Report observed cluster state through authenticated requests. |

Agent operations and leases are internal. Users follow work through tasks, and through the steps of a task, a backup or a restore. Styrmin shows no separate history of agent operations.

## User Scenarios & Testing *(mandatory)*

All four journeys are P1. Each one is verified on its own, and the upgrade, backup and restore journeys are also verified together in one sequence.

### User Story 1 - Upgrade a deployment with a migration against the right version (Priority: P1)

A user upgrades an Infrahub deployment from version A to a compatible version B. The driver's upgrade hook prepares the data with A, stops the components, moves the deployment to B, runs the migration with B and starts the components. The user follows each step in the task.

**Why this priority**: Upgrades are the main reason driver actions exist. The hook must keep working after Prefect is removed from the agent, and the driver author must be able to name the version a command runs against instead of building image names.

**Independent Test**: Deploy the `infrahub` driver at version A, upgrade to version B, and verify that a command selected with `previous` ran with A's image and context, that a command selected with `target` ran with B's image and context, and that the task shows one step per hook stage with its outcome.

**Acceptance Scenarios**:

1. **Given** an Infrahub deployment at version A and a compatible target version B, **When** the user upgrades to B, **Then** the upgrade hook runs a preparation command against the `previous` version, stops the components, moves the deployment to B, runs the migration against the `target` version and starts the components, and the task shows the outcome of each step.
2. **Given** an upgrade in progress whose live workload has already changed to B, **When** the hook selects the `previous` version again, **Then** Styrmin selects A's component definition, image, overrides, environment and labels, not B's.
3. **Given** a component that exists only in version B, **When** the hook runs a command against that component with `previous`, **Then** the hook step fails with an error that names the component and the version.
4. **Given** a Secret that the component references, **When** the Secret's value changes during the upgrade, **Then** a later command receives the new value.
5. **Given** a Secret that the component requires, **When** the Secret is missing at execution time, **Then** the hook step fails and Styrmin uses no earlier value.

---

### User Story 2 - Back up, upgrade and restore without affecting another deployment (Priority: P1)

A user backs up a deployment at version A with known data, upgrades it to B, and restores the backup. A second deployment in the same environment keeps running throughout.

**Why this priority**: Backup and restore move from agent-side Prefect flows to agent operations. A user who restores after a failed upgrade needs the data, the version and the active instance back exactly as they were.

**Independent Test**: Write known data to deployment 1 at version A, back it up, upgrade to B, restore the backup, and verify the data, the running version and the active instance. Compare deployment 2 before and after.

**Acceptance Scenarios**:

1. **Given** known data in deployment 1 at version A and a second deployment in the same environment, **When** the user backs up deployment 1, upgrades it to B and restores the backup, **Then** the data returns, deployment 1 runs version A, its version A instance is active, and deployment 2 is unchanged.
2. **Given** a backup or a restore in progress, **When** the user views it, **Then** its steps show progress and outcome as they do today.

---

### User Story 3 - A malicious driver action is contained (Priority: P1)

A driver author, or an attacker who controls a driver, writes an action that tries to read the agent's runtime, read Styrmin credentials, or act on a deployment other than its own. Styrmin denies each attempt and records a failed hook step. The other deployment is unchanged.

**Why this priority**: Without this guarantee, every driver an administrator loads has the agent's permissions on every deployment in the cluster.

**Independent Test**: Load a test driver whose hook attempts each prohibited access in turn, run the hook against deployment 1, and verify that each attempt fails the hook step and that deployment 2 is unchanged.

**Acceptance Scenarios**:

1. **Given** an action that reads files, environment variables, the network or processes of the agent, **When** the hook runs, **Then** the access is refused and the hook step fails.
2. **Given** an action that tries to obtain the agent's Styrmin credentials, the action token, or a driver repository credential, **When** the hook runs, **Then** no credential is available to it and the hook step fails or completes without the credential.
3. **Given** an action that passes another deployment's identifier or context to a primitive, **When** the hook runs, **Then** the primitive acts on the action's own deployment or refuses, and deployment 2 is unchanged.
4. **Given** an action that asks to run a command with an arbitrary image or an undeclared component, **When** the hook runs, **Then** the request is refused and the hook step fails.
5. **Given** an action that exceeds its memory or execution-time limit, **When** the hook runs, **Then** the action is terminated and the hook step fails.
6. **Given** an action that uses a Python feature or an import that the sandbox does not support, **When** the hook runs, **Then** the hook step fails with an error that names what is not supported.

---

### User Story 4 - Replace the agent while work is in progress (Priority: P1)

An administrator's agent is running work on several independent deployments when it stops. A fresh agent starts with no state transferred from the old one. Styrmin detects the loss, fails interrupted hooks for manual recovery, and resumes backup and restore work whose state is unambiguous, without repeating completed steps.

**Why this priority**: An administrator must be able to replace the agent like any stateless pod. Today a lost worker leaves flow runs that an Automation must clean up (#312).

**Independent Test**: Start an upgrade with a long migration on deployment 1, a backup on deployment 2 and a restore on deployment 3, delete the agent pod at each significant stage, start a fresh agent, and verify each outcome against the recovery table below.

**Acceptance Scenarios**:

1. **Given** an agent that stops during a hook, **When** the lease expires, **Then** Styrmin fails the agent operation and its open steps within 60 seconds, keeps completed steps, diagnostics and running Jobs, and does not run the hook again.
2. **Given** an agent that stops while a Velero Backup is running, **When** a fresh agent starts, **Then** it resumes monitoring the same Velero Backup and the backup completes once.
3. **Given** an agent that stops while a Velero Restore is running or after it completes, **When** a fresh agent starts, **Then** it resumes monitoring the same restore or continues finalization, and for an in-place restore the correct instance is active at the end.
4. **Given** an agent that stops after it deleted the namespace and before it created the Velero Restore, **When** a fresh agent starts, **Then** Styrmin continues the restore only when the state is unambiguous and does not delete the namespace again.
5. **Given** a state that Styrmin cannot establish, **When** recovery runs, **Then** the operation fails with an error that says manual recovery is required.
6. **Given** an agent whose lease has expired, **When** it sends a request under that lease, including a request for credentials, **Then** Styrmin rejects the request.

---

### Interruption and recovery

| Interruption | Required response |
| --- | --- |
| Hook interrupted | Fail the operation and its open steps. Preserve completed steps, diagnostics and running Jobs. Require manual recovery. |
| Velero Backup running | Resume monitoring the same backup. |
| Namespace deleted before the Velero Restore was created | Continue the previously authorized restore only when the state is unambiguous. Never repeat the namespace deletion blindly. |
| Velero Restore running | Resume monitoring the same restore. |
| Velero Restore complete | Continue finalization and make the correct instance active for an in-place restore. |
| Ambiguous state | Fail explicitly and require manual recovery. |
| Lease expired | Reject requests under the expired lease, including access to credentials. |
| Action exceeds a resource limit | Terminate the action and fail its hook step. |

### Edge Cases

- Two upgrades and a restore are requested on the same deployment at the same moment. One starts; the others are rejected with a typed error that names the operation that blocks them, and they change nothing.
- Every execution slot of the agent holds an upgrade hook waiting for a child operation (for example stopping a component). The child operations still run and the upgrades complete.
- A read-only request (status, logs, listing) arrives while a state-changing operation runs on the same deployment. It is answered.
- A migration Job outlives the agent that started it. The Job is left running and is visible as a diagnostic; the hook is not replayed.
- The agent sends a request with no credentials, with revoked credentials, or with credentials that are not the agent identity. The request is rejected, including discovery and status-reporting requests.
- A driver written in the current action format (with Prefect imports or decorators) is loaded. Styrmin rejects it explicitly.
- A driver loaded from Git runs an action. The agent has no repository access and needs none.
- A credential appears in an action's printed output or in an error. It does not appear in steps, logs, diagnostics or agent operation records.

## Requirements *(mandatory)*

Every requirement is mandatory for the first release. Each line ends with how the requirement is verified, taken from the brief.

### Functional Requirements

#### Execution and authorization

- **FR-001**: The agent MUST run without a Prefect worker, Prefect credentials or connectivity to Prefect. *Verified by blocking the agent's access to Prefect and running every supported operation.*
- **FR-002**: Styrmin MUST move all work the agent runs today to agent operations: instance creation, instance updates, upgrades, driver actions, Jobs, backups, restores and backup storage location changes. *Verified by exercising each of these.*
- **FR-003**: Styrmin MUST restrict driver actions to the capabilities authorized for their own deployment, including the Jobs they launch. *Verified by exercising permitted and prohibited actions, including Jobs.*
- **FR-004**: Styrmin MUST keep server-side Prefect orchestration: the existing server-side flows, callbacks and state updates. *Verified by running the existing server workflow tests.*
- **FR-005**: Styrmin MUST authenticate and authorize every request from the agent, the operator and the status reporter, including discovery and status reporting. *Verified by sending anonymous requests and confirming each is rejected.*
- **FR-006**: The agent MUST use a dedicated identity with the least privilege it needs. *Verified by confirming the allowed operations succeed and administrative access is denied.*
- **FR-007**: Styrmin credentials MUST NOT be accessible to driver actions. *Verified by inspecting the action's inputs and the runtime state the action can reach.*
- **FR-008**: Styrmin MUST enforce an action's deployment scope independently of the arguments the action passes. *Verified by rejecting attempts to target another deployment.*

#### Component execution and credentials

- **FR-009**: Command execution from an action MUST be restricted to components the driver declares. *Verified by rejecting arbitrary images and unknown components.*
- **FR-010**: During an upgrade, an action MUST be able to select explicitly the `previous` or the `target` version of a component. *Verified by running commands against both versions.*
- **FR-011**: Styrmin MUST resolve component images and overrides; the action does not build image names. *Verified with tagged, digest-pinned and overridden images.*
- **FR-012**: Selecting a version MUST select the complete instance context: component definition, image, overrides, environment and labels. *Verified by comparing these for version A and version B.*
- **FR-013**: Styrmin MUST keep both the `previous` and the `target` context unchanged for the whole upgrade. *Verified by repeating the selection before and after the live workload changes.*
- **FR-014**: Selecting a component that is absent from the selected version MUST fail explicitly. *Verified by selecting a component that exists only in the other instance.*
- **FR-015**: Styrmin MUST keep Secret references fixed in the selected context and resolve their values at execution time. *Verified by rotating a referenced Secret during an upgrade.*
- **FR-016**: Execution MUST fail when a required Secret is missing. Styrmin keeps no historical Secret values for this feature. *Verified by removing a required Secret and confirming failure without a fallback value.*
- **FR-017**: Agent operation records MUST NOT contain credentials. *Verified by inspecting persisted arguments, results and errors.*
- **FR-018**: Styrmin MUST authorize each credential retrieval for a specific agent operation and its active lease. *Verified by rejecting unrelated, expired and completed requests.*
- **FR-019**: Credentials MUST be excluded from step history, logs and diagnostics. *Verified by inspecting success and failure output produced with test credentials.*
- **FR-020**: Driver repository credentials MUST remain exclusively on the server. *Verified by executing an action of a Git-loaded driver with no agent access to the repository.*

#### Concurrency and recovery

- **FR-021**: Styrmin MUST allow work on independent deployments to run concurrently. *Verified by starting simultaneous operations on separate deployments.*
- **FR-022**: Styrmin MUST permit only one top-level state-changing operation per deployment at a time. *Verified by racing an upgrade and a restore on one deployment.*
- **FR-023**: Styrmin MUST guarantee that authorized child operations make progress, including when every execution slot holds a parent that waits on a child. *Verified by filling execution capacity with upgrades waiting on children.*
- **FR-024**: A request rejected because of FR-022 MUST return a typed error that identifies the blocking operation and MUST cause no changes. *Verified by inspecting the rejected request and the deployment's state.*
- **FR-025**: Styrmin MUST fail interrupted hooks and MUST NOT replay them automatically. *Verified by terminating the agent during a migration.*
- **FR-026**: Styrmin MUST resume recoverable backups and restores automatically, as listed in the interruption table. *Verified by interrupting each significant stage in that table.*
- **FR-027**: Recovery MUST NOT execute an operation twice or repeat destructive work. *Verified by checking resource identities and cluster state after recovery.*
- **FR-028**: The agent MUST NOT require persistent state. *Verified by replacing the agent with a fresh pod.*

#### Driver actions

These requirements make explicit what the brief states in "Driver actions" and "Delivery and governance".

- **FR-029**: Styrmin MUST store each action's source with its driver version, so the agent needs neither a Git checkout nor the original driver directory to run it.
- **FR-030**: Actions MUST run as plain Python functions with restricted imports, bounded memory and bounded execution time, and MUST fail explicitly when they use unsupported code.
- **FR-031**: Styrmin MUST reject a driver whose action code is incompatible with the new format, with an error that names the action. Styrmin does not run or convert actions written in the earlier format.
- **FR-032**: All five bundled drivers that define actions (`infrahub`, `infrahub-enterprise`, `semaphore`, `simple-app` and `slurpit` under `driver/examples/`) MUST be migrated to the new format.

### Key Entities

- **Agent operation**: A durable record of work that the server delegates to an agent. It holds the operation kind, its arguments, its execution state and its outcome. It may belong to a task, a backup or a restore. Defined in [`CONTEXT.md`](../../CONTEXT.md). It holds no credentials (FR-017).
- **Lease**: A time-limited grant of exclusive ownership of one agent operation to one authenticated agent. An expired lease no longer authorizes any request (FR-018). Defined in [`CONTEXT.md`](../../CONTEXT.md).
- **Agent identity**: The dedicated, least-privilege identity that the agent, the operator and the status reporter use to authenticate to Styrmin (FR-005, FR-006).
- **Stored action source**: The source of a driver version's actions, stored with the driver version (FR-029).
- **Upgrade context selection**: The pair of instance contexts, `previous` and `target`, fixed for the duration of an upgrade. Each holds component definitions, images, overrides, environment, labels and Secret references (FR-010 to FR-015).
- **Task, step, backup, restore**: Existing records. They remain the only progress records that users see.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Every supported operation works with the agent's access to Prefect blocked.
- **SC-002**: Replacing the agent requires zero manual state transfer.
- **SC-003**: All five bundled drivers with actions complete their supported lifecycle operations.
- **SC-004**: Every prohibited action-access scenario in the security test suite is denied.
- **SC-005**: Every unauthenticated request to an agent-facing API is rejected.
- **SC-006**: Zero credentials appear in agent operation records or execution logs.
- **SC-007**: The server reflects an agent interruption in the agent operation's status within **60 seconds**.
- **SC-008**: Every unambiguous backup and restore interruption scenario resumes without duplicate execution.
- **SC-009**: Concurrent upgrades make progress when all available execution slots are occupied.

Agent memory use, installation complexity and operation start latency are measured before and after the change. No improvement threshold gates this release.

## Delivery constraints

- **One release cutover.** Development can proceed incrementally. Every agent released after the cutover operates without Prefect. The driver format change is intentionally breaking.
- **Order of work** from the brief:
  1. Authenticated agent communication and exclusive execution ownership.
  2. Agent operations, concurrency controls and server-directed recovery.
  3. Migration of Jobs, backups, restores and backup storage location operations.
  4. Sandboxed actions and component-based command execution.
  5. Migration of instance operations and of all five bundled drivers, with explicit rejection of incompatible driver code.
  6. Removal of agent-side Prefect dependencies, action registrations and obsolete execution paths.
  7. Verification of isolation, recovery, lifecycle behaviour and baseline measurements.
- **Governance gates**:
  - Constitution §III (version 1.5.0) assigns orchestration and recovery to the server. Declarative reconciliation, driver-based deployment, service boundaries and typed errors still apply.
  - Database changes ship with Alembic revisions. GraphQL changes ship with the exported schema, regenerated clients and propagation tests.
  - Authentication, authorization and any new sandbox dependency are reviewed. The agent-related work of [issue #396](https://github.com/opsmill/styrmin/issues/396) is included. CI/CD changes are reviewed if packaging or platform support requires them.
  - Unit, integration and real-cluster E2E tests run, with local passing evidence for new or changed E2E coverage.
  - ADRs, architecture pages, installation instructions, driver authoring guides, operational guidance and the changelog are updated with the implementation.

## Assumptions

- Styrmin remains single-cluster.
- Server-side Prefect remains available.
- Existing drivers and installations have no backward compatibility guarantee. The only drivers known to the project are the bundled drivers in `driver/examples/` and the test fixture drivers. Driver authors outside the project are not known.
- Monty is a candidate to run actions. Whether it supports all bundled actions, context types, resource limits and agent image architectures is not known; the plan resolves it. A trial on 2026-12-20 ran one upgrade action with a dictionary context and stubbed primitives ([`design.md`](design.md), "Result of a trial with Monty").
- How Styrmin provisions, rotates and revokes the agent identity while keeping installation simple is not decided; the plan resolves it.
- How installations drain active agent-side flow runs at the cutover, and how Styrmin prevents incompatible server and agent versions from operating together, is not decided; the plan resolves it.
- The exact signatures of the action primitives are a planning decision. The brief's example uses `execute_commands(component=..., version="previous" | "target", commands=[...])`, `stop_components`, `upgrade_deployment_version` and `start_components`.

## Out of Scope

- A Rust rewrite of the agent.
- A second workflow engine.
- Running actions written in the earlier driver format, and automatic conversion of Python actions.
- Saved Monty sessions and replay of hooks after an interruption.
- Commands with arbitrary images.
- Historical Secret snapshots.
- Atomic reservations across deployments, and changes to environment-wide or cluster-wide concurrency. Per-deployment safeguards still apply.
- Complete isolation of untrusted Helm charts and deployment specifications, which is a separate security initiative.
