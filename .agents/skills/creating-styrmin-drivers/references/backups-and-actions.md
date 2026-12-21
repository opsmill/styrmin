# Backups and actions

## Backup strategies

Each stateful component declares how Styrmin backs it up. Velero stores the result in the
environment's backup storage location.

| `kind` | What Styrmin does | What the driver must provide |
|---|---|---|
| `disk` | snapshots the named pod volumes | `volume: <pod-template volume name>` or `volumes: [...]` (the name under `volumes:` in the pod spec, not the PVC name). Without it the backup is empty and nothing reports it |
| `postgres` | runs `pg_dump` in the database container into `/backup`, then snapshots that volume | an `emptyDir` volume named `backup`, mounted at `/backup` in the database container; env `POSTGRES_USER`, `POSTGRES_DATABASE` and `POSTGRES_PASSWORD` (or `POSTGRES_PASSWORD_FILE`) in that container (Bitnami PostgreSQL sets them) |
| `mariadb` | `mariadb-dump` into `/backup` | the same `backup` volume at `/backup` |
| `mongodb` | `mongodump` into `/backup` | the same `backup` volume at `/backup` |
| `neo4j` | `neo4j-admin dump` into `/backup` | the same `backup` volume at `/backup` |
| `action` | runs a driver action | an action that does the backup |

Bitnami PostgreSQL subchart:

```yaml
postgresql:
  primary:
    extraVolumes:
      - name: backup
        emptyDir: {}
    extraVolumeMounts:
      - name: backup
        mountPath: /backup
```

Leave out `backup` for stateless components. A cache that the application can rebuild (Redis,
Valkey used as a cache) needs no backup. Mark single-primary data stores `singleton: true`.

## Lifecycle actions

Most drivers need none: the chart installs, upgrades and uninstalls the application, and many
applications migrate their database on start. Add an action only when Helm cannot express a step.

| Hook | Mode | Runs |
|---|---|---|
| `setup` | `pre` / `post` | before / after the first install |
| `upgrade` | `pre` / `post` | before / after the upgrade |
| `upgrade` | `core` | the upgrade itself: the hook can run steps before and after `upgrade_deployment_version`; Styrmin applies the target version after the hook when the hook did not |

```yaml
spec:
  actions:
    - name: upgrade
      hook: upgrade
      mode: core
      description: Stop the workers, upgrade, start the workers
      location: "actions.py::upgrade"
```

```python
# actions.py: each action is a plain function with no decorator
from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    start_components,
    stop_components,
    upgrade_deployment_version,
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Upgrading to {target_version}")
    await stop_components(components=["worker"])
    await upgrade_deployment_version(target_version=target_version)
    await execute_commands(component="server", commands=["my-app", "migrate"])
    await start_components(components=["worker"])
```

The Styrmin agent runs each action in a sandboxed Python interpreter, from the text of `actions.py`
that Styrmin stored when the driver was loaded. Editing `actions.py` changes nothing until the
driver is loaded again. The action has no access to the agent's files, environment or network: it
acts on the cluster only through the primitives, and only on its own deployment.

Hook signatures: a setup hook takes `(context: GlobalContext)`, an upgrade hook takes
`(context: GlobalContext, target_version: str)`. `async def` and `def` both work. `print` writes to
the hook step (the last 200 lines, at most 64 KiB, with credentials replaced by `<redacted>`).

Primitives (all `await`ed; none takes a context, a deployment, a namespace or an image):

| Primitive | Effect |
|---|---|
| `stop_components(components=[...])` | disables the components through a task, and waits up to 900 seconds |
| `start_components(components=[...])` | starts the components through a task, and waits up to 900 seconds |
| `upgrade_deployment_version(target_version=...)` | upgrade hooks only: applies the target version and waits until its release is ready; returns when it is already applied |
| `execute_commands(component=..., commands=[...], version="target")` | runs the commands in a Job built from the component's profile (image, env, envFrom, labels, service account, runtime class) of the selected version; returns the last 200 lines of output |
| `get_component_images(component=..., version="target")` | images of the component's containers, the component container first |
| `get_component_labels(component=..., version="target")` | pod template labels of the component |

`version` is `"target"` (the default, the version the hook installs or upgrades to) or
`"previous"` (the version that ran when the upgrade started; upgrade hooks only). In an upgrade
`core` hook, when the hook does not apply the target version, Styrmin applies it after the hook.

A failed primitive raises a built-in exception that the hook can catch: `ValueError` (invalid
argument, undeclared component, `previous` outside an upgrade), `LookupError`, `PermissionError`,
`RuntimeError` (a task or the Job failed) or `TimeoutError`.

What the load refuses, with `INCOMPATIBLE_DRIVER_ACTION`:

- an import of `prefect`, of any `styrmin_backend` module other than `styrmin_backend.actions`, a
  relative import, a module of the driver directory, a third-party module, and any standard
  module other than `asyncio`, `base64`, `binascii`, `bisect`, `collections`, `copy`, `csv`,
  `dataclasses`, `datetime`, `decimal`, `functools`, `hashlib`, `itertools`, `json`, `math`,
  `random`, `re`, `statistics`, `time` and `typing`;
- any decorator, on a function or a class (`@flow`, `@dataclass`);
- a call that fails the type check against the primitives: an unknown primitive, a wrong or
  missing argument, an unknown `version` value, an unknown context attribute.

The sandbox also does not run generators (`yield`) or subclasses of `Exception`.

Limits of one hook (agent chart values): 64 MiB of memory (`agent.actions.maxMemoryMb`), 30
seconds of interpreter time (`agent.actions.maxCpuSeconds`), 3600 seconds of wall-clock time
(`agent.actions.timeoutSeconds`); fixed: 60 seconds of sleep, 500 primitive calls.

Rules:

- Component names in the primitives must be declared in `spec.components`.
- Keep every action in `actions.py`.
- An action's `image:` has no effect. To run a command in an image, use `execute_commands` with a
  component.
- Do not print secrets. Styrmin redacts the credentials it knows, not values the action builds.
- Never change chart resources with `kubectl patch` in an action: the next Helm upgrade reverts it.

The full reference is the "Lifecycle actions" step of `docs/docs/drivers/creating-a-driver.md`; to
move a driver from the earlier Prefect format, see `docs/docs/drivers/migrating-driver-actions.md`.
