# Application Drivers

Application Drivers are versioned deployment specifications that define how applications should be deployed, configured, and managed on Kubernetes clusters through Styrmin.

## Overview

A driver provides Styrmin with all the information needed to:

- Deploy an application using Helm charts
- Generate dynamic configuration values using templates
- Define application components for lifecycle management
- Execute custom actions during setup and upgrade workflows

## File Structure

A driver is a directory containing the following files:

| File | Required | Description |
|------|----------|-------------|
| `driver.styrmin.yml` | **Yes** | Driver specification (includes action declarations) |
| `values.j2.yml` | No | Jinja2 template for Helm values |
| `actions.py` | No* | Python implementation of actions |

> \* Required if actions are declared in `driver.styrmin.yml`.

## Driver Specification (`driver.styrmin.yml`)

The specification file defines the driver metadata, supported versions, Helm chart location, component definitions, and action declarations — all in a single file.

### Schema

```yaml
apiVersion: "styrmin.io/v1"
kind: ApplicationDriver
metadata:
  name: <string>           # Unique driver name
spec:
  version: <string>        # Driver version
  supported_versions: <string>  # Semver specifier for supported app versions
  info:                    # Required block; every key is optional
    icon: <string>         # Absolute https URL of the logo image
    description: <string>  # Plain text that describes the application
    authors: [<string>]
    license: <string>
    links:                 # Links to the application's pages
      - link: <string>     # Label of the link
        url: <string>      # Absolute http or https URL
  helm:
    main:
      location: <string>   # OCI or HTTP URL to Helm chart
      version: <string>    # Helm chart version
  components:              # Optional component definitions
    <component-name>:
      container: <string>  # Optional component container: receives user env var, image, command and args overrides by post-render
      replicas: <integer>  # Optional driver default replica count, from 1 to 2147483647
      singleton: <boolean> # Optional, default false: the replica count is fixed at 1
      identifier:
        label:
          <key>: <value>   # Kubernetes label selector
      # Additional fields allowed (cpu, memory, etc.)
  parameters:              # Optional configurable parameters
    - name: <string>
      label: <string>
      kind: <string>       # string, integer, boolean, enum
      default: <any>
  services:                # Optional service definitions
    - name: <string>
      kind: <string>       # http, https, tcp, udp
      scope: <string>      # internal, or external: Styrmin builds the Ingress of the service
      port: <integer>
      component: <string>
  actions:                 # Optional action declarations
    - name: <string>       # Unique action name
      hook: <string>       # Lifecycle hook: "setup" or "upgrade"
      mode: <string>       # Execution phase: "pre", "core", or "post"
      description: <string>
      location: <string>   # Python function reference: "file.py::function"
      parameters: []       # Optional parameters
      image: <string>      # Optional container image; no effect today (see "Actions")
```

### Required Fields

| Field | Description |
|-------|-------------|
| `apiVersion` | Must be `styrmin.io/v1` |
| `kind` | Must be `ApplicationDriver` |
| `metadata.name` | Unique identifier for the driver |
| `spec.version` | Version string for this driver |
| `spec.supported_versions` | Semver specifier (e.g., `>=1.1.5,<=1.2.0`) |
| `spec.info` | Block that describes the application. It can be empty (`info: {}`); every key in it is optional |
| `spec.helm.main.location` | Helm chart location (OCI or HTTP URL) |
| `spec.helm.main.version` | Helm chart version |

### Example

```yaml
---
apiVersion: "styrmin.io/v1"
kind: ApplicationDriver
metadata:
  name: infrahub
spec:
  version: "1"
  supported_versions: ">=1.5,<1.9"
  info:
    icon: https://docs.infrahub.app/img/infrahub-logo.svg
    description: Next generation source of truth for infrastructure management
    authors: [fatih]
    license: Apache-2.0
    links:
      - link: Homepage
        url: 'https://www.opsmill.com/'
      - link: Documentation
        url: 'https://docs.infrahub.app'
      - link: Github
        url: 'https://github.com/opsmill/infrahub'
  helm:
    main:
      location: oci://registry.opsmill.io/opsmill/chart/infrahub
      version: 4.16.3
  components:
    server:
      cpu: 4
      identifier:
        label:
          service: infrahub-server
    task-worker:
      identifier:
        label:
          service: infrahub-task-worker
    database:
      identifier:
        label:
          infrahub/service: database
    cache:
      identifier:
        label:
          infrahub/service: cache
    message-queue:
      identifier:
        label:
          infrahub/service: message-queue
    task-manager:
      identifier:
        label:
          app.kubernetes.io/name: prefect-server
  services:
    - name: infrahub
      kind: http
      scope: internal
      port: 8000
      component: server
    - name: task-manager
      kind: http
      scope: external      # Styrmin builds its Ingress; the chart's Prefect Ingress is off
      port: 4200
      component: task-manager
  actions:
    - name: upgrade
      hook: upgrade
      mode: core
      description: Upgrade Infrahub
      location: "actions.py::upgrade"

    - name: pre_setup
      hook: setup
      mode: pre
      description: Initial Setup of Infrahub
      location: "actions.py::pre_setup"

    - name: post_setup
      hook: setup
      mode: post
      description: Initial Setup of Infrahub
      location: "actions.py::post_setup"
```

### Info Block: Logo, Description and Links

The `spec.info` block describes the application that the driver deploys. Styrmin stores `icon`, `description` and `links` on each driver version. The table lists which driver version each place on the driver pages takes the values from.

| Key | Accepted format | Where users view it |
|-----|-----------------|---------------------|
| `icon` | Absolute `https` URL of an image, without a username or password | Driver list page: the driver header in the "Group by application" view (latest driver version), and each row in the "Flat list" view (the driver version of the row). Driver detail page: next to the driver name (selected driver version). |
| `description` | Plain text | Driver list page: under the driver name in the "Group by application" view, cut to one line, with a "Show more" button when it is longer (latest driver version). Driver detail page: above the tabs, with its line breaks, cut to three lines with a "Show more" button when it is longer (selected driver version). The driver list filter matches it. |
| `links` | List of entries with exactly two keys: `link` (the label) and `url` (an absolute `http` or `https` URL, without a username or password) | Driver detail page: the "Links" section of the Overview tab, in file order, with the host name of each URL (selected driver version). Each link opens in a new browser tab. |
| `authors` | List of strings | Not shown |
| `license` | String | Not shown |

An empty `description` or an empty `links` list counts as not set.

The logo image:

- Styrmin does not download the image. The browser of each person who opens the driver pages loads it from the `icon` URL, so the URL must be reachable from those browsers. In an installation without internet access, host the image on an internal server or leave `icon` out.
- The browser does not send the address of the Styrmin page to the image host, but the host receives a request with the IP address of each viewer. Use an image host that you trust. An operator can stop these requests for the whole installation with the Helm value `styrmin.driver.showLogos: false` (environment variable `STYRMIN_DRIVER_SHOW_LOGOS=false`); the pages then show the generic package icon for every driver.
- The URL must use `https`. A Styrmin server served over HTTPS cannot show an `http` image, because browsers block it as mixed content.
- The pages show the logo on a white square tile, in the light and the dark theme. Use a square SVG or PNG image that is visible on a white background, for example with a transparent background and dark or colored marks. The pages show the logo at 32 by 32 pixels or smaller.
- The pages show a generic package icon in the same place until the image has loaded, and when `icon` is not set or the browser cannot load the image.

Loading the driver does not fail because of an invalid `icon` or `links` entry. The load leaves out:

- `icon`, when it is not an absolute `https` URL (for example `xxxx`, `logo.svg`, `http://example.com/logo.png` or `javascript:alert(1)`), or when it contains a username or password.
- Each `links` entry that has a key other than `link` and `url`, does not have one of them, has a `link` that is not text, or has a `url` that is not an absolute `http` or `https` URL or that contains a username or password. The other entries are kept.

For each value it leaves out, the load returns a warning that names the field, for example `spec.info.icon` or `spec.info.links[1].url`, and says why. `styrminctl drivers load-version` and `styrminctl drivers load-local-version` print the warnings, the Load driver drawer shows them in a notification, and the GraphQL load mutations return them in `loadWarnings`. Styrmin does not store the warnings, so loading the same file again returns them again.

To change the logo, description or links, edit `spec.info` and load the driver again. For a local driver, the changed file creates a new driver version. For a Git driver, a new commit creates a new driver version.

## Helm Values Template (`values.j2.yml`)

A Jinja2 template that generates Helm values for the deployment. The template has access to a context object containing deployment, cluster, environment, and application information.

### Context Variables

The template receives a context object with the following structure:

| Variable | Type | Description |
|----------|------|-------------|
| `app.name` | `str` | Application name |
| `app.version` | `str` | Application version being deployed |
| `app.helm.repository` | `str` | Helm repository URL |
| `app.helm.chart` | `str` | Helm chart name |
| `app.helm.version` | `str` | Helm chart version |
| `cluster.config.storage_class` | `str` | Default storage class |
| `cluster.config.ingress_class` | `str` | Ingress class name |
| `cluster.config.runtime_class` | `str` | Runtime class |
| `cluster.config.standard_storage.storage_class` | `str` | Standard storage class |
| `environment.config.ingress_class` | `str` | Environment-level ingress class |
| `environment.config.ip_whitelist` | `list[str]` | IP whitelist |
| `deployment.config.*` | various | Deployment-specific overrides |
| `instance.namespace` | `str` | Kubernetes namespace |
| `instance.release_reference` | `str` | Helm release name |
| `instance.deployment_id` | `UUID` | Unique deployment identifier |
| `instance.config.*` | various | Resolved configuration (merged from cluster, environment, deployment) |
| `parameters.*` | various | User-provided parameter values (e.g., `parameters.docker_image`) |
| `services['<name>'].primary_fqdn` | `str` | Primary FQDN for a named service |
| `services['<name>'].human_readable_fqdn` | `str` | Human-readable FQDN for display. Has the suffix of the service ingress override when the deployment has one |
| `services['<name>'].ingress_class` | `str` | Effective ingress class of the service (the override's class when there is one) |
| `services['<name>'].overridden` | `bool` | `true` when the service has a service ingress override |

Prefer `instance.config.*` over `cluster.config.*` and `environment.config.*`. When an
administrator changes the cluster config, Styrmin redeploys only the deployments whose resolved
config (`instance.config`) changes. A deployment that is not redeployed keeps the
`cluster.config` of its last render, so a template that reads `cluster.config.*` sees the
previous cluster value until the deployment is redeployed for another reason (see
[ADR-066](../dev/adr/0066-cluster-config-fanout.md)).

### Naming Convention (`fullnameOverride`)

Every `values.j2.yml` **must** set `fullnameOverride` for the main chart and all subcharts, using the pattern:

```yaml
fullnameOverride: styrmin-<name>
```

Where `<name>` is the name of the upstream chart or component (e.g. `infrahub`, `postgresql`, `neo4j`).

**Why:** Kubernetes enforces a 63-character limit on resource names. Without `fullnameOverride`, Helm generates names by combining the release name with the chart name, which can easily exceed this limit in Styrmin deployments.

**Important:** Setting `fullnameOverride` changes the Kubernetes service name for that component. Any application configuration that references a subchart's service (e.g. database host, cache address, message queue URL) **must** use the matching `fullnameOverride` value as the hostname.

**Example for a chart with subcharts:**

```yaml
# Main chart
fullnameOverride: styrmin-infrahub

# Subcharts
neo4j:
  fullnameOverride: styrmin-neo4j
redis:
  fullnameOverride: styrmin-cache
rabbitmq:
  fullnameOverride: styrmin-message-queue
prefect-server:
  fullnameOverride: styrmin-task-manager
  postgresql:
    fullnameOverride: styrmin-postgresql

# App config must reference the same names as hostnames
env:
  DB_HOST: styrmin-neo4j              # must match neo4j.fullnameOverride
  CACHE_HOST: styrmin-cache-master    # must match redis.fullnameOverride (+ service suffix)
  BROKER_HOST: styrmin-message-queue  # must match rabbitmq.fullnameOverride
```

### Example

```yaml
fullnameOverride: styrmin-infrahub
global:
  imagePullPolicy: Always
  infrahubRepository: opsmill/infrahub-enterprise
  infrahubTag: {{ app.version }}

infrahubServer:
  persistence:
    storageClassName: {{ instance.config.standard_storage.storage_class }}
  replicas: "1"
```

### Credentials in a driver that can be cloned

An environment clone restores the data of each deployment into a new deployment in the new environment, and renders the Helm values again for that new deployment. The clone copies the deployment's config and parameters unchanged, so a credential set there still matches the restored data.

A chart that generates a credential when it is installed, for example a random password from `randAlphaNum` without `lookup`, creates a new credential over restored data that expects the old one. The restored component then cannot connect to its data. A driver meant to be cloned must therefore take its credentials from the deployment's config or parameters, not generate them at install time. See [Backups and restores](../docs/docs/concepts-and-architecture/backups-and-restores.md) and [ADR-056](../dev/adr/0056-environment-clone-record-and-cross-target-restore.md).

## Actions

Actions allow drivers to define custom logic that executes during application lifecycle events (setup, upgrade). Actions are declared in the `actions` section of `driver.styrmin.yml` and implemented in `actions.py`.

### Action Declaration

Actions are defined as a list under `spec.actions` in `driver.styrmin.yml`:

```yaml
spec:
  # ... other spec fields ...
  actions:
    - name: <string>       # Unique action name
      hook: <string>       # Lifecycle hook: "setup" or "upgrade"
      mode: <string>       # Execution phase: "pre", "core", or "post"
      description: <string>
      location: <string>   # Python function reference: "file.py::function"
      parameters: []       # Optional parameters
      image: <string>      # Optional container image; no effect today (see below)
```

The `image` field has no effect: the Styrmin agent runs every hook in its
action sandbox, in the agent pod, not in a container of that image.

When a driver that declares actions is loaded, from git or from a local
directory, Styrmin stores the text of `actions.py` with the driver
version. The agent runs each hook from that stored text, so it needs no
copy of the driver and no access to the repository. The function that
`location` names must be defined in `actions.py`.

A driver declares at most one action for each hook and mode. A load of
a driver that declares two of them is refused. To run several steps in
one hook and mode, call them from one action.

### Hooks and Modes

| Hook | Description |
|------|-------------|
| `setup` | Executes during initial application setup |
| `upgrade` | Executes during application upgrades |

| Mode | Description |
|------|-------------|
| `pre` | Runs before the core operation |
| `core` | The main operation (replaces default behavior) |
| `post` | Runs after the core operation |

### Example

```yaml
spec:
  actions:
    - name: upgrade
      hook: upgrade
      mode: core
      description: Upgrade Infrahub
      location: "actions.py::upgrade"

    - name: pre_setup
      hook: setup
      mode: pre
      description: Initial Setup of Infrahub
      location: "actions.py::pre_setup"

    - name: post_setup
      hook: setup
      mode: post
      description: Initial Setup of Infrahub
      location: "actions.py::post_setup"
```

### Action Implementation (`actions.py`)

Each hook is a plain `async def` or `def` function in `actions.py`, with
no decorator and no Prefect import. A setup hook takes
`(context: GlobalContext)`; an upgrade hook takes
`(context: GlobalContext, target_version: str)`. `print` writes to the
hook step.

```python
from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    start_components,
    stop_components,
    upgrade_deployment_version,
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Upgrading Infrahub to {target_version}")
    await stop_components(components=["server", "task-worker"])
    await upgrade_deployment_version(target_version=target_version)

    # The migration runs with the image, environment and labels of the
    # target version's server component.
    await execute_commands(
        component="server",
        version="target",
        commands=["sh", "-c", "infrahub db migrate && infrahub db update-core-schema"],
    )
    await start_components(components=["server", "task-worker"])


def pre_setup(context: GlobalContext) -> None:
    print("Pre-setup tasks...")


def post_setup(context: GlobalContext) -> None:
    print("Post-setup tasks...")
```

The Styrmin agent runs each hook in a sandboxed Python interpreter,
`pydantic-monty`, in the agent pod.
The rules of the sandbox:

- **Imports.** `actions.py` can import only `styrmin_backend.actions`
  and the standard modules `asyncio`, `base64`, `binascii`, `bisect`,
  `collections`, `copy`, `csv`, `dataclasses`, `datetime`, `decimal`,
  `functools`, `hashlib`, `itertools`, `json`, `math`, `random`, `re`,
  `statistics`, `time` and `typing`. It cannot import modules of the
  driver directory, such as `helpers.py`, third-party modules, or the
  standard modules that are not listed, such as `os`, `sys`, `pathlib`,
  `subprocess`, `logging`, `shlex`, `string` and `textwrap`.
- **Unsupported Python features.** Generators (`yield`), subclasses of
  `Exception`, and decorators, including `@dataclass`, do not work.
  Generator expressions work.
- **Context.** The hook receives the context as a read-only object, with
  attribute access and every value in its JSON form. A change to it has
  no effect on any primitive.
- **Access.** The interpreter has no access to the agent's files, its
  environment or the network. A hook acts on the cluster only through
  the primitives, and each primitive acts only on the deployment that
  the hook runs for.
- **Output.** Styrmin keeps the end of the printed text and of the
  output of the hook's commands on the hook step: the last 200 lines,
  at most 64 KiB, with credentials replaced by `<redacted>`. Every
  signed-in user who can read the task can read it, so do not print
  secrets.

### Limits of a hook

| Limit | Default | Agent chart value |
|-------|---------|-------------------|
| Memory of the interpreter | 64 MiB | `agent.actions.maxMemoryMb` |
| Interpreter time | 30 seconds | `agent.actions.maxCpuSeconds` |
| Wall-clock time of the whole hook | 3600 seconds | `agent.actions.timeoutSeconds` |
| Total sleep time | 60 seconds | fixed |
| Primitive calls | 500 | fixed |

A hook that exceeds a limit stops, and its step fails with
`ACTION_LIMIT_EXCEEDED`.

### Errors

A primitive that fails raises a built-in exception type in the hook:

| Exception | When |
|-----------|------|
| `ValueError` | An invalid argument, a component that the driver does not declare, `previous` outside an upgrade hook, or `upgrade_deployment_version` outside an upgrade hook or with another version |
| `LookupError` | The selected version does not render the component (`COMPONENT_NOT_IN_VERSION`), or a referenced Secret or key is missing (`REQUIRED_SECRET_MISSING`) |
| `PermissionError` | Styrmin refused the request: an argument that a primitive does not take, or a request outside the hook's deployment |
| `RuntimeError` | A task started by the primitive failed, or the Job failed |
| `TimeoutError` | A wait exceeded its limit |

When an exception leaves the hook, the hook step fails with one of
these error codes:

| Error code | Cause |
|------------|-------|
| `ACTION_LIMIT_EXCEEDED` | The hook exceeded a limit. |
| `ACTION_REFUSED` | The sandbox refused a module, a file, the environment or a name like `__globals__`, or a primitive raised `PermissionError`. |
| `HANDLER_ERROR` | Any other error. |

### Load-time check

When a driver that declares actions is loaded, Styrmin refuses an
`actions.py` that the agent cannot run, before it stores the driver
version. It refuses an import of `prefect`, any import that the sandbox
does not provide, a relative import and any decorator, then type-checks
`actions.py` against the primitives: an unknown primitive, a wrong or
missing argument, an unknown `version` value or an unknown context
attribute is refused. The load fails with `INCOMPATIBLE_DRIVER_ACTION`,
and the message names the action, the file, the line and the reason,
and links to
[Migrate driver actions to the sandbox format](../docs/docs/drivers/migrating-driver-actions.md).

### Available Primitives

None of the primitives takes a context, a deployment, a namespace or an
image. `version` selects the component profile of the `target` version,
the default, or of the `previous` version, which exists only in an
upgrade hook.

#### `stop_components`

```python
await stop_components(components: list[str]) -> None
```

Disables the named components through a task that the hook step
starts, and waits up to 900 seconds for it. During an upgrade the task
applies the deployment's desired state, which is already at the target
version, so it also applies the target version when it was not applied
yet.

#### `start_components`

```python
await start_components(components: list[str]) -> None
```

Starts the named components through a task that the hook step starts,
and waits up to 900 seconds for it.

#### `upgrade_deployment_version`

```python
await upgrade_deployment_version(target_version: str) -> None
```

Applies the target version in the cluster and waits until its release
is ready. It can be called only in an upgrade hook, with the hook's own
`target_version`. When the target version is already applied, for
example by `stop_components`, it returns.

When a driver declares an upgrade `core` hook, Styrmin runs the
upgrade in this order: the `pre` hook, the `core` hook, the write of
the target version when the `core` hook did not apply it, the service
aliases, then the `post` hook. Without a `core` hook, Styrmin writes
the target version before the `pre` hook.

#### `execute_commands`

```python
await execute_commands(
    component: str,
    commands: list[str],
    version: Literal["previous", "target"] = "target",
) -> str
```

| Parameter | Type | Description |
|-----------|------|-------------|
| `component` | `str` | A component that the driver declares. The Job takes its image, `env`, `envFrom`, pod labels, service account and runtime class from this component's profile |
| `commands` | `list[str]` | The command of the Job's container |
| `version` | `"previous"` or `"target"` | The version of the component. `target` waits up to 10 minutes for the target version to be applied |

Runs `commands` in a Kubernetes Job and returns the last 200 lines of
its output. Before it creates the Job, it checks that every Secret and
key that the profile references exists. Secret references stay
references, and the kubelet resolves them when the Job's pod starts.

The Job is named `<release reference>-job` in the deployment's namespace, has the label `styrmin.io/action-job=true`, and ends at its first failed pod (`backoffLimit: 0`). It stays in the cluster after it ends, so you can read its output with `kubectl logs`. The next `execute_commands` call on the same deployment deletes that Job and its pods once it has ended, completed or failed, then creates its own; the hook step that runs the action shows a line that names the deleted Job. The call fails instead of deleting anything when:

- the Job of that name is still running, for example because another change of the deployment runs its action at the same time. Wait until the Job ends and request the change again.
- a Job of that name exists that no driver action created: it has no `styrmin.io/action-job=true` label, and its only container is not `user-job`.

#### `get_component_images`

```python
await get_component_images(
    component: str, version: Literal["previous", "target"] = "target"
) -> list[str]
```

The images of the component's containers in the selected version's
profile, the component container's image first. The image includes any
image override set on the component.

#### `get_component_labels`

```python
await get_component_labels(
    component: str, version: Literal["previous", "target"] = "target"
) -> dict[str, str]
```

The pod template labels of the component in the selected version's
profile.

### Component profiles

A component profile records, for one instance and one component, the
resolved image, the container `env` entries (a `valueFrom` stays a
reference), the `envFrom` references, the pod template labels, the
service account and the runtime class. The agent captures it from the
rendered Deployment or StatefulSet once, when the instance's release is
ready, and stores it in the Secret `styrmin-profile-<instance id>` of
the deployment's namespace. A profile is never updated, so the
selection of `previous` and `target` stays the same for the whole
upgrade. When an upgrade starts and the active instance has no profile,
the agent captures it from the live workload before it writes anything.

## Components

Components define the parts of an application that can be independently managed (started, stopped, scaled). Each component must have an `identifier` with a `label` selector that matches Kubernetes resources.

### Schema

```yaml
components:
  <component-name>:
    identifier:
      label:
        <key>: <value>   # Kubernetes label selector
    # Optional fields:
    container: <string>  # Component container that receives env var, image, command and args overrides
    replicas: <integer>  # Driver default replica count, from 1 to 2147483647
    singleton: <boolean> # Default false; true fixes the replica count at 1
    cpu: <number>        # CPU allocation
    memory: <string>     # Memory allocation
```

### How Components Work

1. The `identifier.label` is used to select Kubernetes resources (Deployments, StatefulSets, etc.)
2. When `stop_components` is called, Styrmin sets `spec.replicas` of the matching `Deployment` and `StatefulSet` resources to 0
3. When `start_components` is called, Styrmin sets them back to the component's replica count (see [Replica counts](#replica-counts))
4. Component names in action primitives must match the names defined in the driver spec

### Replica counts

Styrmin sets each component's replica count after the chart renders, with a post-render patch on `spec.replicas` of every `Deployment` and `StatefulSet` that the component's label selector matches. `Job`, `CronJob` and `DaemonSet` resources are not changed. The count comes from the first of these that is set:

1. The **replica override** that a user sets on the component of a deployment (`components[].replicas` in the deployment config).
2. The **driver default**: `replicas` on the component, or 1 when the component sets `singleton: true` and no `replicas`.
3. The count that the chart renders: Styrmin does not change `spec.replicas`.

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `replicas` | integer from 1 to 2147483647 | not set | The count of the component when a deployment sets no replica override |
| `singleton` | boolean | `false` | The count is fixed at 1: Styrmin sets 1 when `replicas` is not set, and rejects a replica override greater than 1 with `SINGLETON_REPLICA_OVERRIDE` |

Mark a component `singleton: true` when a second pod would break it, for example a database that runs as a single primary. The flag limits the replica count, not the number of pods during a rolling update: the chart's update strategy can run a second pod for a short time.

A component needs no `container` to receive a replica count, and `values.j2.yml` does not pass a count to the chart. Do not declare a parameter for a replica count; users set a replica override instead.

The driver fails to load, and no driver version is stored, when:

- `singleton: true` is combined with `replicas` greater than 1;
- `replicas` is below 1 or above 2147483647, a string, a float or a boolean;
- `singleton` is not a boolean.

The error names the field, for example:

```text
- spec.components.database: Value error, a singleton component runs exactly 1 replica; `singleton: true` cannot be combined with `replicas: 3`
- spec.components.server.replicas: Input should be greater than or equal to 1 (found 0)
```

`singleton: true` with `replicas: 1` loads.

### Example

```yaml
components:
  server:
    cpu: 4
    replicas: 1
    identifier:
      label:
        service: infrahub-server
  task-worker:
    replicas: 2
    identifier:
      label:
        service: infrahub-task-worker
  database:
    singleton: true
    identifier:
      label:
        infrahub/service: database
```

## Driver Loading

Drivers are loaded from Git repositories, or from a directory on the Styrmin server. A load from git takes the repository URL, the branch and, optionally, the driver directory: the folder of the repository that holds the driver's files, given as a path relative to the repository root. When loading a driver from git, Styrmin:

1. Clones the whole repository at the tip of the branch and records the commit
2. Reads the driver files from the driver directory, or from the repository root when no driver directory is given. It refuses the load when the driver directory, `driver.styrmin.yml`, `values.j2.yml` or `actions.py` is a symlink to a path outside the repository
3. Parses `driver.styrmin.yml` and validates the schema (including embedded action declarations)
4. Reads `values.j2.yml` as a template string (if present)
5. If actions are declared, reads `actions.py`, checks that all referenced functions exist, and runs the [load-time check](#load-time-check)
6. Stores the driver version in the database, with the driver directory in `source_path` and the text of `actions.py`

Each hook runs from the `actions.py` text stored with the driver
version, in the agent's action sandbox. `actions.py` cannot import
other modules of the driver directory or of the repository.

A load from a local directory reads the driver from the path on the server and stores the path in `source_path`. Its hooks run from the stored `actions.py` too, so the agent pod does not need the driver at that path.

See [Loading a Driver](../docs/docs/drivers/loading-drivers.md#from-a-git-repository) for the CLI, SDK, GraphQL and UI options and the values refused as a driver directory.

## Examples

See the [`examples/`](examples/) directory for complete driver examples:

- [`examples/simple-app/`](examples/simple-app/) - Simple 3-tier FastAPI application with PostgreSQL
- [`examples/infrahub/`](examples/infrahub/) - Driver for the Infrahub application
- [`examples/infrahub-mcp/`](examples/infrahub-mcp/) - Infrahub MCP server Driver — exposes an existing Infrahub instance to AI agents over the Model Context Protocol in token-passthrough auth mode
- [`examples/slurpit/`](examples/slurpit/) - Driver for the Slurpit application
- [`examples/generic-app/`](examples/generic-app/) - Generic driver for any single-container HTTP application, such as a Streamlit app
- [`examples/semaphore/`](examples/semaphore/) - Driver for Ansible Semaphore
- [`examples/db-test/`](examples/db-test/) - Database test driver
