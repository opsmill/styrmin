# Styrmin Agent

The agent is the in-cluster process responsible for everything that happens inside the target Kubernetes cluster. A single container runs three coroutines on a shared async event loop:

- **Kopf operator** — watches `StyrminDeployment` CRDs and drives Kubernetes resources to match. See [operator.md](operator.md).
- **Operation loop** — a remote [Stafett](../../../vendor/stafett/README.md) worker: claims agent operations from the server, runs each under a lease, and completes it. See [Agent operations](#agent-operations).
- **Status reporter** — periodically observes pod and CRD state and reports it back to the server. See [Status Reporter](#status-reporter).

The server's workflows (`apply_state`, `run_job`, `execute_backup`, `execute_restore`, …) start agent operations for the work in the cluster. See [`../backend/orchestration-flows.md`](../backend/orchestration-flows.md).

[ADR-097](../../adr/0097-stafett-replaces-prefect.md) covers Stafett, and [ADR-091](../../adr/0091-agent-work-as-agent-operations-under-a-lease.md) the concept of agent operations. ADR-004 and ADR-005 cover the operator's responsibility split.

## Agent operations

<!-- Extracted from specs/agent-without-prefect on 2026-12-21 -->

An agent operation is a Stafett run on the queue `agent-v2`: one piece of work that the server asks the agent to do. The run's task is the kind, and its inputs are the arguments and `parent`, the task, backup or restore whose steps it records. The table `stafett_runs` holds its state, attempt and last checkpoint. The arguments hold ids and non-sensitive values only. The agent fetches contexts, custom resource bodies and the driver's `actions.py` with `agentOperationInput`, and credentials with `agentOperationCredentials`, while it holds the lease; the server builds both answers from existing records and stores neither.

| Kind | Handler | What it does | On a lost agent |
| --- | --- | --- | --- |
| `create_instance` | `handlers/create_instance.py` | Setup pre hook, StyrminDeployment write, service aliases, setup post hook | fails with `AGENT_LOST` |
| `update_instance` | `handlers/update_instance.py` | StyrminDeployment write and service aliases | fails with `AGENT_LOST` |
| `upgrade_instance` | `handlers/upgrade_instance.py` | Upgrade hooks and the target write, in the order of [orchestration-flows.md](../backend/orchestration-flows.md#upgrade-order) | fails with `AGENT_LOST` |
| `run_job_command` | `handlers/run_job_command.py` | The Kubernetes Job of `runJob` | fails with `AGENT_LOST` |
| `velero_backup` | `handlers/velero_backup.py` | Creates and monitors a Velero Backup | resumes from its checkpoint |
| `velero_restore` | `handlers/velero_restore.py` | Deletes the namespace (in-place), creates and monitors a Velero Restore, finalizes | resumes from its checkpoint |
| `sync_bsl` | `handlers/sync_bsl.py` | Creates or deletes a Velero BackupStorageLocation, or updates its credentials | fails with `AGENT_LOST` |

How the operation loop (`agent/runtime/worker.py`) runs them:

- **Claim.** The loop keeps one `POST /stafett/worker/v1/claim` request open for up to 20 s. The server answers as soon as an operation is available. `agent.maxConcurrentOperations` (default 8) is the number of operations that run at once. An operation that waits for a child run gives its place back, so the child's own operation can start. At most 8 `create_instance` and 8 `upgrade_instance` operations are unfinished at once (`HOOK_OPERATIONS_AT_ONCE`), whatever the setting.
- **Run.** Stafett runs each operation as an asyncio task and reports to the server every 5 s, which renews its lease of 45 s. Every GraphQL request made under the operation (step, checkpoint, observation, input, credentials) names the operation and its attempt. The server answers `AGENT_LEASE_INVALID` unless that attempt holds a valid lease; the handler then stops and writes nothing more about the operation. It does not remove what it created in the cluster.
- **Complete.** The operation ends with the handler's result, or with a redacted error whose message starts with its code in brackets: the `error_code` of a `ServiceError`, or `HANDLER_ERROR`. `orchestration/dispatch.py` reads the code on the server.
- **Child tasks.** `stop_components`, `start_components` and `upgrade_deployment_version` start the server task `run_hook_primitive` as a child of the operation and wait for it. It is the only task that the agent's identity can start.
- **Scope.** A step is always recorded on the operation's own task, backup or restore, and a child task always acts on the operation's own deployment: the requests carry no parent and no deployment.
- **No local state.** The loop keeps nothing on disk. What it knows about an operation lives in memory and on the server.

The server decides what happens when the agent stops renewing a lease. `velero_backup` and `velero_restore` are given out again with a higher attempt and keep their checkpoint, up to 5 times; the other kinds fail with `AGENT_LOST`. When the agent stops in an orderly way, it returns its operations after 5 s, and the same rule applies without waiting for the lease. An operation that no agent starts within 10 minutes fails with `AGENT_UNAVAILABLE`. See [ADR-096](../../adr/0096-server-decided-recovery-with-checkpoints-ahead-of-work.md) and [`../backend/backup-restore.md`](../backend/backup-restore.md#resuming-a-backup-or-restore-after-a-lost-agent).

### Identity and protocol

The agent calls the API as the built-in user `styrmin-agent`. It reads its token from the file named by `STYRMIN_AGENT_TOKEN_FILE`, which the agent chart mounts read-only at `/var/run/styrmin/agent-token` from the Secret key `agent.token.existingSecret` / `agent.token.key`. Every request carries the bearer token. `AgentSessionAuth` (`orchestration/server.py`) admits it to the Stafett worker API and limits it to the agent's queue and tasks. The queue's name contains `AGENT_PROTOCOL_VERSION`: when the contract between the server and the agent changes, increase it, and an agent of the earlier release receives no work. `IsAgentServiceAccount` admits the user to the agent API, `reportPodStatuses`, `reportDeploymentStatuses`, `agentDeployments` and the REST route `GET /deployments/{id}/context`; every other field keeps its role check, and the user has the `READ_ONLY` role. See [ADR-092](../../adr/0092-agent-identity-styrmin-agent-token.md).

### Driver actions

The `create_instance` and `upgrade_instance` handlers run the driver's hooks in the Monty interpreter (`agent/actions/monty_host.py`), in a worker process of one `AsyncMonty` pool. The pool has one process for each hook operation that can be unfinished at once. The worker processes start with an empty environment and cannot open files, so they cannot read the agent token. See [`../backend/hooks-and-actions.md`](../backend/hooks-and-actions.md) and [ADR-093](../../adr/0093-driver-actions-run-in-monty-in-the-agent.md).

### Component profiles

A component profile records, for one instance and one component, the resolved image of each container, the container's `env` and `envFrom` (references kept as references), the pod template labels, the service account and the runtime class (`agent/profiles.py`). The operator's HelmRelease handler captures the profiles of an instance once its HelmRelease is Ready, and stores them in the Secret `styrmin-profile-<instance_id>` of the deployment namespace, labelled with the instance id. The Secret is created once and never updated. Before an upgrade writes anything, the `upgrade_instance` handler captures the profile of the previous instance from the live workload when it is missing. `execute_commands`, `get_component_images` and `get_component_labels` read the profile of the `previous` or `target` instance. See [ADR-094](../../adr/0094-component-profiles-for-previous-and-target.md).

### Network access of the agent pod

The agent chart creates a NetworkPolicy (`agent.networkPolicy.enabled`, default `true`) that allows egress from the agent pod only to DNS, the Styrmin API pods and the Kubernetes API server. When `agent.networkPolicy.kubernetesApi.cidrs` is empty, the chart reads the addresses and ports of the `default/kubernetes` Endpoints at install time; when it cannot (for example with `helm template`), it allows `kubernetesApi.ports` (443 and 6443) to any address. The policy takes effect only when the cluster's network plugin enforces NetworkPolicies. It applies to the agent pod only: a Kubernetes Job that a driver action starts can reach other deployments' services in the cluster.

## Directory structure (agent-side code)

```text
backend/styrmin_backend/
├── agent/
│   ├── runtime/                # Operation loop and agent API client
│   │   ├── worker.py           # Stafett worker: runs the handler of each operation
│   │   ├── client.py           # Agent API client: token, lease errors
│   │   ├── context.py          # OperationContext passed to a handler
│   │   ├── recovery.py         # How a resumed backup or restore continues
│   │   └── graphql/            # One operation per file (step, checkpoint, observation, input, …)
│   │
│   ├── handlers/               # One handler per agent operation kind
│   │   ├── create_instance.py, update_instance.py, upgrade_instance.py
│   │   ├── run_job_command.py, sync_bsl.py
│   │   ├── velero_backup.py, velero_restore.py, velero_common.py
│   │   ├── hook_steps.py       # Runs one hook mode as a step
│   │   ├── job_manifest.py     # Job manifest of run_job_command
│   │   └── styrmin_deployment_write.py # StyrminDeployment write with the instance-sequence guard
│   │
│   ├── actions/                # Driver actions in Monty
│   │   ├── monty_host.py       # Pool, limits, host module, output and error mapping
│   │   ├── primitives.py       # The primitives, bound to the operation's deployment
│   │   └── sandbox_actions.pyi # Stub of `styrmin_backend.actions` used by the load-time type check
│   │
│   ├── profiles.py             # Component profiles: capture, read, Secret reference check
│   ├── redaction.py            # Redaction of every error, step output and log line the agent writes
│   │
│   ├── tasks/                  # Helpers of the handlers
│   │   ├── service_aliases.py  # Service alias step: write, skip and delete ExternalName aliases
│   │   └── environment_services.py # Error of a failed read of an environment's services (#503)
│   │
│   ├── status/                 # Periodic status reporter (see "Status Reporter")
│   │   ├── reporter.py         # Polling loop, GraphQL mutations
│   │   ├── models.py           # Wire-format DTOs
│   │   ├── queries.py          # load_query() helper
│   │   └── *.graphql           # list_agent_deployments, report_pod_statuses, report_deployment_statuses
│   │
│   ├── steps/                  # Step writes of agent operations (spec 019)
│   │   ├── reporter.py         # StepReporter: recordAgentOperationStep calls under the lease
│   │   └── backup_components.py # One step per component of a Velero backup
│   │
│   └── service/                # Kubernetes service layer
│       ├── exceptions.py
│       └── kubernetes/
│           ├── primitives.py   # Low-level K8s ops (apply, delete, list, get_custom_resource)
│           ├── job_logs.py     # End of a failed Job's output (read_job_output_tail)
│           ├── service_alias_rules.py # Alias labels and rules shared by the alias step and the operator
│           ├── styrmin_deployment.py  # read_styrmin_deployment: the CR, or None on 404
│           ├── utils.py        # Reference helpers (namespace, release_reference)
│           └── resources/      # Resource builders
│               ├── custom_resource.py     # HelmRelease CRD
│               ├── blocks/                # Modular building blocks (metadata, spec, patches)
│               ├── builders/              # High-level builders (application, utility, backup)
│               └── utilities/             # Utility implementations (ingress, environment)
│
├── operator/                   # Kopf handlers, CRD schema, restore recovery (see operator.md)
│
└── entrypoint/
    └── combined.py             # asyncio.gather(kopf, status_reporter, operation_loop)
```

The workflows are *not* listed here: `backend/styrmin_backend/orchestration/` declares every Stafett task, and `backend/styrmin_backend/workflows/` holds the bodies that the server runs. The server side of the agent's GraphQL requests lives in `services/agent_operations/` (leases, inputs, credentials, status targets).

## Kubernetes resource building

The agent assembles Kubernetes manifests from the resolved `GlobalContext` and the application driver's templates. The output is a FluxCD v2 `HelmRelease` plus optional NetworkPolicies, Secrets, Services, and Middlewares — all created and managed by the operator (see [operator.md](operator.md) for phase ordering).

### HelmRelease

```python
# resources/custom_resource.py
class HelmRelease:
    api_version: str = "helm.toolkit.fluxcd.io/v2"
    kind: str = "HelmRelease"
    metadata: HelmReleaseMetadata
    spec: HelmReleaseSpec
```

### Resource blocks

Modular building blocks compose into final resource manifests:

| Block | Purpose |
|-------|---------|
| `MetadataBlock` | Name, namespace, labels, annotations |
| `SpecBlock` | HelmRelease spec (chart, values) |
| `PatchesBlock` | Strategic merge patches |

### Builders

| Builder | Purpose |
|---------|---------|
| `ApplicationHelmReleaseBuilder` | HelmRelease for application deployments |
| `UtilityHelmReleaseBuilder` | HelmRelease for utility deployments (ingress, etc.) |

### Utilities

`UtilityFactory` produces utility implementations (`IngressUtility`, `EnvironmentUtility`) for cluster-level infrastructure.

`IngressUtility` also builds the Ingress of each service that the driver declares `scope: external` (`kind` `http` or `https`): `build_resources` returns it next to the NetworkPolicies, Secrets and Middleware of the utility. `build_ingress_settings` gives the annotations and the class rules to both the chart post-render patch and this Ingress, so the two cannot drift. See [ADR-090](../../adr/0090-styrmin-builds-the-ingress-of-an-external-service.md) and [Ingresses that Styrmin builds](operator.md#ingresses-that-styrmin-builds).

### Post-render patches and the Helm hooks they reach

<!-- Extracted from specs/025-helm-v4-defaults on 2026-10-16 -->

`ApplicationHelmReleaseBuilder.build()` writes the patches below into the HelmRelease's `spec.postRenderers`, in this order. helm-controller runs with Helm v4 defaults (`postRenderStrategy: combined`), so Helm runs the post-renderers once on the chart's templates and Helm hooks together, and every patch whose target matches a Helm hook applies to it ([ADR-072](../../adr/0072-helm-v4-defaults-releases-keep-apply-method.md)). "Selector" is a component's identifier label selector, which kustomize matches against the resource's own `metadata.labels`.

| Patch (builder) | Target | Form | Reaches a Helm hook when |
| --- | --- | --- | --- |
| Ingress annotations (`AnnotationPatch`, `IngressUtility`) | `Ingress` | JSON6902 `add` under `/metadata/annotations/` | the hook is an `Ingress` |
| Ingress class: `SpecPatch` on `ingressClassName`, or `IngressClassNameRemovalPatch` with a dedicated ingress controller (`IngressUtility`) | `Ingress` | JSON6902 `add`, or strategic merge `null` | the hook is an `Ingress` and the deployment sets an ingress class or a dedicated ingress controller |
| Styrmin labels (`MetadataLabelsMergePatch`, `build_target_for_label_patches`) | every name (`.*`) | strategic merge | always, including a resource without `metadata.labels` |
| Styrmin pod template labels (`TemplateLabelPatch`) | `Deployment`, `StatefulSet` | JSON6902 `add` under `/spec/template/metadata/labels/` | the hook is a `Deployment` or `StatefulSet` |
| Component label (`MetadataLabelsMergePatch`, `build_target_for_component_labels`) | selector | strategic merge | the hook carries a component's identifier label |
| Component pod template label (`TemplateLabelPatch`) | `Deployment`, `StatefulSet` with the selector | JSON6902 `add` | the hook is a `Deployment` or `StatefulSet` that carries a component's identifier label |
| Replica count (`SpecPatch` on `replicas`, `build_component_replica_patches`) | `Deployment`, `StatefulSet` with the selector | JSON6902 `add` on `/spec/replicas` | the hook is a matching `Deployment` or `StatefulSet`, and an override, a driver default or a stopped component sets the count |
| Backup volumes annotation (`TemplateAnnotationPatch`, `build_backup_annotation_patches`) | `Deployment`, `StatefulSet` with the selector of a component that has a `backup` setting | strategic merge | the hook is a matching `Deployment` or `StatefulSet` |
| Scheduling (`AffinityPatch`, `TolerationsPatch`, `TopologySpreadPatch`, `NodeAffinityPatch`, `RuntimeClassPatch`, `ResourcesPatch`; `build_scheduling_post_rendering_patches`) | `Deployment`, `StatefulSet`, `DaemonSet`, `Job`, `CronJob`, `ReplicaSet`; with the selector of each component that has scheduling settings when the driver declares components | strategic merge; `ResourcesPatch` is a JSON6902 `replace` on `containers/0/resources` | the hook has one of these kinds and, for a driver that declares components, carries the identifier label of a component with scheduling settings |
| Component container overrides (`ContainerMergePatch`) and the guard (`ComponentContainerPatch`; `build_component_container_patches`) | `Deployment`, `StatefulSet` with the selector of a component that has a component container and an override that applies | strategic merge, then JSON6902 guard | the hook is a matching `Deployment` or `StatefulSet`; when it does not render the component container, the guard fails the install or upgrade with `COMPONENT_CONTAINER_NOT_FOUND` |

A Helm hook `Job` or `CronJob` gets the scheduling settings and the labels, but no override and no replica count. When you add a post-render patch, add it to this table.

## Combined process

The kopf operator, the status reporter and the operation loop run in a single async process and share one event loop via `asyncio.gather()` (`entrypoint/combined.py`). Driver hooks run in separate Monty worker processes, so a hook does not block this loop.

Graceful shutdown is coordinated through a single `asyncio.Event`: kopf's `@kopf.on.cleanup()` handler signals the event, and both the status reporter and the operation loop exit.

## Status Reporter

The status reporter is the mechanism by which the database reflects what is actually running in the cluster — separate from the completion of agent operations, which only describes the progress of the work.

### What it does

Every poll cycle, the reporter:

1. Calls the `agentDeployments` GraphQL query against the server to discover every live deployment, internal ones included, with its id, status and active instance id. The server needs the status of the ingress controller: it rejects new deployments while the controller is `FAILED`, and the terminal `Deleted` report tombstones a controller torn down after its environment's last app was deleted.
2. For each deployment, in its namespace:
   - Lists pods via `kr8s` and extracts phase, readiness, restart count, container statuses, node, start time, and the `styrmin/component` label (recorded as-is — see [ADR-007](../../adr/0007-pod-status-records-observed-state-not-declared-state.md)). Pods without the component label are reported with `component_name = None` rather than dropped. `containerStatuses` holds, in this order, a `pod` entry while the `PodScheduled` condition is `False` (its reason and the scheduler's message), one entry per init container in the pod's order, `sidecar` for an init container with `restartPolicy: Always` and `init` for any other, and one `container` entry per container; each entry carries the kubelet's `message` of a waiting container, except for `PostStartHookError`, whose message quotes the hook's output. The pod's restart count follows `kubectl get pods`: init container and sidecar restarts while the pod is not `Initialized`, then container and sidecar restarts ([ADR-088](../../adr/0088-pod-status-entries-for-init-containers-and-scheduling.md)).
   - Fetches the `StyrminDeployment` CRD (`styrmin.io/v1alpha1`) and reads `status.instanceId`, `status.phase`, `status.displayState`, `status.message`, `status.conditions`, and `status.managedResources`. A missing CRD is not an error — that deployment is simply skipped this cycle.
   - Sends `status.instanceId` as the report's `instanceId`: the instance whose spec the operator last handled (see [operator.md](operator.md#status)). A CR that no operator handler has touched since the agent was upgraded has no `status.instanceId`; the reporter then sends `spec.instanceId`. Before, the reporter always sent `spec.instanceId`, so right after a flow wrote a new spec a report could pair the new instance with the previous rollout's `Ready` phase.
3. Posts two independent GraphQL mutations to the server's `/graphql` endpoint:
   - `reportPodStatuses(reports: [DeploymentPodStatusReport!]!)` — server upserts pod rows and deletes stale ones (handled by `services/pod_status.py::report_pod_statuses`).
   - `reportDeploymentStatuses(reports: [DeploymentStatusReportInput!]!)` — server snapshots CRD status, runs the [phase history](#phase-history) for the report, and, when `displayState` maps to a known `DeploymentState`, updates `Deployment.status` (subject to the instance-mismatch guard described in [`../backend/reconciliation.md`](../backend/reconciliation.md) and `services/deployment_status.py`, and to the in-flight restore guard described in [`../backend/backup-restore.md`](../backend/backup-restore.md#display-state-mapping)).

Pod and CRD collection are wrapped in independent `try` blocks: a failure in one does not block reporting of the other.

### Phase history

<!-- Extracted from specs/019-task-steps on 2026-10-06 -->

For each deployment report, after it upserts the `DeploymentStatus` snapshot, `report_deployment_statuses` calls `services/steps/operator_history.py::apply_operator_report`. The phase history turns the report into changes of the task's operator-phase steps ([ADR-060](../../adr/0060-steps-and-derived-task-result.md)):

- **Finding the task.** A report in the `Deleting` or `Deleted` phase goes to the newest `delete_deployment` task of the deployment. Any other report goes to the task whose `instance_id` equals the report's `instanceId`, when that task belongs to the reporting deployment. A report that finds no task, or a task whose operator-phase steps are all `succeeded` or `superseded`, changes nothing and locks no row. A report outside `Deleting` and `Deleted` also changes nothing, and locks no row, once a newer task of the deployment has a succeeded `resource:styrmindeployment` or `resource:delete-request` step: the operator no longer works on that instance, and a late `Ready` must not succeed a failed step that superseding left `failed`. Until that newer write, reports for the instance still move the task's steps.
- **Moving forward.** `CreatingPrerequisites`, `CreatingHelmRelease`, `CreatingServices` and `Ready` succeed the earlier rollout steps and start the step of that phase. A step ends at the transition time of its CR condition (`NetworkPoliciesReady` and `SecretsReady`, `HelmReleaseReady`, `ServicesReady`, `Ready`) when the condition is `True`, else at the report time. `Deleting` starts the teardown step and `Deleted` succeeds it.
- **Failures.** Phase `Failed` or `displayState: Error` fails the first unfinished rollout step with the CR message. For the HelmRelease step and "Wait for the deployment to be ready", the error also lists up to five pods that have not finished, read from the stored pod statuses, with their causes: the scheduler's reason and message for a pod that is not scheduled, each container, init container or sidecar that waits or ended with a reason other than `ContainerCreating`, `PodInitializing` or `Completed` (with the kubelet's message, except for `CrashLoopBackOff`), each one that is not ready and runs again after restarts, each init container that is still running without restarts (`init container <name>: still running`), and each sidecar that runs without restarts and is not ready (`sidecar <name>: not ready`). Messages are cut to 300 characters ([ADR-088](../../adr/0088-pod-status-entries-for-init-containers-and-scheduling.md)).
- **Attempts and FluxCD.** A failed step starts a new attempt when a later report shows the operator working on it again, and succeeds with a new attempt when a later phase is reported. On the HelmRelease step, FluxCD's reason and message are kept as the step's detail, each new FluxCD reason ending in `Failed` adds an error, and `HelmReleaseRemediated` records the rollback time and message. The operator reads FluxCD every 60 seconds, so FluxCD attempts that fail faster than that count as one.

The phase history runs in a savepoint (`session.begin_nested()`) of the report's transaction. When it raises, its own writes roll back, the error is logged, and the snapshot and the `Deployment.status` change still commit.

`reportDeploymentStatuses`, `reportPodStatuses` and `agentDeployments` require the `styrmin-agent` identity (issue [#396](https://github.com/opsmill/styrmin/issues/396)).

### Cluster config fan-out after a state change

<!-- Extracted from specs/021-cluster-config-update on 2026-10-13 -->

When a report changes `Deployment.status`, `report_deployment_statuses` calls `_run_cluster_config_fanout_hook` in a second savepoint of the report's transaction. A report that does not change the status runs nothing. The hook does one of two things:

- When an internal deployment, such as the dedicated ingress controller, reaches `RUNNING`, it calls `continue_environment_fan_out`, which redeploys the applications that were waiting for that controller.
- When an application reaches `RUNNING`, `FAILED` or `DELETED`, or the controller reaches `FAILED`, it calls `tear_down_unused_ingress_controller`, which requests the deletion of the environment's controller once no application depends on it.

When the hook raises, its own writes roll back, the error is logged as `cluster_config_fanout_hook_error`, and the rest of the report still commits. See [ADR-066](../../adr/0066-cluster-config-fanout.md) §2 and §3, and the cluster config fan-out in [`../backend/services.md`](../backend/services.md).

### Cadence and lifecycle

- **Cadence**: configurable via `STYRMIN_AGENT_STATUS_POLL_INTERVAL` (seconds, default `5`).
- **Backend address**: `STYRMIN_URL_API` (default `http://localhost:8000`); the reporter posts to `${STYRMIN_URL_API}/graphql`.
- **Connection failures**: backend unreachable → log at `debug` and retry next cycle; never fatal.
- **Shutdown**: `run_status_reporter(shutdown_event, graphql_url, interval)` shares the same `asyncio.Event` as the operation loop. When kopf signals shutdown, the reporter exits its loop cleanly.

Entry point wiring lives in `entrypoint/combined.py`, where `asyncio.gather()` runs `kopf.operator(...)`, `run_status_reporter(...)` and `run_worker(...)` together. `main()` takes the `Settings` that `styrmin agent start` loaded and passes the reporter its GraphQL URL and interval from them.

### Why polling, not watching

The reporter polls rather than streaming Kubernetes watches because the design favours coalesced, deployment-scoped reports over per-event delivery: one network round-trip per deployment per cycle, with the server doing batch upserts and stale-row pruning. ADR-007 documents the related decision that observed state is *recorded as observed* and not validated against declared state.

## Kubernetes integration

### Primitives (`kubernetes/primitives.py`)

Low-level Kubernetes operations:

```python
def apply_resource(resource: dict) -> None:
    """Apply a K8s resource"""

def delete_resource(name: str, namespace: str, kind: str) -> None:
    """Delete a K8s resource"""
```

### Utils (`kubernetes/utils.py`)

Reference generation helpers:

```python
def generate_namespace_reference(context: GlobalContext) -> str:
    """Generate namespace name from context"""

def generate_release_reference(context: GlobalContext) -> str:
    """Generate HelmRelease name from context"""
```

## Key files

| File | Purpose |
|------|---------|
| [orchestration/tasks.py](../../../backend/styrmin_backend/orchestration/tasks.py) | Every Stafett task: the workflows and the agent operations |
| [agent/runtime/worker.py](../../../backend/styrmin_backend/agent/runtime/worker.py) | Operation loop: a remote Stafett worker, and the error of a failed operation |
| [agent/handlers/](../../../backend/styrmin_backend/agent/handlers/) | One handler per agent operation kind |
| [agent/actions/monty_host.py](../../../backend/styrmin_backend/agent/actions/monty_host.py) | Driver hooks in Monty: limits, host module, error codes |
| [agent/profiles.py](../../../backend/styrmin_backend/agent/profiles.py) | Component profiles |
| [agent/service/kubernetes/resources/custom_resource.py](backend/styrmin_backend/agent/service/kubernetes/resources/custom_resource.py) | HelmRelease CRD |
| [agent/service/kubernetes/resources/builders/application.py](backend/styrmin_backend/agent/service/kubernetes/resources/builders/application.py) | Application HelmRelease builder |
| [agent/status/reporter.py](backend/styrmin_backend/agent/status/reporter.py) | Periodic pod + CRD status reporter (`run_status_reporter`) |
| [agent/status/models.py](backend/styrmin_backend/agent/status/models.py) | Wire-format DTOs for the status reporter |
| [services/pod_status.py](backend/styrmin_backend/services/pod_status.py) | Server-side handler for `reportPodStatuses` (upsert + `delete_stale`) |
| [services/deployment_status.py](backend/styrmin_backend/services/deployment_status.py) | Server-side handler for `reportDeploymentStatuses` (snapshot + `displayState` → `Deployment.status`, then the phase history) |
| [services/steps/operator_history.py](backend/styrmin_backend/services/steps/operator_history.py) | Phase history: turns each status report into operator-phase step changes |
| [agent/steps/reporter.py](backend/styrmin_backend/agent/steps/reporter.py) | Step reporter: `recordAgentOperationStep` calls under the operation's lease |
| [agent/service/kubernetes/job_logs.py](backend/styrmin_backend/agent/service/kubernetes/job_logs.py) | Reads the end of a failed Job's output |
| [agent/tasks/service_aliases.py](backend/styrmin_backend/agent/tasks/service_aliases.py) | The alias step; see [Service aliases](../backend/orchestration-flows.md#service-aliases) |
| [agent/tasks/environment_services.py](backend/styrmin_backend/agent/tasks/environment_services.py) | `EnvironmentServicesReadError`: a failed read of the environment's services by the alias step |
| [agent/service/kubernetes/service_alias_rules.py](backend/styrmin_backend/agent/service/kubernetes/service_alias_rules.py) | `is_alias_of_deployment`, `teardown_deletes_aliases`: the rules that the alias step and the operator's teardown share |
| [agent/service/kubernetes/styrmin_deployment.py](backend/styrmin_backend/agent/service/kubernetes/styrmin_deployment.py) | `read_styrmin_deployment` |
| [entrypoint/combined.py](backend/styrmin_backend/entrypoint/combined.py) | Shared event loop: kopf + status reporter + operation loop |
