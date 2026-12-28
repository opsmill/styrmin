# Orchestration Flows

> **Where this runs.** Prefect runs on the server side only. The **server** registers workflows and submits flow runs through `PrefectManager` (this doc). The server chart's **task-worker** polls `styrmin-work-pool` and runs the INTERNAL flows. The work in the cluster runs as **agent operations**: an INTERNAL flow queues one with `run_agent_operation` and waits for it, and the **agent** claims it under a lease and runs its handler. The agent runs no Prefect code — see [`../agent/overview.md`](../agent/overview.md#agent-operations) and [ADR-091](../../adr/0091-agent-work-as-agent-operations-under-a-lease.md).

## Overview

Orchestration flows are Prefect `@flow` functions that run multi-step operations on the task-worker. `apply_state` and `run_job` live in `agent/tasks/orchestration.py`; the backup, restore and clone flows live in `workflows/templates/`. They are submitted via the `PrefectManager` (server-side).

```text
                        PrefectManager.run_action(APPLY_STATE)
                                    |
                                    v
                            ┌───────────────┐
                            │  apply_state  │  <-- INTERNAL, has all callbacks
                            │   (wrapper)   │      (on_completion, on_failure, etc.)
                            └───────┬───────┘
                                    │
                                    v
                    remediation.apply() → run_agent_operation(kind, arguments)
                                    │
                ┌───────────────────┼───────────────────┐
                │                   │                   │
        ┌───────▼──────────┐ ┌─────▼──────────┐ ┌─────▼──────────────┐
        │ create_instance  │ │update_instance │ │ upgrade_instance   │   agent operations,
        └──────────────────┘ └────────────────┘ └────────────────────┘   run by the agent

    Standalone (not wrapped by apply_state):
            ┌──────────────┐
            │   run_job    │  <-- INTERNAL, has own callbacks
            └──────┬───────┘
                   │ run_agent_operation(RUN_JOB_COMMAND)
                   v
         ┌──────────────────┐
         │ run_job_command  │  <-- agent operation, runs the Kubernetes Job
         └──────────────────┘
```

`run_agent_operation` (`services/agent_operations/dispatch.py`) creates a `pending` row in `agentoperation` with the kind, the arguments, the parent task, backup or restore, and the deployment. When the caller waits (the default), it polls the row every 1 s for the first 30 s, then every 5 s, and returns the validated result, or raises `AgentOperationFailedError` with the redacted error and error code. The arguments hold ids and non-sensitive values only; the agent fetches contexts, custom resource bodies and the driver's `actions.py` with `agentOperationInput` while it holds the lease. Operations started for a child task (a task with `started_by_step_id`) are created with `counts_toward_capacity = false`, so the agent claims them whatever its free capacity.

## Lifecycles without Prefect

<!-- Extracted from specs/008-deployment-deletion on 2026-05-02 -->

Not every lifecycle action goes through a Prefect flow. Two patterns coexist:

- **Orchestration-driven** (most lifecycle actions documented in this file): the mutation creates a `Task` with `status=PENDING` and a `prefect_flow_run_id`, reserves the deployment (see [Deployment reservations](#deployment-reservations)), dispatches a Prefect flow that runs the multi-step operation, and the flow's lifecycle callbacks (`on_completion`, `on_failure`, …) flip the task to its terminal state via the `callback` mutation.
- **State-driven** (added by the deployment-deletion feature): the mutation patches a single field on the cluster-side CRD, creates a **born-complete** `Task` (`status=SUCCESS`, `prefect_flow_run_id=None`) as the audit record, and returns immediately. There is no flow. Every subsequent state transition is observed off the existing reconciliation cadence — the operator drives the cluster work, and the agent's status reporter projects the resulting CRD state back to the DB.

Use state-driven when:

- The work to do is fundamentally one cluster patch (or a small set of synchronous calls) plus an asynchronous wait for the cluster to converge.
- The reconciler / status reporter already exists and can observe the relevant transitions without new instrumentation.
- The Task's role is to record "this was requested, by whom, when" (timeline / audit), not to track progress.

The current example is `delete_deployment` — see `dev/knowledge/backend/services.md` § "Deployment Lifecycle (incl. tombstoning)" for the full path. The pattern avoids reintroducing a long-running flow when the operator already has the same observation loop.

## Callback Mechanism

### orchestration_callback

Located at the top of `agent/tasks/orchestration.py`. POSTs to the server's GraphQL API to update task state. The `callback` mutation requires the `styrmin-actions` identity, so the callback sends a token from `action_api_token()` (issue #396):

```python
async def orchestration_callback(flow, flow_run: FlowRun, state: State) -> None:
    async with action_api_token() as api_token, httpx.AsyncClient() as client:
        await client.post(
            styrmin_server_url,
            json={
                "variables": {
                    "taskId": str(flow_run.parameters["task_id"]),
                    "stateName": state.name,
                    "stateMessage": state.message,
                    "stateType": state.type,
                },
                "query": "mutation Callback(...) { callback(...) { message success } }",
            },
        )
```

The callback reads `task_id` from the flow run parameters. Only flows that have `task_id` in their signature should register callbacks.

### Callback lifecycle

The internal `callback` mutation in `api/schema/mutation.py` maps Prefect states to task/deployment states:

| Prefect State | Task Status | Deployment Status |
|:---:|:---:|:---:|
| RUNNING | RUNNING | PENDING |
| COMPLETED | SUCCESS | RUNNING |
| FAILED | FAILED | FAILED |

When the callback sets a task to `FAILED`, `update_task_state` (`services/tasks.py`) also fails every pending or running step of the task that a flow records (every step kind except `OPERATOR_PHASE`), with the Prefect state message, or "The flow run failed" when Prefect sent none. The flow that owned those steps can no longer end them. A crashed flow run fails its task in the same way (`on_crashed`).

When a task, backup or restore reaches a terminal state, `end_holder` (`services/reservations.py`) fails its agent operations that are not finished with `PARENT_ENDED`, so the agent stops them at its next lease request, and releases the deployment reservation once no agent operation on the deployment still runs.

### Deployment reservations

<!-- Extracted from specs/agent-without-prefect on 2026-12-21 -->

One top-level state-changing operation runs per deployment at a time ([ADR-095](../../adr/0095-one-top-level-operation-per-deployment-reservation.md)). A request that changes a deployment calls `acquire_for` (`services/reservations.py`) in the transaction that creates its task, backup or restore. The insert into `deploymentreservation`, whose primary key is the deployment id, fails for a second request with `DeploymentBusyError` (`DEPLOYMENT_BUSY`); its message names the blocking holder's kind (`task`, `backup` or `restore`), its id and its type of work, and the request's transaction rolls back.

- **Requests that reserve:** deployment create, update, upgrade, delete, `runJob`, backup and restore, and `stopComponents` and `startComponents` when no `startedByStepId` is given.
- **Children do not reserve.** A task whose `started_by_step_id` points to a step of the task that holds the reservation for the same deployment (`is_child_of_holder`, followed up to 16 links) runs under that reservation.
- **Environment operations** (environment backup, environment restore, clone) reserve each constituent deployment in turn; a busy constituent is recorded as a constituent error.
- **Release.** `end_holder` releases the reservation when the holder is terminal and none of its agent operations still runs. The sweeper releases a reservation older than 60 s whose holder has ended and whose deployment has no running operation.
- Read-only requests never reserve.

## Steps recorded by the flows

<!-- Extracted from specs/019-task-steps on 2026-10-06 -->

Each flow and agent operation records its units of work as steps of its task, backup or restore, so users can view what ran, how long it took and why it failed without access to Prefect. The step recorder (`services/steps/recorder.py`) is the only code that creates or changes a step. It is reached in two ways. See [ADR-060](../../adr/0060-steps-and-derived-task-result.md).

- **INTERNAL flows** (`styrmin-work-pool`, database access) call the recorder directly through `services/steps/internal_flows.py`: `open_task_step`, `end_step` and `fail_open_steps`. Each write runs in its own transaction.
- **Agent operations** use the step reporter (`agent/steps/reporter.py`), which sends `recordAgentOperationStep` under the operation's lease, as the `styrmin-agent` user. The request carries a step key and no parent: the server takes the parent from the operation. `reporter.step(key, name, kind)` is an async context manager: it records `STARTED`, then `SUCCEEDED`, or `FAILED` with the formatted exception before it re-raises. Each event carries `occurredAt`, the writer's clock. Errors and output are redacted before they are sent.

A step write never fails the work, except a lost lease. When a write fails (network error, GraphQL error, timeout), the reporter or the INTERNAL helper logs a warning and the work continues. When the server answers `AGENT_LEASE_INVALID`, the reporter raises `LeaseLost` and the agent stops the operation.

### Task types of reconcile tasks

The `apply_state` service function (`services/reconciliation/__init__.py`) takes a `task_type` argument and stores the new instance in `Task.instance_id`, so operator reports find the task. Each caller passes the operation it starts:

| Caller | Task type |
|---|---|
| `deploy_application` (`deploy`) | `create_instance` |
| `update_deployment`, `redeploy_for_environment_update` | `update_instance` |
| `create_ingress_controller`, called by `_ensure_ingress_controller` on the first deploy and by the cluster config fan-out for a `CREATE` action | `create_instance`. The code chooses `update_instance` when the deployment already has an instance, but the controller deployment it creates never has one. |
| Cluster config fan-out, `REDEPLOY` action on a dedicated ingress controller (through `redeploy_for_environment_update`) | `update_instance` |
| `update_deployment_version` (`updateDeploymentVersion`) | `upgrade_instance` |
| `stop_components`, `start_components` (`services/primitives.py`) | `stop_components`, `start_components` |

<!-- Extracted from specs/021-cluster-config-update on 2026-10-13 -->

The type names the operation the user asked for, not the flow that runs: a version change is an `upgrade_instance` task even when the driver has no upgrade hook and the remediation runs `update_instance`. The step list shows which operation ran. Tasks created before this change keep the type `noop`; `noop` remains the default of the argument.

`stop_components`, `start_components` and `update_deployment_version` also accept `started_by_step_id`. A driver action's primitives set it through `startAgentChildTask`, which always acts on the operation's own deployment. Each checks it with `check_starting_step` (`services/steps/reads.py`) right after it loads the deployment, before it changes anything and before the no-op return of `update_deployment_version`: `StepNotFoundError` when it names no step, `InvalidStartingStepError` when the step is not a step of a task of the same deployment. `apply_state` stores it in `Task.started_by_step_id`.

## Flow: apply_state

The top-level orchestration wrapper. Has all lifecycle callbacks.

```python
@flow(
    on_cancellation=[orchestration_callback],
    on_completion=[orchestration_callback],
    on_failure=[orchestration_callback],
    on_crashed=[orchestration_callback],
    on_running=[orchestration_callback],
)
async def apply_state(
    task_id: UUID,
    deployment_id: UUID,
    new_instance_id: UUID,
    current_instance_id: UUID | None,
) -> State | None:
    plan_step_id = await open_task_step(task_id, steps.PLAN)
    try:
        # Loads the deployment and both instances, diffs them, builds the remediation,
        # or returns Completed(message="No remediation needed").
        remediation = await _plan_remediation(...)
    except Exception as exc:
        await end_step(plan_step_id, error=format_exception(exc))
        raise
    await end_step(plan_step_id)
    if isinstance(remediation, State):
        return remediation

    try:
        return await remediation.apply(task_id=task_id)
    except Exception as exc:
        await fail_open_steps(StepParent.of_task(task_id), str(exc))
        raise
```

Called by: `PrefectManager.run_action(PrefectAction.APPLY_STATE, parameters={...})`

The flow records the `plan` step ("Plan the changes") through the recorder directly. The service that schedules `apply_state` commits the task row after it dispatches the flow, so `open_task_step` retries every 0.5 seconds while the task row does not exist, for up to 10 seconds, then logs a warning and returns `None`; `end_step(None)` does nothing. A task with nothing to apply has only the `plan` step.

The flow applies the remediation after the unit of work closes, so the session's database connection is released while the agent operation runs. `remediation.apply()` calls `run_agent_operation` with the remediation's kind and arguments and waits. When the operation fails, `run_agent_operation` raises, and `apply_state` fails the task's open flow-kind steps with the error before it re-raises: an operation that the agent lost cannot end the step it was running.

When planning finds a hook declared by the driver version and the driver version has no stored `actions.py` (`ActionSourceMissingError`, `ACTION_SOURCE_MISSING`), `apply_state` ends the `plan` step without an error, records the step of that hook and mode as failed, and the flow fails. Loading the driver again stores the source.

**Key**: Only `apply_state` has callbacks. The agent operation reports its outcome on its row, not through a callback.

## Agent operation: create_instance

Handler `agent/handlers/create_instance.py`. Arguments: the instance id, the setup pre and post hooks (action name and function), and the `internal` flag. The handler fetches the instance's context and the driver version's `actions.py` with `agentOperationInput`. The kopf operator reconciles all Kubernetes resources from the StyrminDeployment.

Execution order, with the step that each part records:

```text
1. Run the setup pre-hook (if declared)    step hook:setup:pre
2. Apply the deployment namespace with     step resource:styrmindeployment
   labels, then write the StyrminDeployment ──> operator reconciles in
   unless it holds a higher sequence            ordered phases (NetworkPolicies,
                                                Secrets -> HelmRelease ->
                                                Services, Middlewares)
3. Apply cross-namespace ExternalName      step resource:service-aliases
   service aliases and delete the stale    (only when there are aliases
   ones (only when step 2 wrote the CRD)   to apply or to delete)
4. Run the setup post-hook (if declared)   step hook:setup:post
```

A write never replaces a StyrminDeployment that holds an instance with a higher sequence than its own, and then skips its service aliases; see [Write order of the StyrminDeployment](../agent/operator.md#write-order-of-the-styrmindeployment).

When the `resource:styrmindeployment` step succeeds, the recorder creates this task's four operator-phase steps (none for an internal deployment) and supersedes the open operator-phase steps of the deployment's older tasks. See [Remediation steps](#remediation-steps).

## Agent operation: update_instance

Handler `agent/handlers/update_instance.py`. Arguments: the instance id. Updates an existing instance (a config change, or a version change when the driver declares no upgrade core hook) by rewriting the StyrminDeployment.

```text
1. Apply the deployment namespace with labels,  step resource:styrmindeployment
   then write the StyrminDeployment, unless it  ──> operator reconciles the new
   holds a higher sequence                          HelmRelease and utility resources
2. Apply cross-namespace service aliases and    step resource:service-aliases
   delete the stale ones (only when step 1
   wrote the CRD)
```

No hooks are involved in updates. The namespace write creates the namespace when it does not exist, for example when the deployment's create operation stopped before it reached its own namespace write ([#313](https://github.com/opsmill/styrmin/issues/313)). An existing namespace keeps its labels. The child tasks of the primitives `stop_components`, `start_components` and `upgrade_deployment_version` run as `update_instance` operations.

## Agent operation: upgrade_instance

Handler `agent/handlers/upgrade_instance.py`. Arguments: the target instance id, the previous instance id, the target version, and the upgrade pre, core and post hooks. The remediation chooses `upgrade_instance` only when the target driver version declares an upgrade core hook; otherwise a version change runs `update_instance`.

### Upgrade order

<!-- Extracted from specs/agent-without-prefect on 2026-12-21 -->

Before it writes anything, the handler makes sure the component profile of the previous instance exists, and captures it from the live workload when it is missing, so `execute_commands(..., version="previous")` runs with the image and environment of the version that was running when the upgrade started ([ADR-094](../../adr/0094-component-profiles-for-previous-and-target.md)). Then:

```text
1. Run the upgrade pre-hook (if declared)                  step hook:upgrade:pre
2. Run the upgrade core hook. upgrade_deployment_version   step hook:upgrade:core
   applies the target, or a child task of stop_components
   or start_components applies it
3. Write the target StyrminDeployment, only when the       step resource:styrmindeployment
   target has not been applied yet; the write also patches
   the CR status to displayState=Deploying / phase=Pending
4. Apply cross-namespace service aliases and delete the    step resource:service-aliases
   stale ones (only when the target was written)
5. Run the upgrade post-hook (if declared)                 step hook:upgrade:post
```

The target is no longer written before the hooks. The earlier reason for writing it first, that a write at the end would replace the later instances of the hooks' child tasks, no longer holds: a write leaves a StyrminDeployment with a higher instance sequence unchanged (#386). A hook can therefore run a command against the previous version while it still runs.

While the pre and core hooks run, the StyrminDeployment still holds the previous instance, and its status reports name that instance. The server ignores a status report for an instance that is not the deployment's active instance (`services/deployment_status.py`). When the core hook fails, the deployment is therefore `failed` while its pods keep running the previous version. Upgrading again, or back to the previous version, recovers it.

## Service aliases

Each deployment has its own namespace, so the applications of an environment cannot resolve each other's short service names. `agent/tasks/service_aliases.py` builds an `ExternalName` Service, an alias, that points a short name to the service in its owner's namespace. Each of the three instance operations writes two sets: the aliases of the other deployments' services in its own namespace, and the aliases of its own services in the namespaces of the other deployments that have services. A cross-target restore runs the same step for the counterpart deployment (see [Aliases of a cross-target restore](#aliases-of-a-cross-target-restore)).

- An alias is named after the service's resolved name, which a service-name override sets, because that name is what the peers resolve. It carries the labels `styrmin.io/service-alias: "true"` and `styrmin.io/deployment-id: <id of the deployment that owns the service>` ([ADR-073](../../adr/0073-kubernetes-objects-named-and-found-by-record-id.md)).
- Before it applies the aliases, the alias step lists the aliases of every namespace (`styrmin.io/service-alias=true`) and selects the stale ones of its deployment: those whose name is not one of the deployment's current resolved names. An alias without the `styrmin.io/deployment-id` label, which versions before [#491](https://github.com/opsmill/styrmin/issues/491) created, belongs to the deployment whose namespace its `externalName` points into.
- The alias step selects stale aliases by name, not by namespace, because another deployment's operation also writes this deployment's aliases into its own namespace, which this operation does not write to.
- The alias step deletes each stale alias with a `resourceVersion` precondition. When another deployment's operation rewrote the alias since the list, for example because that deployment took the freed name, the delete fails with 409 and the alias step keeps the alias.
- Before it computes the aliases, the alias step reads the services of the environment from the server (`with_current_peer_services`). The agent sends the `environmentServices` query (`AgentListEnvironmentServices`) as the `styrmin-agent` user. The server builds an operation's context when its change is requested, so the context lists no deployment requested after it. When B is requested just after A, only B's context lists A, and B's alias step can run before A's operation has created A's namespace. With the context's list alone, B's operation skipped the aliases between the two and A's operation never wrote them (CI run [39030125607](https://github.com/opsmill/styrmin/actions/runs/39030125607) of PR #516). With the server's list, the alias step that runs last writes both sets, because each operation creates its own namespace before its alias step, so both namespaces exist by then. The step keeps the deployment's own services from the context, so the aliases of its own services match the Services that this operation deploys. When the server cannot be read, the step logs a warning and uses the context's list.
- Before it writes, the alias step reads, for each namespace that an alias is written into or points into and for the namespace of each stale alias, the Namespace and the StyrminDeployment named after it (`find_departing_namespaces`). A namespace is departing when the Namespace is missing or `Terminating`, or when its StyrminDeployment has `spec.deletionRequested: true` or a `metadata.deletionTimestamp`. A namespace that is `Active` and has no StyrminDeployment, for example while a new deployment's create operation has not written its StyrminDeployment yet, is not departing. A namespace that does not exist yet, because its deployment's operation has not created it, also counts as departing: the cluster holds nothing that tells it apart from the namespace of a deleted deployment. That deployment's own operation writes the skipped aliases later, from the server's list of services (see the previous bullet). The alias step skips each alias that is written into or points into a departing namespace, and keeps each stale alias that is in a departing namespace. It reads the cluster instead of its context because the context can be built before the user requests a deletion, and the server sets `spec.deletionRequested` before the deployment's status becomes `DELETING` ([#503](https://github.com/opsmill/styrmin/issues/503)).
- After its writes, the alias step reads the Namespace and the StyrminDeployment again, for the namespaces that the written aliases point into (`find_deleted_deployment_namespaces`). This second read follows the rule by which the operator's teardown deletes aliases. A namespace counts when its StyrminDeployment has `spec.deletionRequested: true`, whatever the phase of the Namespace, or has a `metadata.deletionTimestamp` while the Namespace exists and is not `Terminating` (`kubectl delete styrmindeployment`). A Namespace that is missing or `Terminating` without a deletion request does not count, because a restore deletes the namespace in this way: Velero restores the namespace later and no operation runs, so an alias that the alias step deleted would stay missing.
- The alias step deletes each alias it wrote that points into a namespace that the second read counts, whatever namespace holds the alias. On the `kubectl delete styrmindeployment` path the namespace is not deleted, so the alias would stay if the alias step left it. Kubernetes allows a delete in a `Terminating` namespace. The alias step deletes with the `resourceVersion` that its write returned, so it does not delete an alias that another operation rewrote in between, and it logs whether the delete deleted the alias.
- A read and a write cannot be one atomic operation, so a deletion requested between the first read and a write lets that write through. The second read then finds the request and the alias step deletes the alias, or, when the request comes after the second read, the operator's teardown lists the alias and deletes it. One case remains. When the StyrminDeployment is already gone at the second read, that read cannot tell a deletion from a restore, so it keeps the alias. An alias written after the delete handler's teardown listed the aliases, and before the StyrminDeployment was removed, can then remain.
- The alias step writes each alias with a create, then a replace when the create returns 409 (`apply_service`). When the write returns 404 (the namespace or the Service is gone) or 403 because the namespace is terminating (the cause `NamespaceTerminating`, or the message "because it is being terminated"), the alias step logs it and skips that alias, and the step does not fail. Any other error, such as a 403 from RBAC, fails the step.
- The alias step creates no namespace. Each instance operation creates its own namespace before it writes the StyrminDeployment, and writes its aliases only after that write. So a namespace that is missing when the alias step runs belongs to another deployment: one that was deleted, or one whose operation has not written its StyrminDeployment yet. The alias step skips the aliases written into it or pointing into it. For a deployment that was not deleted, that deployment's own operation writes them, from the server's list of services. While a namespace is terminating, the alias steps skip the aliases written into it or pointing into it, and leave the existing ones in place. After an in-place restore, the namespace holds the aliases that Velero restored from the backup, and the aliases of the restored deployment in the other namespaces are as they were before the restore. A cross-target restore restores no alias and writes the counterpart's aliases itself.
- One case loses aliases. A deployment that is created, updated or upgraded while another deployment of its environment is being restored in place skips the aliases between the two, because the restored deployment's namespace is terminating or missing. No operation runs when the restore ends, so the aliases stay missing until a change of either deployment runs a create, update or upgrade operation. The user documentation describes the recovery in [Backups and restores](../../../docs/docs/concepts-and-architecture/backups-and-restores.md#what-happens-when-you-restore).
- Deleting a deployment deletes its aliases in the other namespaces. The operator's teardown lists the deployment's aliases in all namespaces with two label selectors that the API server applies: `styrmin.io/deployment-id=<id>`, and `!styrmin.io/deployment-id` for the aliases without the label, of which it keeps those whose `externalName` points into the deployment's namespace. It deletes each alias with the `resourceVersion` of the listing, so it does not delete a Service that replaced the alias since, such as another deployment's `ClusterIP` Service with the same name. See [Deletion](../agent/operator.md#deletion) ([#503](https://github.com/opsmill/styrmin/issues/503)).

<!-- Extracted from specs/026-delete-service-aliases on 2026-10-17 -->

The two reads decide as follows for the namespace of a deployment over its life. "Skipped" means that the first read counts the namespace as departing, so the alias step writes no alias into it or pointing into it. "Deleted after the write" means that the second read counts it, so the alias step deletes the aliases pointing into it that it wrote. The decisions are those of `_is_departing` and `_is_deployment_deleted` in `agent/tasks/service_aliases.py` ([ADR-077](../../adr/0077-alias-flow-reads-deletion-state-at-write-time.md)).

| Moment | Namespace | StyrminDeployment | Skipped (first read) | Deleted after the write (second read) |
| --- | --- | --- | --- | --- |
| Running | `Active` | exists, no flag | no | no |
| User requested the deletion | `Active` | `spec.deletionRequested: true` | yes | yes |
| Operator requested the namespace deletion | `Terminating` | `spec.deletionRequested: true`, `deletionTimestamp` set | yes | yes |
| Namespace gone, status `DELETED` | absent | absent | yes | no |
| `kubectl delete styrmindeployment` | `Active` | `deletionTimestamp` set | yes | yes |
| New deployment, before its StyrminDeployment write | `Active` or absent | absent | no if `Active`, yes if absent | no |
| A restore deletes the namespace | `Terminating`, then absent | no flag, then `deletionTimestamp` set, then absent | yes | no |

### Aliases of a cross-target restore

A cross-target restore, the restore that an environment clone runs into a counterpart deployment, restores none of the source's aliases and writes the counterpart's aliases itself ([#530](https://github.com/opsmill/styrmin/issues/530)). The source's aliases point to the namespaces of the source environment, so a restored alias sent the clone's calls by short service name to the source's deployments.

- `build_velero_restore` (`agent/service/kubernetes/resources/builders/backup.py`) gives the cross-target Velero `Restore` a `spec.labelSelector` that matches every object except the aliases: `CROSS_TARGET_LABEL_SELECTOR`, one `matchExpressions` entry with key `styrmin.io/service-alias`, operator `NotIn` and values `["true"]`. An in-place restore renders no selector, so it still restores the deployment's aliases from the backup.
- `execute_restore_workflow` renders the counterpart's CR body with `_build_counterpart_crd_body` from the context of the counterpart's active instance. The `velero_restore` agent operation fetches it with `agentOperationInput` before it deletes the namespace. After `restore:recovery` succeeds, the handler runs the alias step of the instance operations, `apply_service_aliases_step`, with that context, and records it on the restore as `resource:service-aliases` when it has aliases to write or delete. The context's `environment_id` label names the new environment, so the server's list of services holds only deployments of the new environment: no alias points to a source namespace, and a source deployment without a counterpart gets none. The counterpart whose restore ends last writes the aliases in both directions with each counterpart whose namespace exists.
- When the alias step raises, the operation's result has `recovered: true` and `aliases_error: "Create and delete service aliases: <cause>. To write the aliases, change the configuration or the parameters of the deployment, or upgrade it."`. The INTERNAL flow then sets the restore to `FAILED` with that error and the counterpart deployment to `RUNNING`, because the recovery succeeded and the counterpart's workloads run. A failed Velero restore or a failed recovery still sets both to `FAILED`. The handler does not call `mark_failed` on the counterpart's StyrminDeployment: its workloads run, and the operator's rollout of the recovered spec would replace that status. Only the restore and the clone entry, which reads `failed` with the reason `the restore failed: <error>`, record the failure. A change to the counterpart's configuration or parameters, or an upgrade, runs an instance operation that writes the aliases. The restore and the clone entry still read `failed` after that repair, because they record the restore.
- `service_aliases_error` (`agent/handlers/velero_restore.py`) builds that error on one line: the name of `steps.SERVICE_ALIASES`, the cause, and the repair. For a Kubernetes `ApiException`, the cause is `describe_api_answer(exc.status, exc.reason, exc.body)` (`agent/service/kubernetes/utils.py`): "the Kubernetes API answered <status>: <message>", where the message is the one of the Kubernetes `Status` in the body, else the HTTP reason. `str(ApiException)` would add the HTTP headers and body, which the clone entry and `styrminctl env-clones get` show on one line. For any other exception, the cause is `format_exception(exc)`, "<type>: <message>". `StepReporter.step` records the full error on the step.
- The clone relies on Velero 1.18.1 (chart `12.1.0` in `helm/styrmin/Chart.yaml`) checking `spec.labelSelector` only on the items it reads from the backup ([`restore.go` L2349-L2352](https://github.com/vmware-tanzu/velero/blob/v1.18.1/pkg/restore/restore.go#L2349-L2352)). Velero creates the target namespace ([`restore.go` L725-L760](https://github.com/vmware-tanzu/velero/blob/v1.18.1/pkg/restore/restore.go#L725-L760)), restores the pod volumes of each restored pod ([`restore.go` L1739-L1743](https://github.com/vmware-tanzu/velero/blob/v1.18.1/pkg/restore/restore.go#L1739-L1743)) and restores additional items ([`restore.go` L1381-L1417](https://github.com/vmware-tanzu/velero/blob/v1.18.1/pkg/restore/restore.go#L1381-L1417)) without checking the selector. Pods, PVCs, Secrets, the StyrminDeployment and the operator's own Services carry no `styrmin.io/service-alias` label, so they match it. A review of a Velero upgrade must check that this still holds: the unit tests in `backend/tests/unit/agent/test_backup_builders.py` check only that a cross-target restore renders the selector.

## Remediation steps

The three instance operations record their steps with the agent's step reporter. Keys, names and kinds come from `domain/steps.py`:

| Key | Name | Kind | Recorded by |
|---|---|---|---|
| `plan` | Plan the changes | `PLAN` | `apply_state`, directly |
| `hook:setup:pre` | Run the setup pre-hook | `HOOK` | `create_instance`, when the driver has a setup pre-hook |
| `resource:styrmindeployment` | Write the StyrminDeployment resource | `RESOURCE_WRITE` | all three instance operations |
| `hook:upgrade:pre` | Run the upgrade pre-hook | `HOOK` | `upgrade_instance`, when the driver has an upgrade pre-hook |
| `hook:upgrade:core` | Run the upgrade hook | `HOOK` | `upgrade_instance` |
| `resource:service-aliases` | Create and delete service aliases | `RESOURCE_WRITE` | all three instance operations, only when the operation wrote the StyrminDeployment and has aliases to apply or stale aliases to delete |
| `hook:setup:post` | Run the setup post-hook | `HOOK` | `create_instance`, when the driver has a setup post-hook |
| `hook:upgrade:post` | Run the upgrade post-hook | `HOOK` | `upgrade_instance`, when the driver has an upgrade post-hook |

A hook step covers one run of a hook mode. Output that the hook prints is kept up to 64 KiB, redacted and written to the hook step. A child task that a primitive starts records the hook step as its `started_by_step_id`.

The operations do not record the operator's work. When `resource:styrmindeployment` succeeds, the recorder:

1. Creates this task's operator-phase steps: `operator:prerequisites` ("Create network policies and secrets") as running, then `operator:helmrelease` ("Install or upgrade the HelmRelease"), `operator:services` ("Create services and middlewares") and `operator:ready` ("Wait for the deployment to be ready") as pending. An internal deployment gets none, because users cannot open its tasks.
2. Supersedes the pending and running operator-phase steps of the deployment's older tasks (status `SUPERSEDED`, `superseded_by_task_id` set to this task), because the operator abandons an earlier rollout as soon as the spec changes. A task is older when it was created first; tasks created at the same time are ordered by id. The steps of newer tasks do not change. When a `resource:styrmindeployment` or `resource:delete-request` step of a newer task has already succeeded, this success arrived late: the first such newer task supersedes this task's new operator-phase steps instead.

The status reporter's reports then move those steps forward (`services/steps/operator_history.py`, called from `report_deployment_statuses`). See [`../agent/operator.md`](../agent/operator.md) for the CR status that drives them.

A delete has no flow. `delete_deployment` records `resource:delete-request` ("Request the deletion") as succeeded after it patches the CR, or after it sets the deployment to `DELETING` when no CR exists, supersedes the open operator-phase steps of the deployment's older tasks (all its other tasks, because the delete task is the newest), and creates `operator:teardown` ("Remove the deployment's resources and namespace") as pending. Reports in the `Deleting` and `Deleted` phases go to the deployment's newest `delete_deployment` task.

## Flow: run_job

`runJob` (`services/primitives.py`) reserves the deployment, creates a `run_job` task and starts `PrefectAction.RUN_JOB`. The INTERNAL flow `run_job` keeps the lifecycle callbacks, because it is not wrapped by `apply_state`. It stores the environment values in the server-side Prefect Secret block `styrmin-job-<task_id>-env`, queues a `run_job_command` agent operation whose arguments keep only the variable names, waits for it, and deletes the block when the operation ends. When the operation fails, `run_job` fails the task's open flow-kind steps before it re-raises.

The `run_job_command` handler (`agent/handlers/run_job_command.py`) reads the values with `agentOperationCredentials` under its lease, and checks that their names are the ones the operation lists. It builds the Job manifest (`agent/handlers/job_manifest.py`) with:

- the name `job-run-<task_id>` and the label `styrmin.io/task-id`, so a second run of the same task finds the Job and fails with `JOB_RUN_ALREADY_EXISTS` instead of running the command again;
- `ttlSecondsAfterFinished: 3600`;
- pod affinity to Neo4j instances, and tolerations for node failures;
- one container `prefect-job` with the specified image, env, and commands.

It runs `run_kubernetes_job(manifest, namespace)` inside the `command` step ("Run the job's command", kind `COMMAND`). When the Job fails, `run_kubernetes_job` raises `JobFailedError` carrying the end of the output of the manifest's first container (see [hooks-and-actions.md](hooks-and-actions.md#command-output-of-a-failed-job)), and the handler records that output on the `command` step, redacted.

## Workflow Catalogue

Located in `workflows/catalogue.py`. Maps `PrefectAction` enums to `WorkflowDefinition` objects. Every entry today uses `LocalSourceWorkflowDefinition` (no Git pull at flow-run time):

| PrefectAction | Flow Function | Module | Type |
|---|---|---|---|
| `APPLY_STATE` | `apply_state` | `agent.tasks.orchestration` | INTERNAL |
| `RUN_JOB` | `run_job` | `agent.tasks.orchestration` | INTERNAL |
| `EXECUTE_BACKUP` | `execute_backup_workflow` | `workflows.templates.backup` | INTERNAL |
| `EXECUTE_RESTORE` | `execute_restore_workflow` | `workflows.templates.backup` | INTERNAL |
| `EXECUTE_ENVIRONMENT_CLONE` | `execute_environment_clone_workflow` | `workflows.templates.clone` | INTERNAL |
| `CLEANUP_EXPIRED_SESSIONS` | `cleanup_expired_sessions_flow` | `workflows.templates.session_cleanup` | INTERNAL |
| `SEND_TELEMETRY_REPORT` | `send_telemetry_report_flow` | `workflows.templates.telemetry` | INTERNAL |

Every flow runs on `styrmin-work-pool`, the only work pool. Driver actions are not Prefect deployments: their source is stored with the driver version (`actions_source`) when the driver is loaded, and the agent runs them in Monty ([hooks-and-actions.md](hooks-and-actions.md)). The `sync_bsl` work of the BackupStorageLocation mutations is an agent operation that the mutation queues without waiting.

### Cutover from the agent's work pool

On its first start after the upgrade, the server's `PrefectManager.initialize` runs `cutover_user_work_pool` before it sets up the work pools (`workflows/manager.py`). It fails each running task whose flow waits on an unfinished run of the former `user-work-pool` with `AGENT_CUTOVER`, deletes the deployments of that pool (the former agent flows and the driver action deployments), then deletes the pool. It does nothing when the pool is gone.

Two INTERNAL entries also carry a cron schedule, which Prefect reads as UTC, so they run without a caller: `CLEANUP_EXPIRED_SESSIONS` at 03:17 (`17 3 * * *`, [ADR-016](../../adr/0016-authentication-and-sessions.md)) and `SEND_TELEMETRY_REPORT` at 02:43 (`43 2 * * *`). `SEND_TELEMETRY_REPORT` reads the telemetry settings when it runs, sends nothing when telemetry is off or when the run starts more than one hour after its scheduled time, logs one INFO line that says whether the report was sent, and never raises, so its run always ends `Completed`. See [ADR-061](../../adr/0061-server-anonymous-daily-telemetry.md).

## PrefectAction Enum

Located in `workflows/models.py`:

```python
class PrefectAction(Enum):
    APPLY_STATE = "apply_state"
    RUN_JOB = "run_job"
    EXECUTE_BACKUP = "execute_backup"
    EXECUTE_RESTORE = "execute_restore"
    EXECUTE_ENVIRONMENT_CLONE = "execute_environment_clone"
    CLEANUP_EXPIRED_SESSIONS = "cleanup_expired_sessions"
    SEND_TELEMETRY_REPORT = "send_telemetry_report"

    def to_tag(self) -> str:
        return f"action/{self.value}"
```

Note: The enum values are used as Prefect deployment tags for lookup.

## CRD-Based Deployment

<!-- Extracted from specs/001-deployment-crd on 2026-04-06 -->

The instance operations create or update `StyrminDeployment` CRDs instead of directly managing HelmReleases and utility resources. The kopf operator handles all Kubernetes resource lifecycle from the CRD (see [`../agent/operator.md`](../agent/operator.md) for details).

What an instance operation does:

1. Fetch the instance's `GlobalContext`, which the server resolved when it created the instance, with `agentOperationInput`
2. Serialize the context into the StyrminDeployment CRD spec
3. Create or update the CRD via kubernetes-asyncio
4. Run the driver's hooks in Monty

HelmRelease creation, utility resource creation and HelmRelease polling are the operator's work. See ADR-004 and ADR-005.

## Key Files

| File | Purpose |
|------|---------|
| [agent/tasks/orchestration.py](backend/styrmin_backend/agent/tasks/orchestration.py) | `apply_state`, `run_job`, `orchestration_callback` |
| [services/agent_operations/dispatch.py](backend/styrmin_backend/services/agent_operations/dispatch.py) | `run_agent_operation`: queue an agent operation and wait for it |
| [services/agent_operations/sweeper.py](backend/styrmin_backend/services/agent_operations/sweeper.py) | Expired leases, unclaimed operations, reservation repair |
| [services/reservations.py](backend/styrmin_backend/services/reservations.py) | `acquire_for`, `is_child_of_holder`, `end_holder` |
| [services/reconciliation/remediation.py](backend/styrmin_backend/services/reconciliation/remediation.py) | `Remediation.apply`, the choice of `create_instance`, `update_instance` or `upgrade_instance` |
| [agent/handlers/](backend/styrmin_backend/agent/handlers/) | The handler of each agent operation kind |
| [agent/steps/reporter.py](backend/styrmin_backend/agent/steps/reporter.py) | Step reporter: `recordAgentOperationStep` calls under the lease |
| [services/steps/internal_flows.py](backend/styrmin_backend/services/steps/internal_flows.py) | Step writes from INTERNAL flows (`open_task_step`, `end_step`, `fail_open_steps`) |
| [services/steps/recorder.py](backend/styrmin_backend/services/steps/recorder.py) | Step recorder, the only code that changes steps |
| [domain/steps.py](backend/styrmin_backend/domain/steps.py) | Step keys, names and kinds |
| [services/reconciliation/__init__.py](backend/styrmin_backend/services/reconciliation/__init__.py) | `apply_state` service function (`task_type`, `instance_id`, `started_by_step_id`) |
| [agent/tasks/service_aliases.py](backend/styrmin_backend/agent/tasks/service_aliases.py) | `apply_service_aliases_step` (the alias step of the instance operations and of a cross-target restore), `apply_service_aliases`, `with_current_peer_services`, `find_departing_namespaces`, `find_deleted_deployment_namespaces` |
| [agent/service/kubernetes/resources/builders/backup.py](backend/styrmin_backend/agent/service/kubernetes/resources/builders/backup.py) | `build_velero_restore`, `CROSS_TARGET_LABEL_SELECTOR` (no alias in a cross-target restore) |
| [workflows/templates/backup.py](backend/styrmin_backend/workflows/templates/backup.py) | `execute_backup_workflow`, `execute_restore_workflow` |
| [agent/handlers/velero_restore.py](backend/styrmin_backend/agent/handlers/velero_restore.py) | The `velero_restore` operation, with the alias step after the recovery of a cross-target restore |
| [agent/service/kubernetes/service_alias_rules.py](backend/styrmin_backend/agent/service/kubernetes/service_alias_rules.py) | Alias labels, `is_alias_of_deployment`, `teardown_deletes_aliases` |
| [workflows/catalogue.py](backend/styrmin_backend/workflows/catalogue.py) | Workflow registry |
| [workflows/templates/telemetry.py](backend/styrmin_backend/workflows/templates/telemetry.py) | `send_telemetry_report_flow`, the daily telemetry report |
| [workflows/models.py](backend/styrmin_backend/workflows/models.py) | `PrefectAction`, `WorkflowDefinition` |
| [workflows/manager.py](backend/styrmin_backend/workflows/manager.py) | `PrefectManager`, `cutover_user_work_pool` |
