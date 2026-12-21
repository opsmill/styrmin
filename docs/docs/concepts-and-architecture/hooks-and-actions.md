---
title: Lifecycle hooks and actions
sidebar_position: 7
description: How drivers encode "stop the workers, run the migration, restart, verify" as repeatable code.
---

## Lifecycle hooks and actions

Some applications need steps before or after the install: remove a
database flag before an upgrade, run a migration after the new version
starts, fill a cache, or test the new release.

A **lifecycle hook** is a point in the deployment lifecycle where Styrmin
runs Python code from the driver. This code is called an **action**. The
driver author writes the action once, and Styrmin runs it the same way on
every deployment.

### Hooks and modes

There are two hooks:

- **`setup`**: runs when a deployment is first created.
- **`upgrade`**: runs when a deployment moves to a new application
  version or driver version.

Each hook has three **modes** that set the order:

| Mode | When it runs | Typical use |
|------|--------------|-------------|
| `pre` | Before the main operation starts. | Stop dependent components, take a backup before the upgrade, validate input. |
| `core` | The hook's main operation, such as the Helm upgrade. | The main operation of the hook. |
| `post` | After the main operation succeeds. | Run migrations, restart workers, test the new version. |

The order across modes is fixed: `pre` finishes before `core` starts,
and `core` before `post`. The order within a mode is not defined. To run
two actions in a set order, put them in different modes.

### What an action looks like

A driver declares its actions in `driver.styrmin.yml`:

```yaml
spec:
  actions:
    - name: pre_setup
      hook: setup
      mode: pre
      location: "actions.py::pre_setup"
    - name: upgrade
      hook: upgrade
      mode: core
      location: "actions.py::upgrade"
      description: "Stop workers, run migration, restart, verify"
```

It implements them in `actions.py`, next to the driver specification:

```python
from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    start_components,
    stop_components,
    upgrade_deployment_version,
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    await stop_components(components=["task-worker"])
    await upgrade_deployment_version(target_version=target_version)
    await execute_commands(
        component="server",
        version="target",
        commands=["infrahub", "db", "migrate"],
    )
    await start_components(components=["task-worker"])
    print("Upgrade complete")
```

Note the following:

- The action is a plain Python function, with no decorator. The Styrmin
  agent runs it in a sandboxed Python interpreter in the agent pod, and
  passes it the deployment's context as a read-only object.
- It uses **built-in primitives** (`stop_components`, `start_components`,
  `upgrade_deployment_version`, `execute_commands`,
  `get_component_images`, `get_component_labels`) to act on the
  deployment. The primitives are the only way an action can act on the
  cluster, and they act only on the deployment that the hook runs for.
- Each step of the upgrade is a line of Python, in order. A procedure of
  five steps and a check is five calls and a check in the action.
- `print` writes to the hook step.

See [Create a driver](../drivers/creating-a-driver.md#step-7-lifecycle-actions-only-when-you-need-them)
for the format, the imports an action can use, the limits of a hook and
the errors it can fail with.

### What an action can reach

The sandbox gives an action no access to the agent's files, its
environment, its token or the network. An action can import only the
primitives and a set of standard modules. A hook stops when it exceeds
a limit of memory, interpreter time, wall-clock time, sleep time or
number of primitive calls.

The primitives call the Styrmin API as the agent, under the agent
operation that runs the hook. The server accepts such a request only
for the deployment of that operation, and only while the agent holds the
operation's lease. A primitive that names another deployment, or an
argument that it does not take, is refused with `PermissionError`.

The Job that `execute_commands` starts runs the component's image with
the component's environment, service account and labels, in the
deployment's namespace. It is not limited by the sandbox. Known limit:
the Job's pod can open network connections to the services of other
deployments of the cluster, because Styrmin applies no NetworkPolicy to
the Jobs of actions.

### Upgrade order and the `previous` and `target` versions

When a driver declares an upgrade `core` hook, Styrmin runs an upgrade
in this order:

1. the upgrade `pre` hook, when declared;
2. the upgrade `core` hook. Inside it, `upgrade_deployment_version`, or
   the task of `stop_components` or `start_components`, applies the
   target version in the cluster;
3. Styrmin applies the target version, when the `core` hook did not;
4. the service aliases of the target version;
5. the upgrade `post` hook, when declared.

Without a `core` hook, Styrmin applies the target version first, then
runs the `pre` hook, the service aliases and the `post` hook.

`execute_commands`, `get_component_images` and `get_component_labels`
take a `version`: `"target"` is the version the upgrade moves to, and
`"previous"` is the version that ran when the upgrade started. Each
reads a **component profile**: the image (with any image override
applied), `env`, `envFrom`, pod labels, service account and runtime
class of one component of one instance. The Styrmin agent captures a
profile once, when the instance's release is ready, and never changes
it. A hook can therefore run a command with the previous version before
the workload changes, and with the target version after it.

### Steps of a hook

Each mode of a hook that runs is one step of the deployment's task, shown
on the deployment page and by `styrminctl tasks get`:

- Create: "Run the setup pre-hook" and "Run the setup post-hook".
- Upgrade: "Run the upgrade pre-hook", "Run the upgrade hook" and "Run
  the upgrade post-hook".

A mode without an action records no step; the `core` mode of the upgrade
hook always runs. When an action fails, its step fails with the action's
error.

The hook step holds the end of what the action printed and of the
output of its commands: the last 200 lines, at most 64 KiB, with
credentials replaced by `<redacted>`. The deployment page shows it under
"Show output", with "Earlier output was cut" when Styrmin dropped the
start. Every signed-in user, including Read-only users, can read this
output, so do not print secrets in an action or in its commands.

Before `execute_commands` starts its own Job, it deletes the Job that an
earlier action of the same deployment left, after that Job has ended. The
hook step then shows a line that names the deleted Job. When that Job is
still running, the action fails, and its error says to wait for the Job
to end and request the change again.

When an action calls `stop_components`, `start_components` or
`upgrade_deployment_version`, Styrmin links the task that the call
creates to the hook step. The deployment page lists that task, with its
result, under the hook step, and the started task shows "Started by" with
the type of the task that started it. The result of the upgrade includes
the results of the tasks its hook started. `upgrade_deployment_version`
starts no task when the target version is already applied.

### One change at a time per deployment

A deployment runs one state-changing operation at a time: a create,
update, upgrade, delete, stop, start, run of a Job, backup or restore.
A second request while one runs is refused with `DEPLOYMENT_BUSY`, and
the message names the work in progress. The tasks that a hook starts
with `stop_components`, `start_components` or
`upgrade_deployment_version` run under the hook's own operation and are
not refused. Wait for the task to end, then request the change again.

### Reading a component's images

`get_component_images` returns the image of every regular container in
the component's profile (not the init containers), with the
**component container**'s image first when the driver declares one, and
the others in pod order. The profile holds the image of the rendered
workload, after Styrmin applies any [image override](./image-overrides.md),
so `execute_commands` runs the user's build without the action reading
the image.

### What you do and what the driver author does

| You (deploying applications) | The driver author |
|------------------------------|-------------------|
| Deploy and upgrade. | Wrote the actions once, so deploys and upgrades run the same way each time. |
| Read the task's steps when a step fails. | Chose the primitives and the mode of each action. |

### Next steps

- [**Reconciliation**](./reconciliation.md): when a hook runs.
- [**Backups and restores**](./backups-and-restores.md): another workflow
  that uses driver-defined actions for application-specific steps.
