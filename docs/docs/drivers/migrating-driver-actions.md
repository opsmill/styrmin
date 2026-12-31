---
title: Migrate driver actions to the sandbox format
sidebar_position: 9
description: Rewrite a driver's actions.py from Prefect flows to plain functions that the Styrmin agent runs in its sandbox.
---

## Migrate driver actions to the sandbox format

The Styrmin agent no longer runs driver actions as Prefect flows. It runs each hook of a driver's
`actions.py` in a sandboxed Python interpreter inside the agent pod. The interpreter gives the
hook the primitives of `styrmin_backend.actions` and a set of standard modules, and nothing else.
The primitives act only on the deployment that the hook runs for, so they no longer take a
`context` argument, and `execute_commands` takes a component and a version instead of an image.

A driver whose `actions.py` still uses the earlier format does not load. The load fails with
`INCOMPATIBLE_DRIVER_ACTION`, and the message names the action, the file, the line and the reason,
and links to this page:

```text
Action 'upgrade, pre_setup, post_setup' at actions.py:9 is not supported: it imports prefect; driver actions no longer run on Prefect, so the action must import its primitives from styrmin_backend.actions. See https://docs.styrmin.app/docs/drivers/migrating-driver-actions
```

```text
Action 'upgrade' at actions.py:11 is not supported: upgrade has the decorator @flow; actions are plain functions without decorators. See https://docs.styrmin.app/docs/drivers/migrating-driver-actions
```

```text
Action 'upgrade' at actions.py:4 is not supported: the type check failed: No argument provided for required parameter `commands` of function `execute_commands` [missing-argument]. See https://docs.styrmin.app/docs/drivers/migrating-driver-actions
```

The load reports one refusal at a time. Fix it, run the load again, and repeat until the driver
loads. The server runs this check; `styrmin-driver check` does not check `actions.py` against the
sandbox format.

The bundled drivers under `driver/examples/` are already migrated. No conversion is offered for
other drivers: rewrite their `actions.py` with the steps below. Styrmin stores the text of
`actions.py` with each driver version when the driver is loaded, so a driver version loaded before
this change has no stored `actions.py` and its hooks fail with `ACTION_SOURCE_MISSING`. Load the
driver again after you migrate it.

### Hook functions

| Earlier format | Sandbox format |
| --- | --- |
| A function decorated with `@flow` from Prefect | A plain `async def` or `def`, with no decorator |
| `from prefect import flow, get_run_logger` | No Prefect import. Any import of `prefect` is refused |
| `logger = get_run_logger()` and `logger.info(...)` | `print(...)`. The printed text goes to the hook step |
| Setup hook: `(context: GlobalContext)` | Unchanged: `(context: GlobalContext)` |
| Upgrade hook: `(context: GlobalContext, target_version: str)` | Unchanged: `(context: GlobalContext, target_version: str)` |
| Can import modules from the driver directory, such as `helpers.py` | Imports only `styrmin_backend.actions` and the standard modules listed in [Create a driver](./creating-a-driver.md#what-an-action-can-import) |

Before:

```python
from styrmin_backend.actions import GlobalContext
from prefect import flow, get_run_logger


@flow
def pre_setup(context: GlobalContext):
    logger = get_run_logger()
    logger.info("Executing setup user actions before setup action...")
    logger.info(f"Context: {context}")
```

After:

```python
from styrmin_backend.actions import GlobalContext


def pre_setup(context: GlobalContext) -> None:
    print("Executing setup user actions before setup action...")
```

The hook receives the context as a read-only object. Attribute access works as before, for example
`context.instance.namespace`, but every value is in its JSON form: an id or a date is a string,
and an enum is its value. A change that the hook makes to the context has no effect on any
primitive.

### `stop_components` and `start_components`

The primitives no longer take `context`. They stop or start the named components of the hook's own
deployment, through a task that the hook step starts, and wait up to 900 seconds for that task.

Before:

```python
await stop_components(components=["server", "task-worker"], context=context)
await start_components(components=["server", "task-worker"], context=context)
```

After:

```python
await stop_components(components=["server", "task-worker"])
await start_components(components=["server", "task-worker"])
```

A component that the driver does not declare raises `ValueError`.

### `upgrade_deployment_version`

The primitive no longer takes `context`. `target_version` must equal the hook's own
`target_version`, and the primitive can be called only in an upgrade hook.

Before:

```python
await upgrade_deployment_version(target_version=target_version, context=context)
```

After:

```python
await upgrade_deployment_version(target_version=target_version)
```

When the driver declares an upgrade `core` hook, Styrmin no longer applies the target version
before the hooks run. Inside the `core` hook, `upgrade_deployment_version` is the call that moves
the deployment's workload to the target version, and it waits until the target release is ready.
When `stop_components` or `start_components` already applied the target version in the same hook,
it returns without a change. When the `core` hook does not apply the target version, Styrmin
applies it after the hook returns.

### `execute_commands`

The primitive no longer takes `image`, `context`, `env_from_component` or
`labels_from_component`. It takes the component whose image, environment and labels the Job uses,
the commands, and the version of that component: `"target"`, the default, or `"previous"`.

Earlier signature:

```python
await execute_commands(
    commands: list[str],
    image: str,
    context: GlobalContext,
    env_from_component: str | None = None,
    labels_from_component: str | None = None,
) -> None
```

New signature:

```python
await execute_commands(
    component: str,
    commands: list[str],
    version: Literal["previous", "target"] = "target",
) -> str
```

Before, an upgrade hook read the server's image, replaced its tag with the target version, and
passed the image:

```python
images = await get_component_images(component="server", context=context)
name = images[0].split("@", 1)[0]
repository, separator, tag = name.rpartition(":")
image_base = repository if separator and "/" not in tag else name

await execute_commands(
    ["sh", "-c", "infrahub db migrate"],
    image=f"{image_base}:{target_version}",
    context=context,
    env_from_component="server",
    labels_from_component="server",
)
```

After, the hook names the component and the version, and Styrmin takes the image, the `env` and
`envFrom` entries, the pod labels, the service account and the runtime class from the component
profile of that version:

```python
await execute_commands(
    component="server",
    version="target",
    commands=["sh", "-c", "infrahub db migrate"],
)
```

A command that must run with the version that was running when the upgrade started, for example
an export before the migration, selects `"previous"`:

```python
await execute_commands(
    component="server",
    version="previous",
    commands=["sh", "-c", "infrahub db export /backup/export.json"],
)
```

What changed:

- Styrmin resolves the image. The image of the `target` version already includes any image
  override that the user set on the component, so the hook no longer computes an image.
- `"previous"` is accepted only in an upgrade hook. In a setup hook it raises `ValueError`.
- `"target"` waits up to 10 minutes for the target version to be applied and for its component
  profile. When the target version is not applied by then, the call raises `TimeoutError` and the
  message says to call `upgrade_deployment_version` first.
- A component that the driver does not declare raises `ValueError`. A declared component that the
  selected version does not render raises `LookupError` (`COMPONENT_NOT_IN_VERSION`).
- Before it creates the Job, the call checks that every Secret and key that the component's
  environment references exists. A missing one raises `LookupError` (`REQUIRED_SECRET_MISSING`),
  which names the Secret and the key.
- The call returns the last 200 lines of the Job's output, and writes the output to the hook step.

The Job keeps its name, `<release reference>-job`, its label `styrmin.io/action-job=true`, and the
rule that the next call deletes an earlier Job once it has ended.

### `get_component_images`

The primitive no longer takes `context`. It takes a `version`, and reads the images from the
component profile of that version instead of the live workload.

Before:

```python
images = await get_component_images(component="server", context=context)
```

After:

```python
images = await get_component_images(component="server", version="target")
previous_images = await get_component_images(component="server", version="previous")
```

The first image is still the image of the component container. Most hooks that read images only
to pass one to `execute_commands` no longer need this call.

### `get_component_labels`

The primitive no longer takes `context`. It takes a `version`, and reads the pod template labels
from the component profile of that version.

Before:

```python
labels = await get_component_labels(component="server", context=context)
```

After:

```python
labels = await get_component_labels(component="server", version="target")
```

### A complete upgrade hook, before and after

The upgrade hook of the bundled Infrahub driver before the change:

```python
from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    get_component_images,
    start_components,
    stop_components,
    upgrade_deployment_version,
)
from prefect import flow, get_run_logger


@flow
async def upgrade(context: GlobalContext, target_version: str):
    logger = get_run_logger()
    logger.info("Executing upgrade user actions...")

    await stop_components(components=["server", "task-worker"], context=context)
    await upgrade_deployment_version(target_version=target_version, context=context)

    images = await get_component_images(component="server", context=context)
    name = images[0].split("@", 1)[0]
    repository, separator, tag = name.rpartition(":")
    image_base = repository if separator and "/" not in tag else name

    await execute_commands(
        ["sh", "-c", "infrahub upgrade --help && infrahub upgrade || (infrahub db migrate && infrahub db update-core-schema)"],
        image=f"{image_base}:{target_version}",
        context=context,
        env_from_component="server",
        labels_from_component="server",
    )
    await start_components(components=["server", "task-worker"], context=context)
```

After the change:

```python
from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    start_components,
    stop_components,
    upgrade_deployment_version,
)

UPGRADE_COMMAND = (
    "infrahub upgrade --help && infrahub upgrade"
    " || (infrahub db migrate && infrahub db update-core-schema)"
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Upgrading Infrahub to {target_version}")

    await stop_components(components=["server", "task-worker"])
    await upgrade_deployment_version(target_version=target_version)

    await execute_commands(
        component="server",
        version="target",
        commands=["sh", "-c", UPGRADE_COMMAND],
    )

    await start_components(components=["server", "task-worker"])
    print(f"Infrahub upgrade to {target_version} complete")
```

### Python features to replace

The sandbox runs a subset of Python. Replace these in `actions.py`:

- **Generators** (`yield`). Build and return a list instead. Generator expressions, such as
  `sum(x for x in values)`, work.
- **Subclasses of `Exception`**. Raise a built-in exception, such as `RuntimeError("...")`, and
  catch built-in types.
- **Decorators**, on functions and classes, including `@dataclass`. Use plain classes or
  dictionaries.
- **The modules `logging`, `shlex`, `string`, `textwrap`, `os`, `pathlib`, `sys`, `subprocess`
  and any third-party module**, such as `requests` or the Styrmin Python SDK. Use `print` instead of
  `logging`. Run a command in a Job with `execute_commands` instead of a subprocess.
- **Imports from the driver directory**, such as `import helpers`. Copy the code into `actions.py`.

See [Create a driver](./creating-a-driver.md#step-7-lifecycle-actions-only-when-you-need-them)
for the full rules, the limits of a hook and the errors a hook can fail with.
