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
| `prefect_flow_run_id` becomes `run_id` | The run that applies the task. A child task of a hook has the run of the hook primitive. |

## Backup schedule

`prefect_deployment_id` is removed. No code reads it.

## Job environment (new, `jobenvironment`)

| Field | Meaning |
|---|---|
| `task_id` | Primary key, refers to the task. Deleted with the task. |
| `env` | The environment entries of the job, as JSON. |

Created with the task, deleted when the task ends.

## Deployment reservation

As in pull request 661: `deployment_id` (primary key), `holder_kind`, `holder_id`, `created_at`.

A reservation is released when its holder has a final state and no agent run on the deployment executes.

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
