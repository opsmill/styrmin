# Implementation Plan: Orchestration with Stafett

**Branch**: `claude/loving-curie-fszmig` | **Date**: 2026-12-28 | **Spec**: [spec.md](spec.md)

## Summary

Styrmin declares its workflows and its agent work as Stafett tasks. The API server saves the runs in the Styrmin database and executes the workflows. The agent connects to the API server and executes the work on the cluster. Prefect is removed.

## Technical Context

- **Language**: Python 3.14, TypeScript 5.9
- **New dependency**: `stafett`, a submodule in `vendor/stafett`. It adds `cronsim`. Its other dependencies are already used by Styrmin.
- **Removed dependencies**: `prefect[github]`, `prefect-kubernetes`
- **Storage**: PostgreSQL in Helm, SQLite for local development. Tables of Stafett have the prefix `stafett_`.
- **Testing**: pytest unit, integration and functional tests; E2E tests with vCluster
- **Limits**: one server process with SQLite, several with PostgreSQL

## Constitution Check

| Principle | Result |
|---|---|
| Declarative reconciliation | No change. `apply_state` compares and applies the declared state. |
| Driver-based deployment | No change for driver authors. |
| Layered architecture | Section III names Prefect. The amendment names Stafett. |
| Typed errors | New errors are `ServiceError` classes. |
| E2E tests | The existing E2E tests cover each workflow. New tests stop the server and the agent. |
| Propagation tests | The GraphQL schema loses the operations of the lease runtime and `callback`. Tests cover the three requests that remain. |
| Documentation | Changed in the same branch. |

## Structure

```text
vendor/stafett/                         submodule
backend/styrmin_backend/
  orchestration/
    tasks.py                            all tasks, the two queues, the triggers
    scope.py                            context of a run and the parent record of agent work
    starter.py                          WorkflowStarter, used by the services
    server.py                           configuration, worker identity, schedules, lifespan
    dispatch.py                         run_agent_operation, called by the workflows
    settle.py                           settle_run, repair_orphans
    hooks.py                            run_hook_primitive
  workflows/                            apply_state, run_job, backup, restore, clone, cleanup, telemetry
  agent/runtime/                        worker of the agent and its OperationContext
  services/agent_operations/            input, credentials and steps of a run
```

## Order of work

1. Submodule, dependency and tables.
2. Tasks, starter and server part.
3. Workflows without Prefect decorators.
4. Agent runtime and hook primitives.
5. Settlement of failed runs, and the reservation.
6. Removal of Prefect: code, settings, Helm, Compose, images, CI.
7. Tests, then documentation.

## Complexity Tracking

| Item | Why it is needed | Simpler option that was refused |
|---|---|---|
| `settle_run` and its trigger | A run can fail without its own code, for example at its time limit | To end the task only in the workflow: a lost workflow would leave the deployment reserved |
| Three GraphQL requests of the agent beside the worker API | Credentials and contexts must not be saved in the runs | To pass them as inputs: Stafett saves inputs as plain text |
| Refusal of a second attempt on the agent | Stafett repeats failed children of a repeated parent | To rely on `on_worker_lost` only: a hook could run twice |
