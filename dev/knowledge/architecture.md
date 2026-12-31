# Styrmin Architecture

A high-level, descriptive view of how the Styrmin system is built today: the
relationship between the server and the agent, what the agent does, how
desired and current state are modelled, and how context binds them together.

This document is the **technical companion to the [constitution](../constitution.md)**.
The constitution is *prescriptive* — it defines the principles we commit to
("MUST", "SHOULD"). This document is *descriptive* — it explains how those
principles are realised in code today. When the two diverge, the constitution
wins and this document is what gets corrected.

**Audience.** Contributors and agents who want a single place to understand
how the pieces fit together before reading the per-component knowledge docs in
[`agent/`](agent/), [`backend/`](backend/), and [`frontend/`](frontend/).

---

## 1. The server and the agent

Styrmin runs as **two cooperating processes**, each with a clearly bounded
job. The server holds the database and exposes the public API; the agent
turns recorded intent into running Kubernetes resources.

### 1.1 Topology

| Process | What it is | What it owns |
|---------|------------|--------------|
| **Server** | FastAPI + GraphQL backend, with a Stafett worker in the same process that runs the workflows | The database, all GraphQL operations, task records, agent operations and deployment reservations, the SDK contract |
| **Agent** | One container running a kopf operator, a status reporter **and** an operation loop in a single async event loop | Everything inside the target Kubernetes cluster: CRDs, HelmReleases, NetworkPolicies, Secrets, Services, Middlewares, and the Ingresses of external services; plus reporting observed cluster state back to the server |

The three parts of the agent share one event loop via `asyncio.gather()`
(`entrypoint/combined.py`). kopf owns signal handling; its cleanup handler
sets a shared `asyncio.Event` so the status reporter and the operation loop
stop with it. Styrmin uses no Prefect: [Stafett](../../vendor/stafett/README.md),
a library inside the server and the agent, stores and runs the workflows. See
[ADR-097](../adr/0097-stafett-replaces-prefect.md).

### 1.2 How the server directs the agent

The server never calls the agent directly. Direction flows through
**recorded intent** at four layers:

1. **GraphQL → service → Task → run.** A mutation reaches the service layer,
   which writes a `Task` record, reserves the deployment when the request
   changes it (see §1.4), and starts the run of a **workflow**, such as
   `apply_state`, in the same database transaction. The Stafett worker of an
   API server process executes the workflow.
2. **Workflow → agent operation.** For work in the cluster, the workflow
   calls `run_agent_operation` (`orchestration/dispatch.py`), which starts a
   child run on the agent's queue and waits for its result. The run holds ids
   and non-sensitive values only.
3. **Agent operation → CRD.** The agent is a remote Stafett worker. It claims
   the run from the worker API at `/stafett/worker/v1` under a lease, runs the
   handler for its kind, and reports the result. The handlers of
   `create_instance`, `update_instance` and `upgrade_instance` resolve the
   instance's `GlobalContext` (fetched with `agentOperationInput`) into a
   `StyrminDeployment` CRD and run the driver hooks.
4. **CRD → operator → Kubernetes.** The kopf operator watches
   `StyrminDeployment` CRDs and reconciles the cluster on its own — no
   back-channel calls to the server are required.

Status flows back the other way: the workflows write the status of their task,
backup or restore to the database; the agent completes each operation with a result or an error code; the agent's status reporter
periodically writes pod and CRD snapshots to the database. The agent records
the steps of an operation's task, backup or restore through
`recordAgentOperationStep` under the operation's lease, and the server takes
the step's parent from the operation, never from the agent. Server code and
workflows call the step recorder directly. The server turns each CRD
snapshot of a rollout into the operator-phase steps of the newest task that
rolled out the reported instance (the CR's `status.instanceId`), and each
snapshot in the `Deleting` or `Deleted` phase into the steps of the
deployment's newest `delete_deployment` task — see
[ADR-060](../adr/0060-steps-and-derived-task-result.md).

Every agent request authenticates as the built-in user `styrmin-agent` with a
bearer token. The token is a `Session` row of `styrmin-agent`; the server makes
the value of `STYRMIN_AGENT_TOKEN` that user's only session at startup. The
name of the agent's queue contains the agent protocol version (`agent-v2`), so
an agent of another protocol version receives no work, and its operations fail
with `AGENT_UNAVAILABLE`. See
[ADR-092](../adr/0092-agent-identity-styrmin-agent-token.md).

Periodic work runs from schedules that the server declares at start
(`orchestration/server.py`): the deletion of expired sessions, the renewal of
the agent's session, the repair of orphaned work, and the daily
`send_telemetry_report`, which posts one anonymous report about the install to
the telemetry endpoint unless telemetry is turned off. See
[ADR-061](../adr/0061-server-anonymous-daily-telemetry.md).

### 1.4 Leases, recovery and deployment reservations

- **Lease.** A claim gives the run to one worker for 45 s. The agent reports
  every 5 s, which renews the lease. Every GraphQL request made under an
  operation names the operation and its attempt, and the server refuses it with
  `AGENT_LEASE_INVALID` unless that attempt still holds a valid lease
  (`services/agent_operations/leases.py`).
- **Lost agent.** When the lease expires, a `velero_backup` or
  `velero_restore` operation is given to the next agent that asks, up to 5
  times; the workflow then sees `AGENT_LOST`. Every other kind fails with
  `AGENT_LOST` at once. An operation that no agent starts within 10 minutes
  fails with `AGENT_UNAVAILABLE`. A resumed backup or restore asks the server
  how to continue (`observeAgentOperation`); see
  [ADR-096](../adr/0096-server-decided-recovery-with-checkpoints-ahead-of-work.md).
- **Lost server.** A workflow whose server process stopped is executed again
  from its start by another process, up to 5 times. It finds the agent
  operations that it already started, because each has a constant key.
- **Settle and repair.** When a workflow is cancelled or fails without
  settling its record, a trigger starts `settle_run`, which fails the task,
  backup or restore, cancels the unfinished child runs, and releases the
  deployment. Every 5 minutes `repair_orphans` does the same for a record
  that no run executes (`orchestration/settle.py`).
- **Deployment reservation.** A request that changes a deployment inserts a
  `deploymentreservation` row, keyed by the deployment id, in the
  transaction that creates its task, backup or restore. A second request
  fails with `DEPLOYMENT_BUSY`, whose message names the blocking holder and
  its type of work, and changes nothing. A child task started by a hook step
  runs under its parent's reservation. The reservation is released when the
  holder has ended and none of its agent operations still runs. See
  [ADR-095](../adr/0095-one-top-level-operation-per-deployment-reservation.md).

### 1.3 What the agent does

The agent is a single process but fulfils several distinct functions:

- **Running agent operations.** The Stafett worker of the agent claims agent
  operations and runs each one as an asyncio task. `agent.maxConcurrentOperations`
  (default 8) limits how many run at once; an operation that waits for a child
  run does not count. At most 8 creations and 8 upgrades are unfinished at once.
  → details: [`agent/overview.md`](agent/overview.md)
- **CRD authorship.** The instance handlers write the `StyrminDeployment`
  CRD from the instance's `GlobalContext`, which the server resolved and
  stored on the instance.
  → details: [`backend/orchestration-flows.md`](backend/orchestration-flows.md)
- **Helm rendering.** Tasks render `HelmRelease` specs from driver-supplied
  templates against the resolved context.
  → details: [`agent/overview.md`](agent/overview.md)
- **Kubernetes resource reconciliation.** The kopf operator drives
  `StyrminDeployment` resources through ordered phases (prerequisites →
  HelmRelease → services), guaranteeing that dependencies exist before
  dependents — see [ADR-005](../adr/0005-ordered-phase-deployment-sub-handlers.md).
  → details: [`agent/operator.md`](agent/operator.md)
- **Drift detection and correction.** A timer handler re-checks managed
  resources on a fixed cadence and corrects anything that has drifted from
  the CRD spec.
  → details: [`agent/operator.md`](agent/operator.md)
- **Driver hook execution.** Pre / core / post hooks defined by an
  application driver run in the Monty interpreter, in a worker process of the
  agent, as part of the `create_instance` and `upgrade_instance` operations.
  A hook's primitives act only on the operation's deployment, and run
  commands from the **component profile** of the `previous` or `target`
  instance. See [ADR-093](../adr/0093-driver-actions-run-in-monty-in-the-agent.md) and
  [ADR-094](../adr/0094-component-profiles-for-previous-and-target.md).
  → details: [`backend/hooks-and-actions.md`](backend/hooks-and-actions.md)
- **Utility resource management.** Cluster-level utilities (ingress,
  service discovery) are managed by the same builders that produce
  application resources.
  → details: [`agent/overview.md`](agent/overview.md)
- **Ingress of an external service.** For each service that its driver
  declares `scope: external`, Styrmin builds the Ingress itself in the
  `ingress` utility, from the resolved context, and the driver's chart
  renders none for it. A deployment can override the ingress class and the
  FQDN suffix of one such service in `DeploymentConfig.services`, which has
  no database column. The Ingress of a service that is `internal`, and the
  Infrahub server Ingress, stay in the chart and receive their class from
  the post-render patch. The operator reconciles the built Ingress like the
  other utility resources and never touches a chart Ingress. A service
  ingress override that Styrmin cannot build, or a driver version change
  that would drop one, is refused with an error that names the service
  ([ADR-090](../adr/0090-styrmin-builds-the-ingress-of-an-external-service.md)).
  → details: [`backend/services.md`](backend/services.md#service-ingress-overrides-servicesservice_ingress),
  [`agent/operator.md`](agent/operator.md#ingresses-that-styrmin-builds)
- **Status reporting.** A third coroutine in the shared event loop polls
  Kubernetes every ~5 s (configurable via
  `STYRMIN_AGENT_STATUS_POLL_INTERVAL`) for pod state and
  `StyrminDeployment` CRD status, then posts the snapshots back via
  `reportPodStatuses` and `reportDeploymentStatuses` GraphQL mutations.
  This is distinct from the completion of agent operations: the reporter
  describes *what is running in the cluster*, not *what workflows are
  doing*. The CRD snapshot carries `status.instanceId`, the instance the
  operator acted on, which links it to the task whose operator-phase steps
  it moves.
  → details: [`agent/overview.md`](agent/overview.md) (Status Reporter section)

---

## 2. State and the declarative model

Styrmin is a declarative system: every change is expressed as "this is what
the world should look like", and the system is responsible for making the
world match. This is Constitution Principle I in code form.

### 2.1 Desired vs current

Two persistent records carry the state of any given application:

- **`Deployment`** — the *desired* state. A long-lived record holding the
  application version, configuration, environment reference, and driver
  version. Editing a Deployment expresses a new intent.
- **`Instance`** (`ApplicationInstance` in the database) — the *current*
  realised state. A frozen snapshot of what was actually deployed at a
  point in time, including the resolved context.

A Deployment owns at most one *active* Instance at a time. Reconciliation
generates a fresh Instance from the Deployment and asks: does the active
Instance already match? If yes, nothing happens. If no, the system plans
the work needed to converge.

### 2.2 The reconciliation loop

The loop has three steps and lives in
[`services/reconciliation/`](../../backend/styrmin_backend/services/reconciliation/):

1. **Generate** — `apply_state()` calls `generate_instance_from_deployment()`,
   which assembles a new `Instance` from the Deployment's current
   configuration.
2. **Compare** — a `Comparator` diffs the new Instance against the active
   Instance using DeepDiff, producing a typed `DiffReport`. Identity
   fields (`id`, `name`, `status`) are excluded; all context changes
   collapse into a single `ContextChange` entry.
3. **Remediate** — a `Remediator` maps the `DiffReport` to a `Remediation`
   that names the agent operation to run (`create_instance`,
   `update_instance` or `upgrade_instance`) and its arguments.
   `Remediation.apply` queues the operation and waits for it.

Possible diff outcomes:

| Current | New | Diff type | Typical remediation |
|---------|-----|-----------|---------------------|
| absent | present | `InstanceCreation` | `CREATE_INSTANCE` |
| present | present (different) | `InstanceUpdate` | `UPDATE_INSTANCE` or `UPGRADE_INSTANCE` |
| present | absent | `InstanceDeletion` | not yet implemented |
| equal | equal | no diff | no remediation |

### 2.3 Idempotence by structure

A converged system produces no diff, which means no remediation, which
means no agent operation. Re-running reconciliation on a system that is
already in the desired state is a no-op by construction — not by careful
guarding inside the flows. This is what Principle I means by "idempotent".

### 2.4 The same pattern, twice

The declarative model repeats at the Kubernetes layer. The agent declares
its desired Kubernetes state in a `StyrminDeployment` CRD, and kopf
reconciles the cluster to match. From there, FluxCD reconciles
`HelmRelease` resources into actual workloads. Three nested loops, each
running on its own cadence, each comparing desired against current.

For the full mechanism see [`backend/reconciliation.md`](backend/reconciliation.md);
for the data model see [`backend/data-models.md`](backend/data-models.md).

---

## 3. Context: the bridge between deployment and instance

The hardest part of a deployment platform is *which configuration applies
where*. Styrmin solves this with a single, hierarchical model called
`GlobalContext`. Context is what makes the agent autonomous and what makes
the declarative loop closable.

### 3.1 What context is

`GlobalContext` is a Pydantic model — not a separate database table, not a
separate CRD. It is the **resolved configuration snapshot** that both the
server (for bookkeeping) and the agent (for rendering and reconciliation)
need in order to act.

It is produced by `generate_context_from_deployment()`, which walks the
database and merges configuration from every relevant source: the cluster,
the environment, the deployment itself, the application driver, and the
Helm chart.

The model, its resolver and the code that renders a driver's values template
with it live in the SDK package `styrmin_sdk.driver_format`, with the code that
reads and checks a driver directory. The backend imports them, at their old
backend paths, so the server's load, the agent's render and the offline command
`styrmin-driver` apply one set of rules
([ADR-089](../adr/0089-driver-format-code-in-the-sdk.md)).

### 3.2 Composition

```text
GlobalContext
├── ClusterContext       (cluster config + capabilities)
├── EnvironmentContext   (environment config + capabilities; can override cluster)
├── DeploymentContext    (deployment config; can override environment)
├── InstanceContext      (the merged ResolvedConfig + namespace + release_reference)
├── ApplicationContext   (name, version, helm chart info)
├── ComponentsContext    (per-component config, optional)
└── utilities            (list of UtilityContext)
```

Each level can override the level above it. `InstanceContext.config` is
the final merged view that drivers and templates actually see.

### 3.3 How context relates Deployment and Instance

- The **Deployment** owns the *inputs* — its own config dict, its
  environment reference, its driver version. The Deployment's inputs may
  change over time as users edit it.
- At reconciliation time, those inputs are *resolved* into a
  `GlobalContext`.
- That `GlobalContext` is **embedded** in the new `Instance`'s `context`
  field **and** copied into the `StyrminDeployment` CRD spec.
- Once embedded, the context is **frozen** for the lifetime of that
  Instance. A new Instance means a new resolution and a new context.

In short: a Deployment's config is the *recipe*; an Instance's context is
the *meal* — what was actually plated, with every substitution and
override already applied.

### 3.4 Why context lives on the Instance, not on the Deployment

Because the agent must be able to render, reconcile, and recover *without
calling back to the server*. If the resolved context lived on the
Deployment, the agent would need to query the server every time it
reconciled — and would have to deal with the Deployment changing
mid-reconciliation. By snapshotting the context onto the Instance and the
CRD at submission time, the agent gets a stable, complete specification it
can act on autonomously. This is the core motivation in
[ADR-004](../adr/0004-embed-context-in-deployment-crd.md).

### 3.5 Why context is the unit of state

Any change to cluster, environment, deployment, or driver configuration
that affects rendering surfaces as a `ContextChange` diff entry, which
triggers an `UPDATE_INSTANCE` (or `UPGRADE_INSTANCE`) remediation. Context
is therefore the single thing that ties the entire declarative loop
together: edit a config field anywhere in the hierarchy, and reconciliation
will notice, plan a remediation, and converge.

Reconciliation runs per deployment, so a change above the deployment
reaches it only when something starts a reconciliation of that deployment.
An edit of a deployment reconciles that deployment. An edit of an
environment or a cluster config reaches the deployments through a **config
fan-out**, which redeploys each affected deployment at its current
application version and driver version:

- **Environment config fan-out** (`services/environments.py`,
  [ADR-012](../adr/0012-environment-config-fanout.md)). `update_environment`
  commits the environment row, then redeploys each live, non-internal
  deployment of the environment whose active instance stores a different
  environment config (`context.environment.config`). It runs the
  per-environment steps of the cluster config fan-out below
  (`fan_out_environment_config`) with this comparison, so it also creates,
  redeploys and removes the environment's dedicated ingress controller in
  the same order (#424). Each redeploy runs in a savepoint, so a failure
  rolls back only that deployment's writes.
- **Cluster config fan-out** (`services/cluster_config_fanout.py`,
  [ADR-066](../adr/0066-cluster-config-fanout.md)). `update_cluster` commits
  the cluster config and its recomputed capabilities, then
  `fan_out_cluster_config` evaluates every live, non-internal deployment of
  every environment of the cluster. It compares the resolved config computed
  now (`resolve_instance_config`: cluster, then environment, then deployment)
  with `context.instance.config` of the active instance, so a deployment in an
  environment that overrides the changed value is not redeployed. When an
  environment's effective `dedicated_ingress` changes, the fan-out creates or
  redeploys the environment's dedicated ingress controller and holds back the
  applications that would move onto it until the controller is `RUNNING` with
  the new values. It skips `DELETING` deployments. Each environment runs in
  its own transaction and is committed before the next one, and each
  redeploy, controller action and removal check within it runs in a
  savepoint, so a failure rolls back only that unit. A failing environment is
  logged as `cluster_config_fanout_environment_error` and counted in
  `environments_failed`, and `update_cluster` still succeeds. The mutation
  returns the deployments redeployed, waiting, skipped and failed to start;
  with `dryRun` it returns the plan and writes nothing.

The cluster config fan-out continues in the status reporter
(`report_deployment_statuses` in `services/deployment_status.py`), on a state
change only and inside a savepoint. An internal deployment that reaches
`RUNNING` runs `continue_environment_fan_out` for its environment, which
redeploys the applications that waited. An internal deployment that reaches
`FAILED`, and an application that reaches `RUNNING`, `FAILED` or `DELETED`,
run `tear_down_unused_ingress_controller`, which removes the controller once
no application is left in the environment, or once the environment's
effective `dedicated_ingress` is off, every application has been redeployed
without it and no application is rolling out, `FAILED` or `RESTORING`. A failure in the savepoint is logged as
`cluster_config_fanout_hook_error`, and the status report still commits.

These savepoints isolate a failure because `SqlModelUnitOfWork.__aexit__`
rolls back only the savepoint that was open when a nested `async with uow`
block was entered, however many such blocks fail inside it, and
`SqlModelUnitOfWork.commit()` raises inside a savepoint (see [`backend/services.md`](backend/services.md#unit-of-work-pattern)).

Both fan-outs compare per deployment, so a resubmission of the same config
redeploys only the deployments that are not at the config the fan-out
compares, whatever the cause, such as a redeploy that an earlier fan-out
could not start. Both fan-outs also redeploy a dedicated ingress controller
whose `dedicated_ingress` values differ from its environment's, for example
after an environment update made before #424 changed only the applications;
they leave a `RUNNING` controller whose values match as it is.

A resubmission does not retry a redeploy whose rollout started and then
failed. `redeploy_for_environment_update` makes the new instance active
before `apply_state` runs, so the failed deployment then compares as being at
its config, and neither fan-out looks at the `FAILED` state. A storage class
change is the known case: Kubernetes refuses any change to the
`volumeClaimTemplates` of an existing StatefulSet, and a driver whose chart
puts the storage class there (the Infrahub example driver passes
`instance.config.standard_storage.storage_class` and
`instance.config.fast_storage.storage_class` to its chart) fails to redeploy.
To recover, the administrator sets the previous storage class again or
recreates the deployment. Styrmin has no workaround and does not move
volumes.

<!-- Extracted from specs/021-cluster-config-update on 2026-10-13 -->

For the full field list see [`backend/data-models.md`](backend/data-models.md).

---

## 4. Relationship to the constitution

This document describes the implementation of several constitutional
principles. The mapping:

| Section | Constitution principle |
|---------|------------------------|
| §1 The server and the agent | III. Layered Architecture |
| §2 State and the declarative model | I. Declarative State Reconciliation |
| §3 Context | I. Declarative State Reconciliation (its enabling mechanism) |
| (driver model, referenced throughout) | II. Driver-Based Deployment |

The constitution is the source of truth for what we commit to. This
document is the source of truth for what currently exists. If reality
drifts from the constitution, the fix is to either change the code or
amend the constitution — and update this document accordingly.

---

## 5. Glossary

- **Agent** — single container running the kopf operator, the status
  reporter and the operation loop. Runs agent operations and reconciles
  intent into Kubernetes resources. See
  [`agent/overview.md`](agent/overview.md).
- **ApplicationDriver** — versioned spec defining how an application is
  deployed (helm chart, components, hooks). See the `driver/` directory.
- **Comparator** — service that diffs two Instances and produces a
  `DiffReport`. See [`backend/reconciliation.md`](backend/reconciliation.md).
- **Context / GlobalContext** — hierarchical Pydantic model holding the
  resolved configuration for an Instance. Embedded in both the database
  Instance row and the `StyrminDeployment` CRD spec.
- **CRD** — Kubernetes Custom Resource Definition. Styrmin's primary CRD
  is `StyrminDeployment`.
- **Deployment** — desired-state record: which application version with
  which configuration in which environment.
- **DiffReport** — typed result of comparing two Instances:
  `InstanceCreation`, `InstanceUpdate`, or `InstanceDeletion`.
- **HelmRelease** — FluxCD v2 CRD declaring desired Helm chart state.
  Created and updated by the operator.
- **Instance** (`ApplicationInstance`) — current-state snapshot generated
  from a Deployment, carrying a frozen `GlobalContext`.
- **Operator** — the kopf-based controller running inside the agent that
  watches `StyrminDeployment` CRDs. See [`agent/operator.md`](agent/operator.md).
- **Phase-based deployment** — kopf sub-handler ordering that guarantees
  prerequisites land before HelmReleases and services. See
  [ADR-005](../adr/0005-ordered-phase-deployment-sub-handlers.md).
- **Agent operation** — a run on the agent's queue: one piece of work the
  server asks the agent to do, with its kind, arguments, state, attempt and
  checkpoint.
- **Run** — one execution of a workflow or an agent operation: a row of
  `stafett_runs`.
- **Workflow** — a Stafett task on the `server` queue, such as `apply_state`.
- **Reconciliation** — the act of comparing desired (new Instance) against
  current (active Instance) and planning convergence work.
- **Remediation** — plan object identifying which agent operation to run
  and with which arguments to apply a diff.
- **Remediator** — service that maps a `DiffReport` to a `Remediation`.
- **Server** — the FastAPI + GraphQL backend. Owns the database and the
  public API.
- **Step** — one unit of work inside a task, a backup or a restore (a hook
  mode, the CRD write, an operator phase, a restore stage, one component of
  a backup), with its status, times, attempts and errors. Written only
  through the step recorder.
- **StyrminDeployment** — the operator's CRD. Carries the embedded
  `GlobalContext` and is the agent's single source of truth about what
  should be running.
- **Task** — database record tracking an asynchronous operation
  (`CREATE_INSTANCE`, `UPDATE_INSTANCE`, `UPGRADE_INSTANCE`, …) and the
  run of its workflow. `Task.status` follows only the workflow.
- **Task result** — the result users view for a task (`RUNNING`, `FAILED`,
  `SUCCEEDED`, `SUPERSEDED`). Calculated on every read from the steps and
  `Task.status` of the task and of the tasks its hook steps started, and
  never stored.
