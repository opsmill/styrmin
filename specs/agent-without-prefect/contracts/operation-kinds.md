# Contract: agent operation kinds

**Feature**: [spec.md](../spec.md) · **Decisions**: [research.md](../research.md) R1, R5, R8, R9

Each kind has a Pydantic `Arguments` model and a `Result` model, shared by the server and the agent. No arguments model has a credential field (FR-017). The server fills `arguments` when it creates the operation, and the agent validates it when it claims the operation.

## Kinds

| Kind | Replaces | Started by (server) | Waits | Recovery | Arguments (summary) | Result |
| --- | --- | --- | --- | --- | --- | --- |
| `create_instance` | `create_instance_crd` | `Remediation.apply` in `apply_state` | yes | fail | `instance` (domain `Instance`), `prehook` and `posthook` (each: `name`, `function`, `source`), `internal` | none |
| `update_instance` | `update_instance_crd` | `Remediation.apply` | yes | fail | `instance` | none |
| `upgrade_instance` | `upgrade_instance_crd` | `Remediation.apply` | yes | fail | `instance` (target), `previous_instance_id`, `target_version`, `prehook`, `corehook` and `posthook` (same shape as above) | none |
| `run_job_command` | `run_job_command` | `run_job` | yes | fail | `task_id`, `namespace`, `image`, `commands`, `env`, `runtime_class` | none |
| `velero_backup` | `execute_velero_backup` | `execute_backup` | yes | resume | `backup_id`, `crd_body`, `velero_backup_name`, `velero_namespace`, `timeout`, `components`, `bsl_id` | `volume_bytes`, `phase`, `failure_reason`, `expiration` |
| `velero_restore` | `execute_velero_restore` | `execute_restore` | yes | resume | `restore_id`, `crd_body`, `velero_restore_name`, `velero_namespace`, `target_namespace`, `timeout`, `restored_crd_name`, `counterpart_crd_body`, `in_place` | `phase`, `failure_reason`, `recovered`, `recovery_error`, `aliases_error` |
| `sync_bsl` | `sync_bsl_create`, `sync_bsl_delete`, `sync_bsl_update_credentials` | the three backup storage location mutations | no | fail | `action` (`create`, `delete` or `update_credentials`), `bsl_id`, `namespace`, `bucket`, `region`, `endpoint` | none |

Notes:

- Hook `source` is the driver version's `actions_source`, not a path. The agent runs `function` from it in Monty (FR-029, FR-030).
- The parent of the steps is taken from the row's `task_id`, `backup_id` or `restore_id`. The agent never chooses it.
- `run_job_command` names its Job `job-run-<task_id>`, labelled `styrmin.io/task-id`. A second run for the same task finds the Job and fails instead of creating another (FR-027).
- `sync_bsl` with action `create` creates the credentials Secret, or updates it if it exists, so a re-run after a partial failure converges.
- The result of a Velero operation is the operation's `result`. The Prefect Variable `velero-result-*` is removed.

## Checkpoints and recovery rules (resumable kinds)

The agent records each checkpoint with `recordAgentOperationCheckpoint` **before** it starts the work the checkpoint names, and records the following "done" checkpoint after it confirms the result. On resume, the agent calls `observeAgentOperation` before it does anything else, and follows the server's `RecoveryDecision`.

### `velero_backup`

Checkpoints: `backup_create_requested` → `backup_created` → `backup_terminal`.

| Last checkpoint | Observed facts | Decision |
| --- | --- | --- |
| none | Backup with label `styrmin.io/backup-id` absent | continue from `create` |
| none | Backup present | fail `RECOVERY_AMBIGUOUS` (created outside this operation) |
| `backup_create_requested` or `backup_created` | Backup present, phase not terminal | continue from `monitor` |
| `backup_create_requested` | Backup absent | continue from `create` (the create did not happen) |
| `backup_created` | Backup absent | fail `RECOVERY_AMBIGUOUS` |
| any | Backup present, phase terminal | continue from `collect_result` |

### `velero_restore`

Checkpoints: `namespace_delete_requested` → `namespace_deleted` → `restore_create_requested` → `restore_created` → `restore_terminal` → `finalize_requested` → `finalized`.

| Last checkpoint | Namespace | Restore (label `styrmin.io/restore-id`) | Decision |
| --- | --- | --- | --- |
| none | present, not terminating | absent | continue from `delete_namespace` |
| none | absent | absent | in-place: fail `RECOVERY_AMBIGUOUS`. Cross-target (`in_place=false`, namespace never created): continue from `create_restore` |
| `namespace_delete_requested` | terminating | absent | continue from `wait_namespace_gone` |
| `namespace_delete_requested` or `namespace_deleted` | absent | absent | continue from `create_restore`. The namespace is never deleted again (FR-027). |
| `namespace_delete_requested` or `namespace_deleted` | present, not terminating | absent | fail `RECOVERY_AMBIGUOUS` |
| `restore_create_requested` | any | absent | continue from `create_restore` |
| `restore_create_requested` or `restore_created` | any | present, not terminal | continue from `monitor` |
| `restore_created` | any | absent | fail `RECOVERY_AMBIGUOUS` |
| any | any | present, `Completed` | continue from `finalize` (repeatable re-apply, research R5) |
| any | any | present, terminal and not `Completed` | continue from `report_failure` |
| `finalized` | any | any | continue from `collect_result` |

After a `velero_restore` succeeds, the server-side `execute_restore` flow runs `adopt_restored_instance` for an in-place restore, as it does today (ADR-087).

## Hook execution inside `create_instance` and `upgrade_instance`

Order for `upgrade_instance` when `corehook` is set (research R8):

1. Ensure the profile of `previous_instance_id` exists, capturing it from the live workload if it is missing.
2. Step `UPGRADE_PRE_HOOK`, if set.
3. Step `UPGRADE_CORE_HOOK`. `upgrade_deployment_version`, or a child task, applies the target.
4. If the target has not been applied, write the target `StyrminDeployment` (step `STYRMIN_DEPLOYMENT_WRITE`).
5. Step `SERVICE_ALIASES`, when the target was written.
6. Step `UPGRADE_POST_HOOK`, if set.

When `corehook` is not set, the order is the current one: write, pre, aliases, post.

A hook that raises, is refused, or exceeds a Monty limit fails its step with the redacted reason, and the operation fails with `ACTION_REFUSED`, `ACTION_LIMIT_EXCEEDED` or `HANDLER_ERROR`. Jobs that the hook started are left in place.
