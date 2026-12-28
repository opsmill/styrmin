# Design: agent without Prefect, driver actions run in Monty

**Status**: Draft for discussion. Nothing in this document is decided.
**Date**: 2026-12-20
**Scope**: the Styrmin agent and the server code that starts work on the agent. Prefect on the server side stays.

## Summary

The agent runs a Prefect worker next to the kopf operator and the status reporter. The worker
needs a connection to the Prefect server, starts one process in the agent pod for each flow run,
and runs each driver action as Python code with the agent's Kubernetes permissions and an API
token. Most of the agent's work is now declared in the `StyrminDeployment` custom resource and
reconciled by the operator, so the worker carries little logic of its own.

This design removes Prefect from the agent in two parts:

1. The server records each piece of agent work as an **agent operation** in the Styrmin database.
   The agent claims agent operations from the Styrmin API, runs them, and reports the result.
2. The agent runs each driver action in [Monty](https://pypi.org/project/pydantic-monty/), a
   Python interpreter that gives the action no access to files, the network, the environment or
   processes. The action can only call the action primitives that the agent provides.

Not decided yet:

- Whether a hook continues after an agent restart, or fails as it does today.
- How the agent authenticates when it claims agent operations.
- How a driver written for the current action format is refused or converted.
- Whether `execute_commands` restricts the image and the namespace of the Job it creates.
- The name "agent operation". It is new and is not in [`CONTEXT.md`](../../CONTEXT.md).

## What is in scope and what is not

In scope:

- The transport of work from the server to the agent.
- The six kinds of work that the agent runs today as Prefect flows.
- The format, delivery and execution of driver actions.

Not in scope:

- The Prefect server, the task-worker and the flows that run on `styrmin-work-pool`
  (`apply_state`, `run_job`, `execute_backup`, `execute_restore`,
  `execute_environment_clone`, the two daily flows). They stay.
- A port of the agent to Rust. This design keeps the agent in Python. It removes the one
  dependency that makes a port impossible today.
- Turning agent operations into custom resources that the operator reconciles. That is a
  possible later step.

## How the agent uses Prefect today

Sources: [`entrypoint/combined.py`](../../backend/styrmin_backend/entrypoint/combined.py),
[`workflows/catalogue.py`](../../backend/styrmin_backend/workflows/catalogue.py),
[`agent/tasks/orchestration.py`](../../backend/styrmin_backend/agent/tasks/orchestration.py),
[`agent/tasks/utils.py`](../../backend/styrmin_backend/agent/tasks/utils.py),
[`dev/knowledge/backend/orchestration-flows.md`](../../dev/knowledge/backend/orchestration-flows.md),
[`dev/knowledge/backend/hooks-and-actions.md`](../../dev/knowledge/backend/hooks-and-actions.md).

The agent runs a Prefect `ProcessWorker` that polls `user-work-pool`. It runs these flows:

| Flow | Started by | Work in the cluster |
|---|---|---|
| `create_instance_crd`, `update_instance_crd`, `upgrade_instance_crd` | `apply_state` on the task-worker | Writes the `StyrminDeployment` custom resource, applies the service aliases, runs the hooks before and after |
| Driver actions | The three flows above | Runs a function of the driver's `actions.py` |
| `run_job_command` | `run_job` on the task-worker | Runs one Kubernetes Job and records its output |
| `execute_velero_backup` | `execute_backup` on the task-worker | Creates a Velero Backup, polls it, records one step for each component |
| `execute_velero_restore` | `execute_restore` on the task-worker | Deletes the namespace, creates a Velero Restore, polls it, applies the custom resource again |
| `sync_bsl_create`, `sync_bsl_delete`, `sync_bsl_update_credentials` | GraphQL mutations | Writes the backup storage location and its Secret |

Four catalogue entries appear to have no caller on the live path. This needs a check before they
are deleted: `create_helm_release`, `update_helm_release`, `apply_utility_resources` and
`validate_kubernetes_connectivity`.

Other Prefect features that exist only because the agent runs Prefect:

- **Driver action registration.** At driver load the server registers each action as a Prefect
  deployment, with tags, a deployment name and pull steps. The agent clones the driver's git
  repository, or checks the files at a local path, before each action
  ([ADR-079](../../dev/adr/0079-driver-actions-import-only-from-their-driver-directory.md),
  [ADR-080](../../dev/adr/0080-action-deployments-keyed-by-driver-directory.md),
  [ADR-081](../../dev/adr/0081-local-driver-actions-check-their-files-at-the-driver-path.md)).
- **Secret blocks.** The driver git token, and the keys of a backup storage location
  ([ADR-074](../../dev/adr/0074-bsl-keys-passed-to-flows-in-prefect-secret-block.md)).
- **A Prefect Variable** named `velero-result-<flow run id>`, which returns the result of a
  Velero backup or restore from the agent to the server flow.
- **Job variables**, which set the action token, the task id and the step id in the
  environment of the flow run's process.
- **Flow run logs**, which the server reads to find the error of a driver action that crashed.

Steps do not depend on Prefect. Flows on the agent already record them through the `recordStep`
mutation ([ADR-060](../../dev/adr/0060-steps-and-derived-task-result.md)).

## Design part 1: agent operations

### One record for each piece of agent work

An agent operation is a row in the Styrmin database. The server creates it, and the agent runs
it. Proposed fields:

- `id`
- `kind`: one of the kinds listed in [Operation kinds](#operation-kinds-and-their-handlers)
- `payload`: JSON, the arguments of the handler
- `status`: `pending`, `running`, `succeeded` or `failed`
- `result`: JSON, set when the operation succeeds
- `error`: text, set when the operation fails
- `claimed_at` and `lease_expires_at`
- `task_id`, `backup_id` or `restore_id`: the parent of the steps that the operation records

The table needs an Alembic revision
([ADR-001](../../dev/adr/0001-alembic-database-migrations.md)).

### The server starts an agent operation and waits for it

Server code starts agent work in two ways today, and both have few call sites:

- `run_deployment_or_fail` and `arun_deployment`, called from `Remediation.apply`
  ([`services/reconciliation/remediation.py`](../../backend/styrmin_backend/services/reconciliation/remediation.py)),
  from `run_job`, and from the backup and restore flows
  ([`workflows/templates/backup.py`](../../backend/styrmin_backend/workflows/templates/backup.py)).
- `PrefectManager.run_action`, called from the three backup storage location mutations
  ([`api/schema/mutation.py`](../../backend/styrmin_backend/api/schema/mutation.py)).

Each call site changes to one service function that creates the agent operation and, where the
caller waits today, polls the row until its status is `succeeded` or `failed`. The server flows
around these calls do not change. The function raises on `failed` with the operation's `error`,
as `run_deployment_or_fail` raises today.

### The agent claims, runs and reports

The agent replaces the Prefect worker coroutine in `entrypoint/combined.py` with an operation
loop. The kopf operator and the status reporter stay in the same event loop
([ADR-002](../../dev/adr/0002-shared-async-event-loop-kopf-prefect.md) needs an update).

The loop uses three new GraphQL mutations:

- **Claim.** Returns the oldest `pending` operations, sets them to `running` and sets
  `lease_expires_at`. The claim must be safe when two agent replicas ask at once.
- **Renew.** Extends the lease of an operation the agent is running.
- **Complete.** Sets `succeeded` with a result, or `failed` with an error.

The agent runs each claimed operation as an asyncio task, with a limit on how many run at once.
Today each flow run is a separate process. A handler that blocks the event loop would stop the
operator and the status reporter, so handlers must stay asynchronous.

New mutations are a GraphQL schema change. They need the schema export, the SDK types and
propagation tests ([`dev/guides/graphql-propagation-tests.md`](../../dev/guides/graphql-propagation-tests.md)).

How the agent authenticates for these mutations is not decided. The status reporter in
[`agent/status/reporter.py`](../../backend/styrmin_backend/agent/status/reporter.py) sends no
`Authorization` header. How the server authorizes those calls today is not known and must be
checked, because the claim mutation returns payloads that contain secrets.

### An operation whose agent stopped

When the lease of a `running` operation expires, the server sets the operation to `failed` with
an error that says the agent stopped. The waiting server flow then fails its open steps, as it
does today for a crashed flow run (`fail_open_steps`). This replaces, for agent work, the Prefect
Automation that crashes the flow runs of a dead worker (#312). The Automation stays for the
flows on the task-worker.

### Operation kinds and their handlers

Each handler is the body of today's flow as a plain async function. The cluster logic does not
change.

| Kind | Replaces | Payload |
|---|---|---|
| `create_instance` | `create_instance_crd` | Instance with its context, setup hooks before and after |
| `update_instance` | `update_instance_crd` | Instance with its context |
| `upgrade_instance` | `upgrade_instance_crd` | Instance with its context, target version, upgrade hooks |
| `run_job_command` | `run_job_command` | Namespace, image, commands, environment, runtime class |
| `velero_backup` | `execute_velero_backup` | Velero Backup body, names, timeout |
| `velero_restore` | `execute_velero_restore` | Velero Restore body, names, counterpart custom resource body |
| `sync_bsl` | The three `sync_bsl_*` flows | Action (create, delete, update credentials), location, keys |

Changes that follow:

- The action token, the task id and the step id travel in the payload. `StepReporter.from_env`
  becomes a constructor that takes them from the operation.
- The keys of a backup storage location travel in the payload, and the Secret blocks of
  ADR-074 are removed. The payload is stored in the database, so the keys must be removed from
  the row when the operation ends, or stored encrypted. This is not decided.
- The result of a Velero backup or restore is the operation's `result`. The Prefect Variable is
  removed.
- `@flow` and `@task` decorators and `get_run_logger` are removed from the agent code,
  including [`actions/primitives.py`](../../backend/styrmin_backend/actions/primitives.py) and
  the resource builders.

## Design part 2: driver actions in Monty

### What changes for a driver author

A driver author keeps writing `actions.py` in Python and keeps declaring actions under
`spec.actions` in `driver.styrmin.yml`. Three things change:

- The action is a plain `async def` function. The `@flow` decorator and the `prefect` import are
  removed.
- The action writes messages with `print`, or with a log primitive, instead of the Prefect
  run logger.
- The action can import only the action primitives and the parts of the standard library that
  Monty provides. It cannot import a third-party package or a second module of the driver
  directory.

Example, the upgrade action of `driver/examples/slurpit`:

```python
from styrmin_backend.actions import start_components, stop_components, upgrade_deployment_version


async def upgrade(context, target_version: str):
    print("Starting Slurpit upgrade...")
    await stop_components(components=["portal", "warehouse", "scanner", "scraper"], context=context)
    await upgrade_deployment_version(target_version=target_version, context=context)
    await start_components(components=["portal", "warehouse", "scanner", "scraper"], context=context)
    print(f"Slurpit upgrade to {target_version} complete.")
```

This is a breaking change of the driver format. How a driver in the current format is refused or
converted is not decided. The five example drivers in `driver/examples/` use only primitive
calls, string methods and the logger.

### The server stores the action source and sends it to the agent

When a driver is loaded, the server already reads `actions.py` to compute the driver version's
provenance fingerprint
([ADR-053](../../dev/adr/0053-driver-version-provenance-fingerprint.md)). The server stores the
source text of `actions.py` with the driver version. This is a model change and needs an Alembic
revision.

When an instance operation has hooks, its payload carries the source text and the name of the
function for each hook. The agent runs what it receives.

This removes, for driver actions:

- the Prefect deployments, their tags and names, and the lookup by registration key;
- the `git_clone` pull step and the driver git token on the agent;
- the check of local driver files at the driver path on the agent (ADR-081);
- the failure "declared action without a registered flow", because no registration exists.

### The agent runs the action in a Monty session

- The agent keeps one pool of Monty workers (`AsyncMonty`). Each worker is a subprocess of the
  `monty` binary that the `pydantic-monty` package contains.
- For each hook the agent opens a session with resource limits (memory, run time between two
  primitive calls), loads the action source, and calls the hook's function with the context and,
  for an upgrade hook, the target version.
- The agent provides the action primitives as a module that the action imports. Monty accepts
  nested module names, so the import path `styrmin_backend.actions` can stay.
- Each primitive call pauses the action. The agent runs the primitive and resumes the action
  with the result or the exception.
- The agent sends the action's printed output to the hook step.
- An exception in the action, a limit that is exceeded, or a refused operation fails the hook
  step with Monty's error message.

### Action primitives become functions of the agent

The six primitives of `actions/primitives.py` keep their names and arguments:
`stop_components`, `start_components`, `execute_commands`, `get_component_images`,
`get_component_labels` and `upgrade_deployment_version`.

Two things change:

- **The action cannot read the action token.** Today the token is in the environment of the
  action's process (`STYRMIN_TOKEN`,
  [ADR-059](../../dev/adr/0059-driver-action-api-tokens.md)). With Monty the agent holds the
  token and uses it inside the primitives.
- **The agent binds the context.** The agent can pass the context of the hook to each primitive
  itself and ignore the `context` argument that the action sends. An action then cannot act on a
  deployment other than its own. Whether the `context` argument is kept in the signature for
  compatibility is not decided.

`execute_commands` still creates a Job with any image and any command in the deployment's
namespace. The sandbox limits an action to the primitives, so the limits of what an action can
do are the limits of this primitive. Whether it restricts the image is not decided.

### The server checks an action when the driver is loaded

Monty can type-check a source file against stubs of the modules the host provides. The server
can run this check at driver load with stubs of the primitives, and refuse a driver whose action
calls a primitive with wrong arguments or imports a module that is not available. This would
replace part of `UserActionsValidator`. It was not tested.

### A hook after an agent restart

Two options. The first is enough for a first delivery.

1. **The hook fails.** The lease expires, the operation fails and the hook step fails. This is
   today's behaviour for a crashed flow run.
2. **The hook continues.** Monty can save a paused action as bytes at each primitive call and
   load it in a new session. The agent would save the bytes with the operation, and a new agent
   process would load them and continue. Conditions:
   - Each primitive must be safe to run twice, because the call in progress at the restart runs
     again.
   - The saved bytes must be stored where a driver author cannot change them. Monty's
     documentation says to load only bytes from a trusted, compatible producer.
   - It is not known whether bytes saved by one Monty version load in another. An agent upgrade
     during a hook may have to fail the hook.

## Result of a trial with Monty

Run on 2026-12-20 with `pydantic-monty` 1.7.0 on Python 3.14, outside the repository, with
primitives replaced by stubs that record their calls.

- The upgrade action of `driver/examples/simple-app` ran with two edits: the `prefect` import
  and `@flow` removed, and `print` in place of the logger. The five primitive calls arrived in
  order with the expected arguments. The run took about 50 ms.
- The action, paused at `upgrade_deployment_version`, was saved (5,505 bytes) and loaded in a
  new session. It ran the four remaining calls and did not repeat `stop_components`.
- Monty refused: `open('/etc/passwd')`, `os.environ`, `os.listdir('/')`, and the imports of
  `socket`, `subprocess`, `urllib` and `httpx`.
- An endless loop stopped at a 2 second limit. An allocation of 1 GB stopped at a 32 MB limit.
- `eval` is available. It runs inside the sandbox.

Not tested:

- The other four example drivers.
- A context passed as a Pydantic model. The trial passed a dict.
- The type check at driver load.
- Whether the `pydantic-monty` package has a build for each platform of the agent image
  ([ADR-042](../../dev/adr/0042-multiarch-via-native-runner-matrix.md)).

## What is removed and what stays

Removed from the agent:

- The Prefect worker in `entrypoint/combined.py`, the `PREFECT_API_URL` setting and the
  `prefectApiUrl` and `workPool` values of `helm/agent`.
- The `prefect-worker` role binding in `helm/agent/templates/roles.yaml`, after a check that
  nothing else uses it.
- Every `prefect` import under `agent/`, `actions/` and `workflows/templates/bsl_sync.py`, and
  in the Velero flows of `workflows/templates/backup.py`.

Removed from the server:

- `user-work-pool`, the USER entries of the workflow catalogue, and the git and local driver
  workflow definitions in `workflows/models.py`.
- `register_user_action`, `get_user_action_deployment_id`,
  `user_action_clones_with_credentials` and `register_token` in `workflows/manager.py`, and
  `ensure_action_registrations`.
- `workflows/bsl_credentials.py` and `workflows/local_driver.py`.
- The reading of flow run logs in `agent/tasks/utils.py`.

Stays on the server:

- The Prefect server and its database, the task-worker and `styrmin-work-pool`.
- The flows `apply_state`, `run_job`, `execute_backup`, `execute_restore`,
  `execute_environment_clone`, `cleanup_expired_sessions` and `send_telemetry_report`.
- `Task.prefect_flow_run_id`, the state callbacks and the Automation for dead workers.

Decisions that this design would replace or change: ADR-002, ADR-006, ADR-059, ADR-074, ADR-079,
ADR-080 and ADR-081.

## Order of delivery

Each step can be released on its own.

1. **Agent operations for work without hooks.** `run_job_command`, `velero_backup`,
   `velero_restore` and `sync_bsl`. The Prefect worker still runs on the agent for the instance
   flows and the driver actions.
2. **Driver actions in Monty.** The new action format, the stored source, the Monty session and
   the primitives as agent functions. The instance flows still run in the Prefect worker and
   call Monty in place of `run_driver_action_or_fail`.
3. **Agent operations for the instance flows.** After this step no flow runs on the agent, and
   the Prefect worker, `user-work-pool` and the action registrations are removed.
4. **Hooks that continue after an agent restart**, if option 2 is chosen.

Not decided for the rollout:

- What happens to flow runs that are in progress on the agent when an install is upgraded.
- Whether a server and an agent of different versions must work together during an upgrade.

## Work that the repository rules require with each step

From [`AGENTS.md`](../../AGENTS.md):

- An Alembic revision for the agent operation table and for the stored action source.
- A propagation test for each new mutation, and the regenerated `schema.graphql` and SDK types.
- An E2E test for each user-visible flow. The existing E2E tests for deployment creation,
  upgrade, backup, restore and jobs cover the flows that move; each must pass on the new
  transport.
- Updated pages under `docs/` for the driver action format, and updated
  `dev/knowledge/agent/overview.md`, `dev/knowledge/backend/orchestration-flows.md`,
  `dev/knowledge/backend/hooks-and-actions.md` and `dev/knowledge/architecture.md`.
- New terms in `CONTEXT.md`, and an ADR for each decision listed above.
- A towncrier news fragment for each user-visible change.

## Risks

- **Monty is a dependency with a short history.** Version 1.7.0 is on PyPI, with pre-releases of
  1.8.0. The agent would pin the version. A change of behaviour between versions could break a
  driver action that worked before.
- **Monty runs a subset of Python.** An action that needs a feature or a library that Monty does
  not have cannot be written. The only way out is a new primitive.
- **One event loop.** Operation handlers share the event loop with the operator and the status
  reporter. A slow handler delays reconciliation and status reports.
- **Secrets in operation payloads.** Payloads carry the action token and storage keys, and are
  stored in the database and returned by the claim mutation.
- **The sandbox does not limit `execute_commands`.** An action can still run any image as a Job.

## Decisions needed

1. Does a hook fail or continue after an agent restart?
2. How does the agent authenticate for the claim, renew and complete mutations?
3. Is the current action format refused at driver load, converted, or supported for a period?
4. Does `execute_commands` restrict the image, and to what?
5. Are storage keys kept out of the operation payload, or removed from the row when the
   operation ends?
6. Is "agent operation" the name of the new record?
