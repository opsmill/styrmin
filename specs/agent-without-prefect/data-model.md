# Data model: Agent without Prefect

**Feature**: [spec.md](spec.md) · **Decisions**: [research.md](research.md)

All database changes ship in one Alembic revision ([ADR-001](../../dev/adr/0001-alembic-database-migrations.md)): two new tables and one new column. Data rows such as the `styrmin-agent` user are created by bootstrap code, not by the migration.

## New table `agentoperation` (model `AgentOperation`)

A durable record of work that the server delegates to an agent ([`CONTEXT.md`](../../CONTEXT.md), "Agent operation"). Users never see these records directly. They see the task, backup or restore and its steps.

| Column | Type | Rules |
| --- | --- | --- |
| `id` | UUID, primary key | Stays the same across resume attempts. |
| `kind` | enum `AgentOperationKind` | One of the kinds in [contracts/operation-kinds.md](contracts/operation-kinds.md). |
| `deployment_id` | UUID, FK `deployment.id`, nullable | Set for every kind that acts on a deployment; null only for `sync_bsl`. The server authorizes every primitive request against this value (FR-008). |
| `task_id` / `backup_id` / `restore_id` | UUID FKs, nullable | At most one is set (check constraint). The parent of the steps that the operation records. |
| `arguments` | JSON | Ids and non-sensitive values only, validated against the kind's Pydantic model on write. Never an instance context, custom resource body, hook source, parameter value or environment value (FR-017, critique E2). The agent fetches those with `agentOperationInput`. |
| `status` | enum `pending`, `running`, `succeeded`, `failed` | See the state transitions below. |
| `result` | JSON, nullable | Set exactly when `status` is `succeeded` (check constraint). Validated against the kind's result model. Stored as SQL NULL when absent. |
| `error_code` | string, nullable | Set exactly when `status` is `failed` (check constraint). Values include `AGENT_LOST`, `AGENT_UNAVAILABLE`, `PARENT_ENDED`, `RECOVERY_AMBIGUOUS`, `ACTION_LIMIT_EXCEEDED`, `ACTION_REFUSED`, `AGENT_CUTOVER`, `HANDLER_ERROR`, `INVALID_RESULT`. |
| `error` | text, nullable | Redacted message (FR-019). Only with `failed` (check constraint). |
| `recovery` | enum `fail`, `resume` | Fixed by `kind` at creation (research R5). |
| `checkpoint` | string, nullable | The last acknowledged stage, written ahead of the work (research R5). |
| `attempt` | integer, default 1 | Incremented on each resume. At most 3. |
| `counts_toward_capacity` | boolean | False when the parent task has `started_by_step_id` (research R6). |
| `lease_id` | UUID, nullable | Set on claim. Set exactly when `status` is `running` (check constraint): cleared on a terminal state or when a resumed operation returns to `pending`. |
| `lease_holder` | string, nullable | The agent pod name, for diagnostics only. |
| `lease_expires_at` | timestamptz, nullable | Set on claim and on renewal: `now() + 30 s`, using the database clock. Cleared on every other transition out of `running`, except one: an operation that was `running` when its parent ended keeps it after it fails with `PARENT_ENDED`, because the agent may still run it until then. The check constraint `ck_agentoperation_lease_expiry` refuses a kept value with any other error code. |
| `claim_deadline` | timestamptz | `created_at + 10 min`, and reset when an operation is resumed. A `pending` operation past it fails with `AGENT_UNAVAILABLE` (critique E4). |
| `created_at`, `claimed_at`, `finished_at`, `updated_at` | timestamptz | `created_at` and `claimed_at` give the operation start latency for research R14. |

Check constraints, so the database refuses a combination that the repository never writes:

| Constraint | Rule |
| --- | --- |
| `ck_agentoperation_at_most_one_parent` | At most one of `task_id`, `backup_id`, `restore_id`. |
| `ck_agentoperation_attempt_range` | `attempt` from 1 to 3. |
| `ck_agentoperation_lease_id` | `lease_id` is set when `running` and null otherwise. |
| `ck_agentoperation_lease_expiry` | `lease_expires_at` is set when `running`; null when `pending` or `succeeded`; null when `failed`, unless `error_code` is `PARENT_ENDED`. |
| `ck_agentoperation_finished_at` | `finished_at` is set when `succeeded` or `failed`, and null when `pending` or `running`. |
| `ck_agentoperation_error` | `error_code` is set when `failed`; `error_code` and `error` are null otherwise. |
| `ck_agentoperation_result` | `result` is set when `succeeded` and null otherwise. |

They are created by the same Alembic revision as the table (`0bb36c1b33f2`), which had not been released when they were added.

Indexes:

- `(status, counts_toward_capacity, created_at)`, used by the claim query.
- `(status, lease_expires_at)`, used by the sweeper.
- `(task_id)`, `(backup_id)` and `(restore_id)`.

### State transitions

```text
pending ──claim──▶ running ──complete(ok)──▶ succeeded
   ▲                  │
   │                  ├──complete(error)──▶ failed
   │                  │
   │                  └──lease expired (sweeper)──┬── recovery=fail ─────────────▶ failed (AGENT_LOST)
   │                                              ├── recovery=resume, attempt<3 ─▶ pending (attempt+1)
   └──────────────────────────────────────────────┘
                                                  └── recovery=resume, attempt=3 ─▶ failed (AGENT_LOST)

running ──observe → server decides "fail"──▶ failed (RECOVERY_AMBIGUOUS)

pending ──claim_deadline passed (sweeper)──▶ failed (AGENT_UNAVAILABLE)

pending | running ──parent task, backup or restore reached a terminal state──▶ failed (PARENT_ENDED)
```

- `succeeded` and `failed` are terminal. No transition leaves them.
- Every transition out of `running` clears `lease_id`, so a late request under the old lease is rejected (FR-018).
- The agent may still run an operation that failed with `PARENT_ENDED` while it was `running`, until its former `lease_expires_at`. The repository predicate `may_still_run` (`repository/agent_operation.py`) names that state together with `running`, and the deployment reservation is released only when no operation on the deployment matches it.
- When an operation reaches a terminal state, the server fails the steps it left open, using `fail_open_steps` for its parent, in the same unit of work.

## New table `deploymentreservation` (model `DeploymentReservation`)

Enforces one top-level state-changing operation per deployment (FR-022, research R4).

| Column | Type | Rules |
| --- | --- | --- |
| `deployment_id` | UUID, primary key, FK `deployment.id` ON DELETE CASCADE | The primary key is the lock. |
| `holder_kind` | enum `task`, `backup`, `restore` | |
| `holder_id` | UUID | The id of the task, backup or restore that holds the reservation. |
| `created_at` | timestamptz | |

Rules:

- **Acquiring.** The reservation is inserted in the same transaction that creates the holder. A duplicate key raises `DeploymentBusyError`, carrying `holder_kind`, `holder_id` and the holder's type of work. The transaction rolls back (FR-024).
- **Children.** A child task does not insert a reservation. A child task is one with `started_by_step_id` set, whose root task holds the reservation for the same deployment. `check_starting_step` already verifies that the step belongs to a task of the same deployment.
- **Releasing.** The reservation is released when the holder is terminal **and** none of the holder's agent operations is still `running` (critique E1). The release happens in the transaction that sets the terminal status, or later from the sweeper. Between those two points, a new request on the deployment gets `DEPLOYMENT_BUSY` naming the ended holder. An operation that is still running after `PARENT_ENDED` keeps the reservation until its lease expires, at most 40 s. Any other failure clears `lease_expires_at` and does not hold the reservation.
- **Deployment deletion.** Deleting a deployment holds the reservation until the delete task ends, and the cascade removes it after that.

## Changed table `applicationdriverversion`

| Column | Type | Rules |
| --- | --- | --- |
| `actions_source` | text, nullable | The text of `actions.py`, stored when the driver is loaded. Null when the driver declares no actions. The agent receives it inside the hook arguments of `create_instance` and `upgrade_instance` operations, so it needs no Git checkout (FR-020, FR-029). |

Existing driver versions keep a null `actions_source`. They cannot run actions until they are loaded again: the brief gives no backward compatibility for existing drivers, and old-format actions are rejected at load (FR-031).

## Existing records whose rules change

| Record | Change |
| --- | --- |
| `User` | A built-in row `styrmin-agent` is created at server startup with role `READ_ONLY` and password hash `"!"` (research R2). No schema change. |
| `Session` | Agent sessions are ordinary rows with a 365-day `expires_at`. They are refreshed, and stale ones deleted, at server startup from `STYRMIN_AGENT_TOKEN`. No schema change. |
| `Task` | No schema change. `prefect_flow_run_id` stays: it identifies the task-worker flow run, which remains on Prefect. |
| `Backup`, `Restore` | No schema change. The Velero objects get the labels `styrmin.io/backup-id` and `styrmin.io/restore-id`. |
| `Step` | No schema change. Agent-recorded steps arrive through `recordAgentOperationStep` instead of `recordStep`. |

## Cluster-side record: component profile (not in the database)

A Kubernetes Secret in the deployment namespace, created once and never updated (research R8).

| Field | Value |
| --- | --- |
| Name | `styrmin-profile-<instance_id>` |
| Labels | `app.kubernetes.io/managed-by=styrmin`, `styrmin.io/instance=<instance_id>`, `styrmin.io/component-profile=true` |
| Data key `profile.json` | `{"instance_id", "captured_at", "components": {<name>: {"image", "images": [...], "env": [...], "envFrom": [...], "labels": {...}, "serviceAccountName", "runtimeClassName"}}}`. `image` is the component container's image; `images` lists every container's image, the component container first, for `get_component_images`. |

Rules:

- `env` entries keep `valueFrom` as written in the workload. Secret values are never copied into the profile (FR-015).
- A component that the instance does not render has no entry. Selecting it fails with `ComponentNotInVersionError` (FR-014).
- The agent writes the profile with create-only semantics. If a profile already exists for the instance, the capture leaves it unchanged (FR-013).

## Domain and context models (no persistence)

| Model | Purpose |
| --- | --- |
| `AgentOperationKind` and one Pydantic `Arguments` / `Result` model per kind | Typed handler input and output. The server validates on write and the agent validates on claim ([contracts/operation-kinds.md](contracts/operation-kinds.md)). |
| `RecoveryObservation` | The facts that the agent reports for a resumed operation (research R5). |
| `RecoveryDecision` | `continue_from: str` or `fail: str`. Returned only by the server. |
| `UpgradeSelection` | The pair of instance ids (`previous`, `target`) fixed in an `upgrade_instance` operation's arguments. |
| `DeploymentBusyError`, `AgentLeaseInvalidError`, `AgentProtocolMismatchError`, `ComponentNotInVersionError`, `IncompatibleDriverActionError`, `RequiredSecretMissingError` | New `ServiceError` subclasses, each with an `error_code` (constitution §IV). |
