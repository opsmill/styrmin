# Hooks and User Actions

> The context models, the driver models and the driver checks moved to the SDK package
> `styrmin_sdk.driver_format` (`python_sdk/src/styrmin_sdk/driver_format/`,
> [ADR-089](../../adr/0089-driver-format-code-in-the-sdk.md)). Their old backend paths still
> import, through modules that re-export the SDK names. A path below that starts with
> `driver_format/` is in that package.

## Overview

Application drivers can define **user actions**: Python functions in the driver's `actions.py` that run driver-specific logic during deployment lifecycle events. Actions are organized into **hooks** with **modes** that determine when they run relative to the core operation. The agent runs each hook in the Monty interpreter, in a worker process of the agent, with the primitives of `styrmin_backend.actions` as the only host module ([ADR-093](../../adr/0093-driver-actions-run-in-monty-in-the-agent.md)).

```text
Driver directory (repository root, or a folder such as drivers/infrahub/)
├── driver.styrmin.yml       # Driver manifest (includes action declarations)
├── actions.py               # Action implementations (plain functions)
└── values.j2.yml            # Helm values template

                ┌──────────────────────┐
                │ driver.styrmin.yml   │ ── declares ──> Hook type + mode + location
                │   spec.actions:      │                 (inline in driver spec)
                └──────────┬───────────┘
                           │
                           v
                    ┌──────────────┐
                    │  actions.py  │ ── implements ──> async def / def functions,
                    └──────┬───────┘                   stored with the driver version
                           │
             ┌─────────────┼─────────────┐
             │             │             │
        ┌────▼───┐   ┌────▼────┐   ┌───▼────┐
        │  pre   │   │  core   │   │  post  │
        │  hook  │   │  hook   │   │  hook  │
        └────────┘   └─────────┘   └────────┘
```

## Action Definition Format

### Action declarations in driver.styrmin.yml

Actions are declared inline within the driver spec under `spec.actions`:

```yaml
---
apiVersion: "styrmin.io/v1"
kind: ApplicationDriver
metadata:
  name: infrahub
spec:
  version: "1"
  supported_versions: ">=1.5,<1.9"
  helm:
    main:
      location: oci://registry.opsmill.io/opsmill/chart/infrahub
      version: 4.16.3
  # ... components, services, etc. ...
  actions:
    - name: upgrade              # Unique action name
      hook: upgrade              # Hook type: "setup" or "upgrade"
      mode: core                 # Execution phase: "pre", "core", or "post"
      description: Upgrade Infrahub
      location: "actions.py::upgrade"   # file::function

    - name: post_setup
      hook: setup
      mode: post
      description: Initial Setup of Infrahub
      location: "actions.py::post_setup"
```

### actions.py

Each hook is a plain `async def` (or `def`) with no decorators. A setup hook takes `(context)`; an upgrade hook takes `(context, target_version: str)`. A hook writes to its hook step with `print`. It imports only `styrmin_backend.actions` and the standard modules that the sandbox provides (`asyncio`, `base64`, `binascii`, `bisect`, `collections`, `copy`, `csv`, `dataclasses`, `datetime`, `decimal`, `functools`, `hashlib`, `itertools`, `json`, `math`, `random`, `re`, `statistics`, `time`, `typing`).

```python
from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    start_components,
    stop_components,
    upgrade_deployment_version,
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Starting simple-app upgrade to {target_version}...")
    await stop_components(components=["server"])
    await upgrade_deployment_version(target_version=target_version)
    await execute_commands(
        component="server", version="target", commands=["simple-app-upgrade"]
    )
    await start_components(components=["server"])
```

The example is `driver/examples/simple-app/actions.py`. The user documentation of the format, the primitives and the limits is `docs/docs/drivers/creating-a-driver.md`, and the migration from the earlier Prefect format is `docs/docs/drivers/migrating-driver-actions.md`.

## Data Models

### HookKind Enum

Located in `driver_format/models/resources/actions.py`:

```python
class HookKind(str, Enum):
    SETUP = "setup"       # Instance creation lifecycle
    UPGRADE = "upgrade"   # Version upgrade lifecycle
```

### ActionDefinition Model

```python
class ActionDefinition(BaseModel):
    name: str
    location: str          # Pattern: "module.py::function_name"
    description: str
    hook: HookKind
    parameters: list[Parameter] = []
    mode: Literal["pre", "core", "post"]
    image: str | None = None   # Read and stored, used by no code (see dead-code.md)
```

Actions are embedded directly in the `Specification` model (`driver_format/models/resources/driver.py`) as an optional list:

```python
class Specification(BaseModel):
    # ... other fields ...
    actions: list[ActionDefinition] = []
```

### Database Model

Actions are persisted in the `action` table:

```python
class Action(StyrminModel, table=True):
    name: str
    description: str
    location: str
    image: str | None
    hook: str | None       # Stored as string value
    mode: str | None
    application_driver_version_id: UUID
```

The text of the driver's `actions.py` is stored on the driver version, in `ApplicationDriverVersion.actions_source`, when the driver is loaded. It is null when the driver declares no actions. A driver version loaded before that column existed gets it on its next load. The agent receives the text with `agentOperationInput`, so it never clones the driver repository and never reads the driver from its own file system.

## Validation

### UserActionsValidator (`driver_format/checks.py`)

Validates that all declared actions have corresponding function implementations:

1. Parses the driver's `actions.py` using Python AST
2. Extracts all top-level function definitions
3. For each action in `driver_spec.spec.actions`, verifies the function referenced in `location` exists
4. Functions must be at module root level (not nested)

### Load-time checks of the action format (`services/driver/action_checks.py`)

<!-- Extracted from specs/agent-without-prefect on 2026-12-21 -->

When a driver is loaded, `check_driver_actions` refuses an `actions.py` that the agent cannot run, before the driver version is stored (`services/driver/loaders.py`):

- **AST check.** It refuses a file that is not valid Python, any import of `prefect`, any relative import, any import from `styrmin_backend` other than `styrmin_backend.actions`, any other import outside the standard modules listed above, and any decorator on a function or class.
- **Type check.** It runs the module body once in Monty with type checking against the primitive stub `agent/actions/sandbox_actions.pyi`, which refuses unknown primitives, wrong arguments and unknown context attributes.

Each refusal raises `IncompatibleDriverActionError` (`INCOMPATIBLE_DRIVER_ACTION`), whose message names the action, the file, the line and the reason, and links to the migration page (`MIGRATION_URL`). A driver in the earlier Prefect format is refused this way; Styrmin offers no conversion.

## Hook Resolution

`services/driver/hooks.py` decides which hooks a change runs, for the create and upgrade remediations (spec 029 FR-005; specs/agent-without-prefect T062). It reads the driver version's `Action` rows and its stored `actions_source`:

| Function | Returns |
|----------|---------|
| `resolve_setup_hooks(driver_version, application_name, *, uow)` | `(pre, post)` for the `setup` hook; each is `None` when the driver version declares no action for it, otherwise a `HookCall(action_name, function)` |
| `resolve_upgrade_hooks(driver_version, application_name, *, uow)` | `None` when the driver version declares no `upgrade`/`core` action; otherwise `UpgradeHooks(core, pre, post)` of `HookCall` values |

`function` is the part of the action's `location` after `::`. The agent runs that function of the stored `actions.py` in Monty (`agent/actions/monty_host.py`).

The declared actions are read with `uow.actions.list_by_driver_version(driver_version_id)` in the caller's transaction. When a hook and mode has a declared action and the driver version has no stored `actions_source`, the functions raise `ActionSourceMissingError` (`services/driver/exceptions.py`, error code `ACTION_SOURCE_MISSING`) for the first such pair in the order `pre`, `post` for setup and `core`, `pre`, `post` for upgrade, so the error names the same hook step on every run. The error carries `hook` and `mode` as attributes and names:

- the driver name and the driver version label (`format_driver_version_label`, such as `1.0.0@a1b2c3d`);
- every declared action of the pair;
- the hook and the mode;
- the command that loads the driver again (`load_command_for`): `styrminctl drivers load-local-version <path>` for a local driver version, `styrminctl drivers load-version <repository> <branch>` for a git one, followed by `--driver-directory <driver directory>` when it has one. The repository URL is shown without its user info.

The message tells the operator to load the driver again, to request the change again, and to delete and create again a deployment whose creation failed.

Callers:

- `InstanceCreationStrategy.execute` (`services/reconciliation/remediation.py`) calls `resolve_setup_hooks` and builds `CreateInstanceArguments`.
- `InstanceUpdateStrategy._handle_upgrade` calls `resolve_upgrade_hooks` and builds `UpgradeInstanceArguments` (instance ids, target version and hook names only). `None` keeps the fall-back to `_handle_update`; `ActionSourceMissingError` propagates, so an upgrade whose target declares an `upgrade`/`core` action never falls back to an update.
- `update_deployment_version` no longer checks the upgrade actions before it writes: the check happens when the workflow plans the change.

`instantiate_application`, which had no caller other than its unit tests, was deleted with spec 029.

### Recording a hook that cannot run on the hook step

`apply_state_workflow` (`workflows/reconcile.py`) plans the remediation inside the `plan` step. When planning raises `ActionSourceMissingError`, the workflow ends the `plan` step without an error, opens the step of the error's hook and mode (`steps.hook_step(exc.hook, exc.mode)`, for example `hook:setup:pre`), ends it with `format_exception(exc)`, and re-raises. The run fails, and the workflow sets the task, the deployment and the instance to failed, as for any failed run. Any other exception still fails the `plan` step.

### Order of the upgrade steps on the agent

The `upgrade_instance` handler (`agent/handlers/upgrade_instance.py`) first makes sure the previous instance has a component profile, and captures it from the live workload when it has none. Then:

- with an `upgrade`/`core` hook: the pre hook, the core hook, the write of the target StyrminDeployment only when no call of the core hook applied the target already, the service aliases, the post hook;
- without one: the write, the pre hook, the service aliases, the post hook.

In an upgrade the database already holds the target version, so `upgrade_deployment_version` in a hook gets `started=false` from `startAgentChildTask` (`APPLY_TARGET_VERSION`) and the agent writes the target itself, unless a `stop_components` or `start_components` child task applied a later instance at the target version first. The `target` profile is the profile of the instance that the StyrminDeployment holds at the target version, fixed the first time a hook selects it. The consequences of this order for a failed core hook are in [orchestration-flows.md](orchestration-flows.md#upgrade-order).

## Execution

<!-- Extracted from specs/agent-without-prefect on 2026-12-21 -->

`run_hook_step` (`agent/handlers/hook_steps.py`) runs one hook mode as one hook step of the task (`hook:setup:pre`, `hook:setup:post`, `hook:upgrade:pre`, `hook:upgrade:core`, `hook:upgrade:post`). `MontyHost` (`agent/actions/monty_host.py`) runs the hook's function from the stored `actions.py`:

- **Pool.** One `AsyncMonty` pool per agent process, with `max_processes = 16`: `HOOK_OPERATIONS_AT_ONCE` (8) for each of `create_instance` and `upgrade_instance`. The interpreter runs in separate worker processes, so the agent's event loop is not blocked. The worker processes start with an empty environment and cannot open files.
- **Session limits per hook:**

  | Limit | Value |
  | --- | --- |
  | Memory (`max_memory`) | `agent.actions.maxMemoryMb`, default 64 MiB |
  | Interpreter time (`max_feed_duration_secs`) | `agent.actions.maxCpuSeconds`, default 30 s |
  | Total sleep (`max_total_sleep_secs`) | 60 s |
  | Primitive calls (`max_suspensions`) | 500 |
  | Wall-clock time of the hook (pool `request_timeout` and an `asyncio.timeout`) | `agent.actions.timeoutSeconds`, default 3600 s |

- **Context.** The hook receives the instance's `GlobalContext` as a read-only copy: a recursive wrapper over its JSON form. A change the hook makes stays in the sandbox, and no primitive reads it.
- **Output.** Printed output is kept up to 64 KiB (the last bytes), redacted and written to the hook step.
- **Errors.** A primitive's failure reaches the hook as a built-in exception (`ValueError`, `LookupError`, `PermissionError`, `RuntimeError`, `TimeoutError`) with a redacted message. The hook step and the operation fail with:
  - `ACTION_LIMIT_EXCEEDED` (`ActionLimitExceededError`) when the hook exceeds a limit;
  - `ACTION_REFUSED` (`ActionRefusedError`) when the sandbox refuses what the hook asks for (a module, a file, the environment, a name such as `__globals__`), or a primitive refuses its scope (`PermissionError`, for example the server's `DEPLOYMENT_SCOPE_VIOLATION`);
  - `HANDLER_ERROR` (`ActionFailedError`) for any other error, including a `ValueError` for an undeclared component;
  - the primitive's own code for `COMPONENT_NOT_IN_VERSION`, `REQUIRED_SECRET_MISSING` and `COMPONENT_PROFILE_NOT_READY`.

## Action Primitives

<!-- Extracted from specs/agent-without-prefect on 2026-12-21 -->

Located in `agent/actions/primitives.py`; the contract is the stub `agent/actions/sandbox_actions.pyi`. Every primitive acts on the deployment of the running operation only. None takes a context, an image, a namespace or a deployment.

| Primitive | Signature | Description |
|-----------|-----------|-------------|
| `stop_components` | `(components: list[str])` | Starts a child task that disables the components, and waits for it up to 900 s. During an upgrade the child task applies the deployment's desired state, which is already the target version |
| `start_components` | `(components: list[str])` | Starts a child task that enables the components, and waits for it up to 900 s |
| `upgrade_deployment_version` | `(target_version: str)` | Upgrade hooks only; `target_version` must equal the hook's. Applies the target instance in the cluster, through `APPLY_TARGET_VERSION`, unless a child task already applied it |
| `execute_commands` | `(component: str, commands: list[str], version: Literal["previous", "target"] = "target") -> str` | Runs the commands in a Job built from the component profile of the selected version. Returns the last 200 lines of output, and writes the output to the hook step, redacted |
| `get_component_images` | `(component: str, version = "target") -> list[str]` | Images of the component's containers in the selected version, the component container first |
| `get_component_labels` | `(component: str, version = "target") -> dict[str, str]` | Pod template labels of the component in the selected version |

Rules that every primitive applies:

- A component the driver does not declare raises `ValueError`, which names the declared components.
- `previous` exists only in an upgrade hook; elsewhere it raises `ValueError`. It selects the profile of the instance that was active when the upgrade started.
- `target` selects the profile of the instance that applied the target version in the cluster. When the target is not applied yet, the primitive waits up to 600 s for the StyrminDeployment to hold the target version and for its profile, then fails with `COMPONENT_PROFILE_NOT_READY` and a message to call `upgrade_deployment_version` first.
- A component that the selected instance does not render fails with `COMPONENT_NOT_IN_VERSION`, which names the component and the version.
- Both selections are fixed for the whole operation, because profiles are never updated.

### Component profiles

A component profile (`agent/profiles.py`) records, for one instance and one component, the resolved image (the images of all containers, the component container first), the container's `env` and `envFrom`, the pod template labels, the service account and the runtime class. The operator's HelmRelease handler (`capture_profile_on_ready` in `operator/handlers/helmrelease.py`) captures the profiles of an instance once its HelmRelease is Ready, from the rendered Deployment or StatefulSet, and stores them in the Secret `styrmin-profile-<instance_id>` of the deployment namespace, labelled `styrmin.io/instance`. The Secret is created once and never updated. Because the profile is read from the rendered workload, it includes Styrmin's post-render patches, such as an image override ([ADR-094](../../adr/0094-component-profiles-for-previous-and-target.md)).

`env` entries keep `valueFrom` as written in the workload, and `envFrom` keeps its references: no Secret value is copied into a profile. Before a Job is built from a profile, `check_secret_references` checks that every Secret and key that the profile references exists, and fails with `REQUIRED_SECRET_MISSING`, naming the Secret and key, when one is missing.

### How the primitives reach the server

The agent worker has no access to the database, so a primitive that changes the deployment asks the server to do it. The primitive starts the Stafett task `run_hook_primitive` (`orchestration/tasks.py`) as a child run of the agent operation, with the hook step and the kind of the primitive: `STOP_COMPONENTS`, `START_COMPONENTS` or `APPLY_TARGET_VERSION`. The agent then waits for the child run ([ADR-097](../../adr/0097-stafett-replaces-prefect.md)).

The server executes the child run in `orchestration/hooks.py::execute_hook_primitive`:

- It takes the deployment from the agent operation. The request carries no deployment, so a hook cannot act on another one.
- It refuses a step that is not a step of the operation's own task.
- It creates the child task with the hook step as its `started_by_step_id`, so the task that ran the hook lists the new task in `Task.startedTasks`, and the hook's task result includes the steps of the started task (see [ADR-060](../../adr/0060-steps-and-derived-task-result.md)).
- It starts `apply_state` for that child task as its own child run and waits for it.
- The id of the child task is derived from the id of the run. When the server restarts, the run executes again and waits for the task that it already created.

A child task runs under the deployment reservation of its parent. The agent executes the child's agent operation even when `agent.maxConcurrentOperations` operations are running, because an operation that waits for a child run frees its slot. Its hook keeps its interpreter process, so the pool must have a process for each unfinished hook operation. With a smaller pool, other operations would take the free slots and wait for a process, and the child operation could not start.

## The Job of `execute_commands`

`execute_commands` runs its commands as a Kubernetes Job (container `user-job`) through `run_job`
in `agent/service/kubernetes/primitives.py`. The Job is named `<release reference>-job`, in the
deployment's namespace, so every call on one deployment uses the same name. Its image, `env`,
`envFrom`, pod labels, service account and runtime class come from the selected profile. The Job has
no `ttlSecondsAfterFinished` and no owner, so it stays in the cluster after it ends, and an operator
can read it and its pod's output until the next call.

The Job is not covered by the agent's NetworkPolicy: it can reach the other deployments' services
in the cluster.

`execute_commands` gives the Job the labels `app.kubernetes.io/managed-by=styrmin` and
`styrmin.io/action-job=true` (`ACTION_JOB_LABEL`), and `backoffLimit: 0`: `run_job` reports the
first failed pod as the Job's failure, so the Job ends there instead of starting pods that nobody
waits for.

Before it creates the Job, `run_job` deletes the Job of that name that an earlier call left, once
that Job has ended (#372):

- It reads the Job. When the Job has no `styrmin.io/action-job=true` label and its only container
  is not `user-job` (the Jobs that Styrmin created before the label have only that container), it
  raises `JobNotFromActionError` and deletes nothing. When the Job has neither the `Complete` nor
  the `Failed` condition, it is still running, or can still start a pod, so `run_job` raises
  `JobStillRunningError` and deletes nothing: another change of the deployment may be running its
  action. Deleting a running Job would stop, for example, the migration Job of an upgrade that
  another upgrade request overlaps.
- It passes a line that names the Job and how it ended (`completed` or `failed`) to the
  `on_delete` callback. `execute_commands` writes that line to the output of the hook step,
  because the wait below can take up to 120 seconds. A failure of the new Job replaces that output with the Job's own output.
- It deletes the Job with the `Foreground` propagation policy and a `uid`
  precondition. Kubernetes removes the Job only after its pods, and the precondition keeps the
  delete from removing a Job that another writer created after the read.
- It reads the Job every second until the read answers 404 or finds a Job with another `uid`. When
  the Job is still there after 120 seconds (`JOB_DELETION_TIMEOUT_SECONDS`), it raises
  `JobNotDeletedError`, with the `kubectl` command that lists the Job's pods.
- It then creates the new Job. When the create answers 409, because a Job of the same name was
  created after the delete, it raises `JobAlreadyExistsError`. Before #372 the 409 raised
  `CustomResourceNotFound`, and every later call on the deployment failed until someone deleted
  the Job by hand.

While `run_job` waits for the new Job to end, a 404 on the status read means that something else
deleted the Job; `run_job` raises `JobDeletedError`.

Because the earlier Job's pods are gone before the new Job starts, the output reader below reads
only pods of the new Job.

## Command output of a failed Job

When the Job of `execute_commands` fails, `run_job` reads the end of the output before it raises
(`read_job_output_tail` in `agent/service/kubernetes/job_logs.py`):

- It lists the Job's pods by the label `batch.kubernetes.io/job-name`, then by the older label
  `job-name`, and reads a failed pod before a retry that has not ended, then the newest one.
- It asks the Kubernetes log API for the last 201 lines and at most 65,537 bytes, and keeps at
  most the last 200 lines and 64 KiB. Getting more than that means earlier output was cut, and
  `truncated` is set.
- It raises `JobFailedError(message, output=..., truncated=...)`, which replaced the
  `RuntimeError` that `run_job` raised before. When the output cannot be read (no pod, or a
  Kubernetes API error), `output` is `None` and the message ends with "The output could not be
  read: <reason>".

`execute_commands` catches `JobFailedError`, writes the output to the hook step, and raises a
`RuntimeError` with the error into the hook. The hook step then fails with the error unless the hook
catches it. When the Job succeeds, `execute_commands` reads the end of its output the same way,
writes it to the hook step and returns it to the hook. `run_kubernetes_job` (used by the
`run_job_command` operation) reads the output of the manifest's first container the same way, and
the handler records it on its `command` step.

The server stores the output on the step (`step.output`, `step.output_truncated`) and cuts it
again to the last 200 lines and 64 KiB. Every signed-in user can read it through `Step.output`,
`READ_ONLY` users included. The agent redacts the output before it sends it (`agent/redaction.py`):
the known credential values of the running operation and the forms that `redact` recognizes. A
secret printed in any other form is kept, so commands that actions run must not print secrets.

### Image overrides and the version change

The bundled drivers' `upgrade` actions select the image with `version="target"` or `"previous"` and
pass no image. The profile holds the image of the rendered workload, after Styrmin's post-render
patches, so an image override and the env vars of a component-container override that apply to
the selected instance are already in it ([ADR-058](../../adr/0058-image-overrides-and-component-container-guard.md),
[ADR-069](../../adr/0069-container-command-args-by-post-render.md)). The earlier code that rebuilt the image
tag from `get_component_images(...)[0]` and read overrides from the context with
`applicable_overrides` is no longer needed by the primitives. `command` and `args` overrides do not
reach action Jobs: the profile records the image and environment, not the command.

## Setup Hooks

The kopf operator creates the HelmRelease by reconciling the `StyrminDeployment` that the `create_instance` operation writes ([ADR-006](../../adr/0006-prefect-crd-intent-declaration.md) as amended by [ADR-097](../../adr/0097-stafett-replaces-prefect.md)). Driver pre and post hooks run in Monty.

### Remediation (`InstanceCreationStrategy`)

When a new deployment is created (no current instance):

1. Diff type: `InstanceCreation`
2. Strategy: `InstanceCreationStrategy`
3. Resolves the setup pre-hook and post-hook with `resolve_setup_hooks(...)`. A mode without a declared action gives `None`; a declared action on a driver version without a stored `actions.py` raises `ActionSourceMissingError` (see [Hook Resolution](#hook-resolution)).
4. Reads the parent deployment's `internal` flag (e.g. for the ingress controller).
5. Returns `Remediation(type=CREATE_INSTANCE, arguments=CreateInstanceArguments(instance_id, prehook, posthook, internal))`.

The `create_instance` handler then runs the pre hook, writes the StyrminDeployment, applies the service aliases and runs the post hook; see [orchestration-flows.md](orchestration-flows.md#agent-operation-create_instance).

## Upgrade Hooks

### Remediation (`InstanceUpdateStrategy`)

When an `InstanceUpdate` diff contains an `ApplicationVersionChange`, the strategy routes to upgrade:

1. Diff type: `InstanceUpdate` with `ApplicationVersionChange` entry
2. Strategy: `InstanceUpdateStrategy._handle_upgrade()`
3. Resolves the upgrade hooks of the NEW instance's driver version with `resolve_upgrade_hooks(...)`:
   - If the driver version declares no `upgrade`/`core` action → **falls back to regular update** (`update_instance`, no error)
   - If it declares one, `resolve_upgrade_hooks` resolves `core`, `pre` and `post`, and raises `ActionSourceMissingError` when the driver version has no stored `actions.py`; the strategy does not fall back to an update then
4. Returns `Remediation(type=UPGRADE_INSTANCE, arguments=UpgradeInstanceArguments(instance_id, previous_instance_id, target_version, prehook, corehook, posthook))`.

The `upgrade_instance` handler runs the hooks in the order of [Order of the upgrade steps on the agent](#order-of-the-upgrade-steps-on-the-agent).

## Key Files

| File | Purpose |
|------|---------|
| [driver_format/models/resources/actions.py](python_sdk/src/styrmin_sdk/driver_format/models/resources/actions.py) | `HookKind`, `ActionDefinition` |
| [driver_format/models/resources/driver.py](python_sdk/src/styrmin_sdk/driver_format/models/resources/driver.py) | `Specification` (embeds `actions: list[ActionDefinition]`) |
| [driver_format/checks.py](python_sdk/src/styrmin_sdk/driver_format/checks.py) | `UserActionsValidator` (AST validation) |
| [services/driver/action_checks.py](../../../backend/styrmin_backend/services/driver/action_checks.py) | `check_driver_actions`: the load-time AST and type checks, `MIGRATION_URL` |
| [services/driver/loaders.py](../../../backend/styrmin_backend/services/driver/loaders.py) | Reads `actions.py`, runs the checks, keeps the text as `actions_source` |
| [services/driver/hooks.py](../../../backend/styrmin_backend/services/driver/hooks.py) | `UpgradeHooks`, `resolve_setup_hooks`, `resolve_upgrade_hooks`, `load_command_for` |
| [services/driver/exceptions.py](../../../backend/styrmin_backend/services/driver/exceptions.py) | `ActionSourceMissingError` |
| [agent/actions/monty_host.py](../../../backend/styrmin_backend/agent/actions/monty_host.py) | `MontyHost`: pool, limits, host module, output, error codes |
| [agent/actions/primitives.py](../../../backend/styrmin_backend/agent/actions/primitives.py) | The primitives, `build_action_job` |
| [agent/actions/sandbox_actions.pyi](../../../backend/styrmin_backend/agent/actions/sandbox_actions.pyi) | Stub of `styrmin_backend.actions`, used by the type check |
| [agent/profiles.py](../../../backend/styrmin_backend/agent/profiles.py) | Component profiles: capture, read, `check_secret_references` |
| [agent/handlers/hook_steps.py](../../../backend/styrmin_backend/agent/handlers/hook_steps.py) | `run_hook_step`: one hook mode as one hook step |
| [agent/handlers/upgrade_instance.py](../../../backend/styrmin_backend/agent/handlers/upgrade_instance.py) | Upgrade order |
| [agent/service/kubernetes/primitives.py](backend/styrmin_backend/agent/service/kubernetes/primitives.py) | `run_job` and `run_kubernetes_job` raise `JobFailedError` with the end of the output |
| [agent/service/kubernetes/job_logs.py](backend/styrmin_backend/agent/service/kubernetes/job_logs.py) | `read_job_output_tail`: the end of a Job's output |
| [agent/redaction.py](../../../backend/styrmin_backend/agent/redaction.py) | `redact`: every error, step output and log line the agent writes |
| [driver/examples/simple-app/actions.py](driver/examples/simple-app/actions.py) | Reference `upgrade` action |
| [workflows/reconcile.py](../../../backend/styrmin_backend/workflows/reconcile.py) | `apply_state_workflow` records `ActionSourceMissingError` on the hook step |
| [services/reconciliation/remediation.py](backend/styrmin_backend/services/reconciliation/remediation.py) | `InstanceCreationStrategy`, `InstanceUpdateStrategy` |
