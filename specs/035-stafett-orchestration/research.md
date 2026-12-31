# Research and decision log: orchestration with Stafett

Each entry has the decision, the reason and what was refused. Decisions made during the implementation are at the end.

## D1. Start from pull request 661

**Decision**: merge the branch of [pull request 661](https://github.com/opsmill/styrmin/pull/661), then replace its runtime.
**Reason**: its handlers, Monty host, primitives, component profiles and tests do what the request asks for on the agent. Only the way in which work reaches the agent changes.
**Refused**: a new implementation from `develop`, which would repeat the Monty work.

## D2. One declaration of all tasks

**Decision**: `styrmin_backend/orchestration/tasks.py` declares each Stafett task. The server and the agent import the same file. The body of a task imports its code when it runs.
**Reason**: Stafett needs the declaration on both sides to check inputs and results. The late import keeps the database code out of the agent and avoids an import cycle between services and workflows.
**Refused**: one file for the server and one for the agent. The agent starts one server task from a hook, so the two files would import each other.

## D3. The server worker runs in the API server process

**Decision**: the FastAPI lifespan starts the Stafett server part and one worker with the queue `server`.
**Reason**: server workflows wait for the agent and write to the database. They use almost no CPU. A separate worker would keep the task worker Deployment that operators have to size and monitor.
**Cost**: a restart of the API server interrupts each workflow. See D4.
**Refused**: a separate worker Deployment. Stafett supports it, so an operator can get one later without a change of the tasks.

## D4. Workflows are executed again after an interruption

**Decision**: server tasks use `on_worker_lost="retry"`. Each one can start again from the beginning: agent work is a child run with a fixed key, so a second attempt receives the first child and its result.
**Exception**: an environment clone that has started to create deployments does not repeat this part. It records an error for each deployment that is missing and ends.
**Reason for the exception**: the creation of an environment and its deployments uses several transactions. To repeat it safely, Styrmin would have to search for each partial result.

## D5. Agent work is not repeated, except for Velero

**Decision**: `velero_backup` and `velero_restore` use `on_worker_lost="retry"` with a checkpoint. The other kinds use `fail`. In addition, the agent refuses a second attempt of the other kinds.
**Reason for the second rule**: Stafett repeats a child that failed with an error when its parent is executed again. This happens when the server stops between the failure of the child and the end of the parent. A driver hook must not run twice in that case.

## D6. Recovery is decided on the agent

**Decision**: the rules of `recovery.decide` run on the agent, from the checkpoint and the observed cluster state.
**Reason**: the rules are a function without access to the database. The request to the server had no other purpose.
**Refused**: `observeAgentOperation`.

## D7. The agent keeps three GraphQL requests

**Decision**: the agent reads its input, reads credentials and records steps with GraphQL. Each request contains the run and the attempt. The server calls `TaskApp.check_lease` and locks the run until the transaction ends.
**Reason**: Stafett saves inputs, results and logs as plain text. Instance contexts contain values that users supply, and credentials must not be saved.

## D8. A hook starts a server task

**Decision**: `stop_components`, `start_components` and `upgrade_deployment_version` start the server task `run_hook_primitive` as a child run and wait for its result. That task creates the Styrmin task and executes `apply_state` as its own child.
**Reason**: while a run waits for a child, it uses no worker slot. This removes the capacity rule, the polling and two GraphQL operations of pull request 661.
**Scope**: the deployment comes from the context of the run, which only the server can set. The step must belong to a task of that deployment.
**Refused**: permission for the agent to start `apply_state`. The agent could then name another deployment.

## D9. The scope of a run

**Decision**: the server derives the deployment of a run from its tree of runs, and the agent never sends it. The task, backup or restore is an input of the agent task.
**Reason**: Stafett gives the context of a parent to its children without a change. A child task of a hook has another task than its parent and the same deployment.

## D10. Records and runs are saved together

**Decision**: services pass their unit of work to `WorkflowStarter.start`. The run is then part of the same transaction.
**Reason**: with Prefect, a crash between the two writes left a task that nothing executed, or a flow that waited for its task.
**Exception**: backups, restores and clones are committed by their service before the run starts, because one request can create several. The existing code settles a record whose run does not start. A schedule, `repair_orphans`, fails a record that was committed and has no run after a crash.

## D11. One interface between services and Stafett

**Decision**: `WorkflowStarter.start(workflow, inputs, uow=…)`, with `Workflow` as an enumeration of the task names. Services receive it by dependency injection.
**Reason**: 59 test files replace the Prefect manager by injection. The same shape keeps these tests and their assertions. Stafett checks the inputs against the types of the task when the run is saved.
**Refused**: one typed method for each workflow. It gives better errors in the editor and requires a change of each test.

## D12. The final state of a task

**Decision**: a workflow writes the final state itself, in its last transaction. A trigger on `stafett.run.failed` and `stafett.run.cancelled` starts `settle_run`, which fails the record when the workflow could not.
**Reason**: Stafett saves the event in the same transaction as the state of the run, so no failure is missed.
**Removed**: the `callback` mutation, the Prefect automation for flow runs without a heartbeat, the sweeper and the search for idle holders.

## D13. The reservation table stays

**Decision**: `deploymentreservation` keeps its rules.
**Reason**: it gives an immediate `DEPLOYMENT_BUSY` error. The concurrency limit of Stafett would accept the request and make it wait.
**Change**: `settle_run` first cancels agent runs that are still open and waits until they stop. Then it releases the deployment.

## D14. Credentials

**Decision**: the server reads the keys of a storage location from its own row. The environment values of a job go to a new table, `jobenvironment`, until the job ends.
**Reason**: the storage location row already holds the keys. The Prefect Secret block was a second copy.
**Limit**: both are plain text in the database, as the keys were before. An encryption key for the database is separate work, because it applies to existing columns.
**Refused**: an encrypted table for job values only. The database would still hold the storage keys as plain text, and operators would have to manage a key.

## D15. Agent of another release

**Decision**: the name of the agent queue contains the protocol version, for example `agent-v2`.
**Reason**: an agent of another release asks for another queue and is refused before it receives work. The agent does not need a header on the Stafett requests.

## D16. Database

**Decision**: an Alembic revision creates the Stafett tables with `stafett.storage.upgrade`. The comparison of models and revisions ignores tables with the prefix `stafett_`.
**Reason**: Styrmin has one procedure for database changes. The revision of pull request 661 was never released, so it is replaced by one that contains only what remains.

## D17. Submodule

**Decision**: `vendor/stafett`, used by uv as a path dependency.
**Cost**: `opsmill/stafett` is private and `opsmill/styrmin` is public. Each checkout and each image build needs a token for Stafett.
**Refused**: a wheel in the repository, which contradicts the request, and a git dependency, which needs the same token and hides the source.

## D18. Changes to Stafett

Implemented on the branch `claude/styrmin-orchestration` of Stafett, with tests, documentation and two decision records:

- `RunContext.save_checkpoint` and `RunContext.checkpoint`, for D5.
- `TaskApp.check_lease`, for D7.
- `TaskApp.work`, a remote worker inside another program, because the agent also runs the Kubernetes operator.
- `start_within` for child runs, for the limit of 10 minutes without an agent.
- `stafett.storage.upgrade` for existing tables.

## D19. History of upgrades from Prefect

**Decision**: the Alembic revision fails each unfinished task, backup and restore, and does not contact Prefect.
**Reason**: the Prefect server is removed by the same Helm upgrade. No process can finish that work.

## Decisions made during the implementation

## D20. Stafett can start a child run inside the caller's transaction

**Decision**: `ctx.start(task, …, session=session)` was added to the Stafett branch. The child starts when the transaction commits. It works only for a worker that shares the process of the database, so the remote agent cannot use it.
**Reason**: `run_hook_primitive` writes the child task of Styrmin and starts its `apply_state` run. Without one transaction, a restart between the two writes could leave a task without a run.

## D21. A reservation counts the unfinished child runs

**Decision**: a deployment is released when its holder ended and no run below the holder's run is unfinished.
**Reason**: the agent can still write in the cluster for a few seconds after a cancellation. A new request must not start before the agent stops.
**Cost**: after a hook's child task fails, the deployment is released about 5 seconds later than the task ends.

## D22. The agent cannot start agent operations

**Decision**: the server refuses the lease check of an agent operation whose parent run was started by the agent.
**Reason**: the worker API of Stafett lets a worker start a child of any task that it can name. The agent needs this only for `run_hook_primitive`.

## D23. The revision only adds database objects

**Decision**: `task.run_id` is a new column. `task.prefect_flow_run_id` and `backupschedule.prefect_deployment_id` stay without use until the next release.
**Reason**: the server of the previous release answers requests while the new one starts, and it reads both columns ([ADR-091](../../dev/adr/0091-server-applies-migrations-at-start.md)).
**Refused**: a rename, which was implemented first and then replaced.

## D24. The `styrmin-actions` account stays

**Decision**: the account, `recordStep` and the `startedByStepId` arguments stay, although no process of Styrmin uses them.
**Reason**: their removal changes the public API and is not necessary to replace Prefect.

## D25. The benchmark of the agent is removed

**Decision**: `tasks/benchmarks/` and the Invoke task `benchmark-agent` are deleted.
**Reason**: they compared the agent of pull request 661 with a Prefect worker. Neither exists any more.

## D27. At most 8 creations and 8 upgrades are in progress at once

**Decision**: the tasks `create_instance` and `upgrade_instance` have a Stafett concurrency limit of 8 each, and the agent has one Monty process for each of these 16 operations.
**Reason**: an operation whose hook waits for a child task gives its slot back but keeps its Monty process. The pool had as many processes as the agent has slots. Other upgrades then took the free slots and waited for a process, so the child operation did not start and no upgrade ended. The E2E test with one slot found this.
**Cost**: the limit is a constant and applies to the installation. A larger `agent.maxConcurrentOperations` does not raise it.
**Refused**: a pool without a limit, because each interrupted hook uses memory. A slot that a waiting operation keeps, because child operations would then need slots of their own.

## D26. Repository rules that the change crossed

The user asked for complete decisions without questions. These changes are in the list "Ask first" of `AGENTS.md` and were made without a question: the database revision, the removal of GraphQL fields, the dependency on Stafett, the changes of the CI workflows, and the authentication of the agent on the worker API.
