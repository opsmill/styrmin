# Research: Agent without Prefect

**Feature**: [spec.md](spec.md) · **Plan**: [plan.md](plan.md) · **Earlier draft**: [design.md](design.md)

This file records the planning decisions for the spec and the evidence behind them. Evidence comes from five research passes over the repository on 2026-12-20, and from a Monty trial run outside the repository on the same day. Line numbers refer to the code at commit `b4ef0028`.

## Findings that change the earlier draft

- **Agent flows start other agent flows.** `create_instance_crd` and `upgrade_instance_crd` start driver actions with `run_driver_action_or_fail` and wait for them (`agent/tasks/orchestration.py:938`, `:975`, `:1072`, `:1080`, `:1092`). The draft listed only server-side callers.
- **One upgrade holds three agent flow runs at once.** The upgrade flow waits for its hook. The hook's `stop_components` starts a child task, whose `update_instance_crd` also runs on the agent (`actions/primitives.py:75-112`, `services/primitives.py:100-237`). A concurrency limit below three would block an upgrade forever.
- **The target custom resource is written before the hooks.** `upgrade_instance_crd` writes the `StyrminDeployment` of the target instance before it runs the pre and core hooks (`orchestration.py:1033-1065`). A hook therefore cannot run a command against version A while A still runs.
- **No context holds component images.** `GlobalContext` has image overrides but no image list. `get_component_images` and `execute_commands` read images, `env`, `envFrom` and labels from the live Deployment or StatefulSet (`actions/primitives.py:227-340`, `agent/service/kubernetes/primitives.py:610-658`). When a command needs the image of version A after the workload has moved to B, no record of A's image exists.
- **No lock per deployment exists.** `apply_state` always creates a task (`services/reconciliation/__init__.py:70-133`). Backups and restores have guards that are not atomic (`services/backup/service.py:152`, `:369-403`).
- **`Mutation.callback` is called from the task-worker, not from the agent.** `orchestration_callback` is attached only to `apply_state` and `run_job`, which run on `styrmin-work-pool` (`orchestration.py:321-353`, `:450`).
- **A Prefect process worker gives each flow run the agent's whole environment** (`prefect/workers/process.py:95`). A token placed in the agent pod's environment would be readable by every driver action today.
- **A restore cannot be resumed safely from cluster state alone.** When the namespace is absent and no Velero Restore exists, the cluster does not show whether this restore deleted the namespace. Steps are written on a best-effort basis (`agent/steps/reporter.py:146-175`), so they cannot decide it either.
- **Velero objects carry no record-id label.** A user can name a backup (`createBackup(name:)`), so the Velero Backup name is not always derived from the backup id (`services/backup/service.py:179-183`, `agent/service/kubernetes/resources/builders/backup.py:40-64`). This differs from [ADR-073](../../dev/adr/0073-kubernetes-objects-named-and-found-by-record-id.md).
- **Unused code.** Nothing calls `create_helm_release`, `update_helm_release`, `apply_utility_resources`, `validate_kubernetes_connectivity`, the old `create_instance` / `update_instance` / `upgrade_instance` flows, `install_utility`, `update_utility` or the `get_context` task in `agent/tasks/shared.py`. No chart creates the `prefect-worker` service account that `helm/agent/templates/roles.yaml:251-264` binds.

---

## R1. Transport of work: agent operations pulled under a lease

**Decision**: The server stores each piece of agent work as a row of a new `agentoperation` table (see [data-model.md](data-model.md)). The agent claims rows through a new agent GraphQL API ([contracts/agent-api.graphql](contracts/agent-api.graphql)), renews a lease while it runs each one, and completes it with a result or an error. Server-side code that today calls `arun_deployment` or `run_deployment_or_fail` for agent work calls one service function, `run_agent_operation`. That function creates the row and, when the caller waits today, polls it until it reaches a terminal state. The server-side Prefect flows (`apply_state`, `run_job`, `execute_backup`, `execute_restore`, `execute_environment_clone`) keep their structure and their callbacks.

**Rationale**:

- Constitution §III (1.5.0) requires durable agent operations and a server that never calls the agent.
- The claim uses `SELECT … FOR UPDATE SKIP LOCKED`, so two agent replicas never claim the same row.
- A database row survives a restart of the server, the task-worker or the agent. A Prefect flow run on the agent did not survive the loss of the worker.

**Alternatives considered**:

- A custom resource per operation, reconciled by the operator. Rejected for this release: the server would then need write access to the cluster for every operation, and the operator would need the recovery rules. The draft also lists it as a possible later step.
- A second workflow engine. Out of scope in the brief.
- Server push over a long-lived connection. Rejected: the server must never call the agent.

## R2. Agent identity, provisioning, rotation and revocation

**Decision**:

- Add a built-in user `styrmin-agent`, on the pattern of `styrmin-actions` (`services/auth/bootstrap.py:31-136`). It has role `READ_ONLY` and the unusable password hash `"!"`. `login`, `createUser`, `resetUserPassword` and `changePassword` refuse it, as they refuse `styrmin-actions`.
- A new permission class `IsAgentServiceAccount` admits it to the agent API and to the status and context endpoints. Every other field keeps its existing role check, so the agent identity cannot change deployments, manage users or read administrative data. That is the least privilege of FR-006.
- The agent authenticates with a bearer token. The token is a `Session` row of `styrmin-agent`.
- **Provisioning.** The `styrmin` chart creates a Secret key `agent-token` with a random value on first install. It keeps the value on upgrade through Helm `lookup`, or uses `secrets.existingSecret`. Only the API server receives it, not the task-worker (critique E7). The server reads `STYRMIN_AGENT_TOKEN` at startup and ensures exactly one `styrmin-agent` session with that token's hash, with an expiry of 365 days. It refreshes the expiry at each start, as it does for `STYRMIN_ADMIN_PASSWORD`. The agent chart mounts the same key as a file, not as an environment variable.
- **Rotation.** Change the Secret value and restart the server and the agent. At startup the server deletes every `styrmin-agent` session whose hash differs from the configured token.
- **Revocation.** Rotate the Secret. Alternatively, deactivate the user: existing code deletes all of a deactivated user's sessions (`services/auth/users.py:393`).
- **A separate agent chart.** When the agent is installed with its own chart, `agent.token.existingSecret` and `agent.token.key` name the Secret.

**Rationale**:

- The bundled install needs no manual step, which keeps installation simple.
- No new role is needed. Roles are ordered, so an "agent" role would include all lower roles (`db/models.py:27-37`). The username-based permission class already used for `recordStep` gives least privilege.
- A mounted file is not inherited by the Monty worker processes. They start with an empty environment and cannot open files (trial, experiment 5).
- The 7-day idle limit is never reached, because the agent polls every few seconds.

**Alternatives considered**:

- An admin mutation and `styrminctl` command to create and revoke agent tokens. Deferred: they add GraphQL surface for a case that changing the Secret already covers.
- A token per cluster with a scope column on `Session`. Deferred: Styrmin supports one cluster (spec, Assumptions). ADR-059 already defers a scope column.
- Kubernetes service-account token review. Rejected: the server would then need permission to call the cluster's TokenReview API, and an agent on another cluster would need a reachable API server.

## R3. Leases and how fast a lost agent is detected

**Decision**:

- A claim sets `status=running`, a random `lease_id` and `lease_expires_at = now + 30 s`.
- The agent renews every 10 s. Every request made under an operation (renew, progress, step, child task, credentials, complete) must name the operation and its `lease_id`. Each is rejected with `AgentLeaseInvalidError` unless the lease matches and has not expired, and the operation is `running`.
- An expired lease authorizes nothing (FR-018).
- A sweeper runs every 10 s in each API server process, as a background task started at application startup. It handles operations whose lease has expired, using `SKIP LOCKED` so several replicas do not collide. For each, it applies the recovery rule of R5.
- **Detection time.** Worst case, the agent stops just after a renewal. The lease then expires 30 s later and the sweeper runs at most 10 s after that, so the status changes within 40 s. That meets SC-007, which allows 60 s.

**When the parent ends first** (critique E1): when a task, backup or restore reaches a terminal state, the server fails its non-terminal operations with `PARENT_ENDED` in the same transaction. Examples are a crashed task-worker flow and a server-side error after the operation started. The agent stops a handler as soon as any lease-scoped request returns `AGENT_LEASE_INVALID`.

**Operations that no agent claims** (critique E4): a `pending` operation that no agent claims within `claim_deadline` (10 min) fails with `AGENT_UNAVAILABLE`. That fails the task with a message that names the cause, for example no agent installed or a wrong token.

**Clock**: every lease time is computed with the database clock (critique E6).

**Waiter polling**: a waiting server flow polls its operation every 1 s for the first 30 s, then every 5 s (critique E9).

**Logs**: every claim, lease expiry, recovery decision and reservation conflict is logged as one structured line with the operation id, kind and deployment id. When no agent has claimed work for 5 minutes while operations are pending, the sweeper logs a warning (critique E11).

**Rationale**: The server, not the agent, decides recovery (constitution §III). Running the sweeper in the API process needs no new deployment. A Prefect schedule on the task-worker would add Prefect scheduling latency, and every task-worker would be idle-polling.

**Alternatives considered**:

- Expiring leases only when a waiting server flow polls. Rejected: backup storage location operations have no waiting flow.
- Kubernetes Lease objects. Rejected: the server would then need to read the cluster.

## R4. Concurrency: one top-level state-changing operation per deployment

**Decision**:

- A new table `deploymentreservation` has `deployment_id` as its primary key and holds the holder's kind (`task`, `backup` or `restore`) and the holder's id.
- A state-changing request inserts the reservation in the same transaction that creates its task, backup or restore. The primary key makes concurrent inserts safe, so exactly one wins (FR-022).
- The loser receives `DeploymentBusyError`. It is a `ServiceError` with `extensions.code = DEPLOYMENT_BUSY`, and carries the blocking holder's kind and id. Its transaction is rolled back, so nothing changes (FR-024).
- **Which requests reserve:** deployment create, update, upgrade, delete, `stopComponents` and `startComponents` when no `startedByStepId` is given, `runJob`, backup and restore.
- **Children do not reserve.** A child task is one that carries `started_by_step_id` pointing to a step of a task that holds the reservation for the same deployment. It runs under its parent's reservation, which keeps FR-023.
- **Release.** The reservation is released when the holder is terminal and none of its agent operations is still running (critique E1). That happens in the transaction that moves the holder to a terminal state, or later from the lease sweeper. A crash between the two writes therefore does not leave a deployment blocked, and an operation that has outlived its waiter cannot overlap a new top-level operation.
- **Environment operations.** Environment backup, environment restore and clone reserve each constituent deployment in turn. A busy constituent is recorded as a constituent error. Atomic reservation across deployments is out of scope (spec).
- **Read-only requests** such as status, steps, logs and listings never reserve.

**Rationale**: A database primary key is the smallest atomic mechanism, it survives restarts, and it needs no lock service.

**Alternatives considered**:

- A `busy_task_id` column on `Deployment`. Rejected: the holder can be a backup or a restore, and a column would mean editing the deployment row in every flow.
- PostgreSQL advisory locks. Rejected: they are tied to a connection, and the holder lives longer than any connection.

## R5. Recovery after a lost agent

**Decision**: Each operation kind has a fixed recovery class.

| Kind | Recovery class | On lease expiry |
| --- | --- | --- |
| `create_instance`, `upgrade_instance` (run hooks) | `fail` | The operation becomes `failed` with `AGENT_LOST`. The waiting server flow fails its open steps (`fail_open_steps`, as today), and the task fails. Completed steps, diagnostics and running Jobs are kept. Hooks are not replayed (FR-025). |
| `update_instance`, `run_job_command`, `sync_bsl` | `fail` | Same. The brief allows automatic resumption only for backups and restores. |
| `velero_backup`, `velero_restore` | `resume` | The operation goes back to `pending`, with `attempt + 1`, the same `id`, the same arguments and its last `checkpoint`. After 3 attempts it fails with `AGENT_LOST`. |

How a resumed operation continues (FR-026, FR-027):

1. The agent claims the operation and calls `observeAgentOperation` with the facts it reads from the cluster: whether the Velero object exists and its phase, whether the namespace exists and is terminating, and the restored `StyrminDeployment` status.
2. The server's recovery function decides the next stage from the checkpoint and those facts, and returns one of `continue_from <stage>` or `fail <reason>`. The recovery rules live on the server ([contracts/operation-kinds.md](contracts/operation-kinds.md)).
3. **Checkpoints are written ahead of the work.** Before each destructive or creating action, the agent records a checkpoint and waits for the server to acknowledge it. For example, it records `namespace_delete_requested` before it calls `delete_namespace`, and `restore_create_requested` before it creates the Velero Restore. After it confirms the result, it records `namespace_deleted` or `restore_created`. The case of "namespace absent, no Restore" is therefore unambiguous whenever a checkpoint says this restore asked for the deletion. When no such checkpoint exists, the case is ambiguous and the operation fails with manual recovery required.
4. Velero Backup and Restore objects get the labels `styrmin.io/backup-id` and `styrmin.io/restore-id`. Recovery finds them by label and checks that the name matches the stored name, which follows ADR-073.
5. Finalization is safe to repeat. It re-applies the restored resources (`operator/restore_recovery.py`) and then reports a result. The server-side flow then runs `adopt_restored_instance` for an in-place restore ([ADR-087](../../dev/adr/0087-restore-of-earlier-instance-backup-activates-that-instance.md)).

The interruption table of the spec maps to these rules as follows:

- **Backup running:** Backup object found, so continue monitoring it.
- **Namespace deleted before Restore creation:** checkpoint `namespace_delete_requested` or `namespace_deleted`, namespace absent and Restore absent, so continue at Restore creation. The namespace is never deleted again.
- **Namespace terminating:** wait for it to disappear.
- **Namespace active after `namespace_delete_requested`:** ambiguous, so fail.
- **Restore running:** monitor it.
- **Restore `Completed`:** continue at finalization.
- **Anything else:** fail with `RECOVERY_AMBIGUOUS`.

**Rationale**:

- The server decides; the agent observes and executes (brief, responsibility boundary).
- Checkpoints written ahead of the work close the one ambiguous restore stage without trusting best-effort steps.

**Alternatives considered**:

- Deriving the stage from cluster state alone. Rejected: the namespace-absent stage is ambiguous (see the findings above).
- Saved Monty sessions. Out of scope in the brief.

## R6. Agent execution slots and progress of child operations

**Decision**:

- The agent runs each claimed operation as an asyncio task. Its setting `agent.maxConcurrentOperations` (default 8) limits only **top-level** operations, which are rows with `counts_toward_capacity = true`.
- Rows created for a child task (a task with `started_by_step_id`) have `counts_toward_capacity = false`. The claim request always returns them, whatever the agent's free capacity.
- Child operations of the existing primitives (`stop_components`, `start_components`, `upgrade_deployment_version`) are `update_instance` operations. They run no driver action, so they need no Monty worker.
- The Monty pool size is `maxConcurrentOperations`, because only top-level operations run hooks.

**Rationale**: FR-023 and SC-009 require that upgrades waiting on children cannot block those children. Exempting children from the limit removes that wait by construction.

**Alternatives considered**: A separate pool for children with its own limit. Rejected: there would still be a level at which it fills up.

## R7. Running driver actions: Monty

**Decision**: Run actions with `pydantic-monty`, pinned to an exact version (1.7.0 at the time of the trial), in the agent. The trial results are in the Monty feasibility notes below.

- **Pool.** One `AsyncMonty` pool per agent process, with `max_processes = maxConcurrentOperations`. The interpreter runs in separate `monty` worker processes, so the event loop shared by kopf, the status reporter and the operation loop is not blocked. The trial measured a worst event-loop stall of 5.3 ms.
- **Limits per hook session:**

  | Limit | Value |
  | --- | --- |
  | `max_memory` | 64 MB |
  | `max_feed_duration_secs` | 30 s of interpreter time |
  | `max_total_sleep_secs` | 60 s |
  | `max_suspensions` | 500 primitive calls |
  | `request_timeout` on the pool | the hook's wall-clock limit: the agent setting `agent.actions.timeoutSeconds`, default 3600 s |

  A limit that is exceeded terminates the action and fails the hook step.
- **Host module.** The primitives are provided as `styrmin_backend.actions`, a nested `ExternalModule` that exports a `GlobalContext` name. `GlobalContext` is needed because annotations are evaluated at runtime.
- **Context.** The hook receives the context as a read-only object: a recursive `ClassInstance` wrapper over the `model_dump(mode="json")` form. Attribute access works, and the primitives ignore whatever the sandbox does with it (FR-008).
- **Output.** Printed output is collected with a byte limit of 64 KiB and written to the hook step after it is redacted.
- **Exceptions.** Primitive failures are raised in the sandbox as built-in types (`RuntimeError`, `ValueError`, `PermissionError`). Custom exception classes would arrive as plain `Exception`.
- **Load-time check.** When a driver is loaded, the server runs Monty's type check against the primitive stubs ([contracts/action-primitives.pyi](contracts/action-primitives.pyi)). It also runs an AST check that rejects any import of `prefect`, any decorator, and any import other than `styrmin_backend.actions` and the standard modules Monty provides (FR-031). A failure names the action, the file, the line and the reason.

**Rationale**: In the trial all five bundled actions ran with only the format changes. Every hostile probe was refused or stopped by a limit. Type checking caught wrong arguments, unknown primitives and unavailable imports. Wheels exist for linux/amd64 and linux/arm64 on CPython 3.14, which matches [ADR-042](../../dev/adr/0042-multiarch-via-native-runner-matrix.md).

**Risks recorded**:

- The project is 11 months old and has released 45 versions. The exact pin and the load-time type check limit the effect of a behaviour change.
- The worker processes run as the agent's user without a seccomp filter. Isolation depends on the interpreter, with the process boundary as a second layer. The agent pod gets a NetworkPolicy that allows egress only to the Styrmin API, DNS and the Kubernetes API.
- `eval` and `exec` exist, but run inside the same sandbox.
- Unsupported Python features are listed in the driver guide: generators, `Exception` subclasses, and the `logging`, `shlex`, `string` and `textwrap` modules.

**Fallback if Monty fails a later gate**: Run each action in CPython inside a short-lived Kubernetes Job. The Job has a service account with no permissions, a NetworkPolicy that allows only the Styrmin API, and a token for one operation. This is recorded here so that a review can choose it without re-planning. It is not built.

### Monty feasibility notes (trial, 2026-12-20, `pydantic-monty` 1.7.0, CPython 3.14.6)

| Area | Result |
| --- | --- |
| Five bundled actions, context as a dict | All ran with the expected primitive call sequence. `str.rpartition`, f-strings and tuple unpacking work. |
| Pydantic context passed directly | Refused (`MontyConversionError`). Passing `model_dump(mode="json")`, or a recursive `ClassInstance` wrapper, works. |
| Hostile probes | `os.environ`, `open`, `socket`, `subprocess`, `importlib`, `ctypes`, `__import__`, `__globals__`, `__subclasses__` and `__builtins__` were all refused. An endless loop, a 1 GB allocation, deep recursion and a long sleep were stopped by their limits. |
| Concurrency | 20 actions making 3 host calls of 0.5 s each took 1.52 s with 20 workers. The worst event-loop stall was 5.3 ms. |
| Type check | Caught a wrong argument type, a missing or unknown argument, an unknown primitive, `import requests` and an unknown context attribute, each with file and line. |
| Platforms | manylinux_2_28 and musllinux wheels for x86_64 and aarch64, cp311 to cp315. |
| Overhead | Load plus run in 0.44 ms on a warm worker. About 12.6 MB per worker after a run. |

## R8. Component execution against `previous` and `target`

**Decision**:

- **Component profile.** A component profile records, for one instance and one component, what a command needs to run as that component:
  - the resolved image, with overrides applied;
  - the container `env` entries, keeping `valueFrom` references as references;
  - the `envFrom` references;
  - the pod template labels;
  - the service account name and the runtime class.
- **Who captures it and when.** The agent captures the profile from the rendered workload, once, when the instance's release is ready. The operator handler that sees the `HelmRelease` become Ready for the instance's sequence triggers the capture.
- **Where it is stored.** In a Kubernetes Secret in the deployment namespace, named `styrmin-profile-<instance_id>` and labelled with the instance id ([ADR-073](../../dev/adr/0073-kubernetes-objects-named-and-found-by-record-id.md)). It is created once and never updated.
- **Profiles for existing deployments.** When an upgrade starts and the profile of the active instance is missing, the agent captures it from the live workload before it writes anything.
- **What the selectors mean:**
  - `execute_commands(component=…, version="previous")` uses the profile of the instance that was active when the upgrade started.
  - `version="target"` uses the profile of the instance being installed. In a setup hook, only `target` exists, and `previous` fails explicitly.
  - Both selections are fixed for the whole operation (FR-012, FR-013), because profiles are never updated.
- **Image resolution.** Styrmin resolves the image, not the action: the profile holds the image of the rendered workload, after Styrmin's post-render overrides (FR-011). The action passes no image. A request that names an image, or a component the driver does not declare, is refused (FR-009).
- **An absent component.** A component with no profile for the selected instance fails with `ComponentNotInVersionError`, which names the component and the version (FR-014).
- **Target not yet applied.** If `target` is selected before the target instance's release has been applied, the primitive waits up to 10 minutes for the profile. It then fails with a message to call `upgrade_deployment_version` first.
- **Two orders are valid** (critique E3). In the stop-then-upgrade order of the Infrahub driver, the child task of `stop_components` already applies the target, so `upgrade_deployment_version` finds it applied and returns. In the upgrade-then-stop order, `upgrade_deployment_version` applies it. Unit tests cover both.
- **Child-task wait.** `stop_components` and `start_components` wait up to 900 s for their child task, raised from 300 s (critique E5).
- **Secrets.** Secret references stay references, and the kubelet resolves their values when the Job pod starts (FR-015). Before creating the Job, the primitive checks that every referenced Secret and key exists. If one is missing, it fails the step and names the Secret and key, and it uses no earlier value (FR-016).
- **Upgrade ordering changes.** When a driver declares an upgrade core hook, the upgrade operation no longer writes the target `StyrminDeployment` before the hooks. The order becomes: pre hook, core hook, then write the target if the hook has not applied it, then service aliases, then the post hook.
  - Inside the core hook, `upgrade_deployment_version` applies the target instance. It is no longer a no-op.
  - A child task started by `stop_components` or `start_components` applies the deployment's desired state, which is already at the target version, as today.
  - Without a core hook, the order stays as today.
  - The comment at `orchestration.py:1032-1038` explains the current order. Its concern must be re-checked before the order changes (R15).
- **Finding of the re-check (T052, 2026-12-20).** The concern no longer holds, so the order can change.
  - The comment (commit `777e8c06a`, April 2026) says that a write of the target at the end of the upgrade would replace the later instances that the hook's child tasks write, because the upgrade's instance is older.
  - Since #386 (commits `54a670953` and `f09f7fc5b`, October 2026), `_apply_styrmin_deployment_crd` compares instance sequences. It leaves a `StyrminDeployment` that holds a higher sequence unchanged, records why on the step, and returns `written = False`, so the status reset and the service aliases of the older instance are skipped as well.
  - The child tasks of `stop_components` and `start_components` generate their instance from the deployment after the upgrade has set the target version, so their sequence is always higher than the upgrade's target instance.
  - Status reports for an instance other than the deployment's active instance are ignored by the server (`services/deployment_status.py`, stale-instance guard). The `Running` status of instance A, which stays on the resource while the pre and core hooks run, therefore cannot set the deployment `RUNNING`.
  - Test: `test_an_upgrade_written_after_its_hooks_keeps_the_hook_child_instance` in `backend/tests/unit/agent/test_styrmin_deployment_crd_write_order.py` writes a hook child's instance (sequence 8) and then the upgrade's target (sequence 7), and checks that sequence 8 is kept.
  - The comment in `upgrade_instance_crd` is replaced when the order changes (T061).

**Rationale**:

- The rendered workload is the only place the resolved image exists.
- Keeping profiles in the cluster, next to the workload they describe, stores no new copy of literal environment values in the Styrmin database (FR-017). Restores carry profiles with the namespace.
- The brief's example (prepare with A, stop, upgrade, migrate with B, start) is impossible today because the target is written first.

**Alternatives considered**:

- Rendering the Helm chart in Styrmin to compute images. Rejected: Flux renders charts, and duplicating that is out of scope.
- Storing profiles in the database. Rejected: literal environment values from values templates can hold passwords.
- Capturing `previous` at hook time from the live workload. Rejected: the workload may already have changed.

## R9. Credentials

**Decision**:

- **Agent operation records hold no credentials** (FR-017, critique E2). Arguments carry ids and non-sensitive values only. Instance contexts, custom resource bodies and hook source can hold parameter and environment values that users enter in plain text. The agent fetches them while it holds the lease through `agentOperationInput`, which the server builds from existing records and does not store.
- **`runJob` environment values** follow ADR-074. `run_job` stores them in a server-side Prefect Secret block `styrmin-job-<task_id>-env`. The agent gets them from `agentOperationCredentials`, and the block is deleted when the operation ends.
- **Backup storage location keys** stay where [ADR-074](../../dev/adr/0074-bsl-keys-passed-to-flows-in-prefect-secret-block.md) puts them, in the server-side Prefect Secret block. Server-side Prefect remains. The agent obtains them with `agentOperationCredentials(operationId, leaseId)`, which returns them only for a running `sync_bsl` operation whose lease is valid (FR-018). It refuses an unrelated, expired or completed operation.
- **The action token is no longer given to the agent.** Primitives run in the agent and call the agent API with the agent identity and the operation lease. The server then authorizes each request against the operation's deployment (FR-008). Server-side flows keep using `action_api_token()` for their own `recordStep` calls.
- **Driver repository credentials** stay on the server. Each action's source is stored with the driver version when the driver is loaded (`application_driver_version.actions_source`), so the agent never clones the driver repository (FR-020).
- **Redaction.** One redaction function covers every operation error, step output line and log record that the agent writes. It removes the known credential values of the running operation and the patterns that `redact_secrets` already covers (FR-019).

**Rationale**: This removes the Prefect Secret block from the agent path while keeping server-side Prefect, as the brief allows. A reference plus a lease-checked retrieval meets FR-017 and FR-018 together.

## R10. Driver format change and stored action source

**Decision**:

- **Hook functions.** Each is a plain `async def` (or `def`) in `actions.py` with the signature `(context)` for setup hooks and `(context, target_version: str)` for upgrade hooks. The functions have no decorators and no Prefect imports. Logging uses `print`.
- **Primitives no longer take `context`.**
- **New `execute_commands` signature**: `execute_commands(component: str, commands: list[str], version: Literal["previous", "target"] = "target")`. It takes no `image`, `env_from_component` or `labels_from_component`.
- **`get_component_images` and `get_component_labels`** take `component` and `version` and read the profile.
- **Storage.** `actions.py` is read when the driver is loaded, as it is today for the fingerprint ([ADR-053](../../dev/adr/0053-driver-version-provenance-fingerprint.md)). Its text is stored on the driver version, and the hook functions are found by `location`.
- **Removed.** The Prefect deployments for actions and `ensure_action_registrations`, together with [ADR-079](../../dev/adr/0079-driver-actions-import-only-from-their-driver-directory.md), [ADR-080](../../dev/adr/0080-action-deployments-keyed-by-driver-directory.md) and [ADR-081](../../dev/adr/0081-local-driver-actions-check-their-files-at-the-driver-path.md). The checks they made move to load time.
- **Old-format drivers.** A driver in the old format is rejected at load with `IncompatibleDriverActionError`, which names the action and the reason (FR-031). No conversion is offered.
- **Migration.** The five bundled drivers are migrated (FR-032), along with the test fixture drivers under `backend/tests/e2e/fixtures/drivers/` and `backend/tests/functional/fixtures/legacy_drivers/`.

## R11. Authentication of the existing unauthenticated entry points (issue #396)

**Decision**:

- `reportPodStatuses` and `reportDeploymentStatuses` require `IsAgentServiceAccount`.
- The status reporter stops using `Query.environments` and uses a new `agentDeployments` query, which returns only the id, the status and the active instance id of each deployment.
- `environments` is removed from the allow-list and requires `READ_ONLY`, like other queries.
- The REST route `GET /deployments/{id}/context` gets a dependency that resolves the bearer token. It returns 401 without one and 403 unless the caller is `styrmin-agent` or has at least `READ_WRITE`.
- `Mutation.callback` requires `IsActionsServiceAccount`. `orchestration_callback` on the task-worker wraps its post in `action_api_token()`.
- The allow-list ends with `login`, `logout`, `currentUser` and `ok`. `test_mutation_authz_coverage.py` is updated in the same change.

**Rationale**: SC-005 requires that every unauthenticated agent-facing request is rejected. The brief includes the agent-related work of #396.

## R12. Cutover and version skew

**Decision**:

- **Drain.** The upgrade instructions require that no task, backup or restore is running before the upgrade. `styrminctl` gains no new command: the existing task and backup listings show this.
- **Server startup.** On its first start after the upgrade, the server's Prefect initialization deletes the `user-work-pool` work pool, its deployments and the action deployments. It marks any server-side task still `RUNNING` whose flow waits on a `user-work-pool` run as `FAILED` with `AGENT_CUTOVER`.
- **Version skew.** Every agent request carries the header `X-Styrmin-Agent-Protocol: 1`. The server rejects a missing or different value with `AgentProtocolMismatchError` (HTTP 426), and the agent logs the error and does not claim work. An agent from before the cutover sends no token and no header, so it is rejected (SC-005). Its Prefect worker finds no work pool, so it runs nothing.
- The `styrmin` chart pins the bundled agent subchart to the same version, so a normal Helm upgrade moves both together.

**Rationale**: The brief allows no backward compatibility, but it requires that incompatible versions cannot operate together. A protocol header gives an explicit error instead of undefined behaviour.

## R13. Removal from the agent

Removed:

- `run_prefect_worker` in `entrypoint/combined.py`, `PREFECT_API_URL` and the `--work-pool` option.
- The `prefectApiUrl` and `workPool` values and the `prefect-worker` ClusterRoleBinding in `helm/agent`.
- Every `prefect` import under `agent/`, `actions/`, `operator/` (including the indirect import through `agent/service/kubernetes/resources/builders/application.py`), and in the agent-run parts of `workflows/templates/backup.py` and `workflows/templates/bsl_sync.py`.
- `workflows/bsl_credentials.py` loses its agent-side `load`.
- `workflows/local_driver.py`, and the USER work-pool entries of the catalogue.
- `register_user_action`, `get_user_action_deployment_id`, `user_action_clones_with_credentials` and `register_token` in `workflows/manager.py`.
- `_first_error_log` and the job-variable code in `agent/tasks/utils.py`.
- The unused code listed in the findings above.

Kept on the server: the Prefect server, the task-worker, `styrmin-work-pool`, the internal flows, `Task.prefect_flow_run_id`, the state callbacks and the Automation for dead workers (#312).

**SC-001 check.** An E2E fixture variant installs the agent with a NetworkPolicy that denies egress to the Prefect server, and runs the lifecycle suites.

## R14. Measurements before and after

**Decision**: A script `tasks/benchmarks/agent_baseline.py`, run through invoke, records three measurements before and after the change. They are recorded in `specs/agent-without-prefect/benchmarks.md`. No threshold gates the release (spec).

| Measurement | How it is taken |
| --- | --- |
| Agent memory | Container working-set bytes from the metrics API, idle and during one upgrade |
| Installation complexity | The number of chart values and Secrets an administrator must set for the agent |
| Operation start latency | The time from creating an operation (today, from `arun_deployment` until the flow run is RUNNING) until the agent starts it |

## R15. Test strategy

- **Unit tests** cover:
  - claim, renew and complete, including the lease rules and `SKIP LOCKED`;
  - the recovery function, one test per row of the spec's interruption table;
  - reservation races;
  - redaction;
  - the load-time action checks;
  - each primitive against the profile;
  - the Monty host, with real Monty and stub primitives.
- **Propagation tests** cover every new GraphQL field and argument ([`dev/guides/graphql-propagation-tests.md`](../../dev/guides/graphql-propagation-tests.md)).
- **E2E tests**, against real infrastructure:
  - **Existing suites, run on the new transport:** upgrade, backup, restore, environment backup and clone, task steps, local driver actions and image override.
  - **New tests** (file names as in [quickstart.md](quickstart.md)):
    - `test_agent_upgrade_previous_target.py`: Infrahub upgrade with `previous` and `target` (`shard_infrahub`).
    - `test_backup_upgrade_restore_isolation.py`: the combined journey with a second deployment (`shard_backup`).
    - `test_malicious_action_contained.py`: a fixture driver with hostile hooks (`shard_task_steps`).
    - `test_agent_replacement_recovery.py`: deletes the agent pod at each recovery stage (`shard_agent_recovery`, a new shard because it restarts the agent). It also kills the task-worker while an operation runs, and asserts that the reservation is kept until the operation stops (critique E10).
    - `test_agent_auth.py`: unauthenticated agent API requests are rejected (`api_only`, `shard_general`).
    - `test_concurrent_upgrades_full_capacity.py`: sets `maxConcurrentOperations=1` and runs two upgrades (`shard_apply`).
    - `test_agent_without_prefect_access.py`: NetworkPolicy denying Prefect (`shard_general`).
  - Reuse comes first. New assertions go into existing tests where those tests already deploy the needed stack ([`dev/guides/e2e-deployment-sharing.md`](../../dev/guides/e2e-deployment-sharing.md)).
  - The note at `orchestration.py:1032-1038` about the order of the target write is checked before the upgrade order changes (research R8).

## R16. Documentation and decision records

**ADRs**:

- New ADRs:
  - agent operations and leases;
  - the agent identity;
  - driver actions in Monty;
  - component profiles and `previous` / `target`;
  - the per-deployment reservation;
  - server-decided recovery with checkpoints written ahead of the work.
- Superseded: ADR-002, ADR-006, ADR-059, ADR-074 (amended: the keys stay in Prefect on the server and the agent no longer reads them), ADR-079, ADR-080 and ADR-081.

**Documentation updates**:

- `dev/knowledge/architecture.md`, `dev/knowledge/agent/overview.md`, `dev/knowledge/backend/orchestration-flows.md`, `dev/knowledge/backend/hooks-and-actions.md`.
- `driver/DRIVERS.md` and the driver authoring pages in `docs/`.
- The installation and upgrade pages in `docs/docs/installation/`.
- `docs/docs/beta-status.md`, to remove the #396 limitation.
- `dev/guides/users-and-groups.md`, to describe `styrmin-agent`.
- `CONTEXT.md`: remove "(planned)" from agent operation and lease, add component profile and deployment reservation, and correct the restore entry that ADR-087 made out of date.
- Towncrier fragments for the breaking driver format and the install change.
- A driver-author page, "Migrating driver actions", with a before-and-after example for each changed primitive. The load-time error links to it (critique P3).
- An operations page, "Recover after an interrupted hook or restore". It explains how to read the failed step, find a Job left running, and retry the upgrade or restore (critique P2).
- A rollback section in the upgrade page: restore the database backup taken before the upgrade, and reinstall the previous charts. The Alembic revision has a `downgrade` (critique P6).
- The `DEPLOYMENT_BUSY` message names the blocking work (kind, id and type of work). A frontend task checks that the upgrade, restore, stop, start and delete dialogs show the message, and changes them if not (critique P4).
- The spec records the network reach of action Jobs as a known limit (critique E8).
