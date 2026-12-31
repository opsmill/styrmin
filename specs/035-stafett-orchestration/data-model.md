# Data model

## Tables of Stafett

Created by `stafett.storage.upgrade`: `stafett_runs`, `stafett_attempts`, `stafett_logs`, `stafett_events`, `stafett_triggers`, `stafett_trigger_matches`, `stafett_schedules`, `stafett_workers`, `stafett_worker_tokens`, `stafett_meta` and the tables for concurrency. Styrmin does not write to them directly.

## Context of a run

| Field | Meaning |
|---|---|
| `deployment_id` | The deployment that the run changes. Children inherit it. |

The `resource` of the run is `deployment:<id>`.

## Task

| Change | Meaning |
|---|---|
| `run_id` (new) | The run that applies the task. |
| `prefect_flow_run_id` | Not used. It stays until the next release, because a revision only adds objects (D23). |

## Backup schedule

`prefect_deployment_id` is not used. It stays until the next release, for the same reason.

## Job environment (new, `jobenvironment`)

| Field | Meaning |
|---|---|
| `task_id` | Primary key, refers to the task. Deleted with the task. |
| `env` | The environment entries of the job, as JSON. |

Created with the task, deleted when the task ends.

## Deployment reservation

As in pull request 661: `deployment_id` (primary key), `holder_kind`, `holder_id`, `created_at`.

A reservation is released when its holder has a final state and every run below the holder's run has ended (D21).

## Driver version

`actions_source`, as in pull request 661: the text of `actions.py`.

## Not kept from pull request 661

`agentoperation` and its enumerations.

## States

| Run | Task |
|---|---|
| `pending` | `pending` |
| `running` | `running` |
| `succeeded` | `success` |
| `failed`, `cancelled` | `failed` |
