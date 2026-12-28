---
title: Create a driver
sidebar_position: 4
description: Write an application driver for an existing Helm chart.
---

## Create a driver

This guide writes a driver for `my-app`, a small application with two
components: a FastAPI server and a PostgreSQL database. Replace the
chart and the names with your own.

Read [What is an application driver?](../concepts-and-architecture/what-is-a-driver.md)
and [The context](./context.md) first.

### Before you start

You need:

- **A Helm chart** for the application. The chart must install on its
  own with `helm install`. Styrmin deploys and operates an existing
  chart.
- **A running Styrmin install** to load and test the driver. Use the
  [Quickstart](../installation/quickstart.md) or the
  [local vCluster install](../installation/vcluster-local.md).
- **Knowledge of the application's lifecycle**: what it stores, what an
  upgrade requires, and how to back it up. You write these procedures
  into the driver.

### Driver files

A driver is a directory with three files:

```text
my-driver/
├── driver.styrmin.yml   # required — the specification
├── values.j2.yml        # optional — Jinja2 template for the Helm values
└── actions.py           # required only if the spec declares actions
```

Write them in this order: the specification, then the values template,
then the actions, if the application needs lifecycle steps that Helm
values cannot express.

This directory is the driver directory. In git, it can be the root of a
repository, or a directory of a repository that holds other drivers:

```text
styrmin-drivers/
└── drivers/
    ├── my-driver/
    │   ├── driver.styrmin.yml
    │   ├── values.j2.yml
    │   └── actions.py
    └── other-driver/
        └── driver.styrmin.yml
```

When a driver declares actions, Styrmin stores the text of its
`actions.py` with the driver version when the driver is loaded. The
Styrmin agent runs the hooks from that stored text, so it needs no copy
of the driver and no access to the repository. `actions.py` is the only
code file of a driver: it cannot import other files of the driver
directory or of the repository (see
[What an action can import](#what-an-action-can-import)). A load fails
when `actions.py`, `driver.styrmin.yml` or `values.j2.yml` is a symlink
to a path outside the driver directory.

See [Load a driver](./loading-drivers.md#loading-a-driver-from-a-driver-directory)
for how to load a driver from a driver directory.

<!-- Keeps the anchor that earlier releases of CHANGELOG.md link to. -->
<a id="step-1-analyse-the-helm-chart"></a>

### Step 1: Analyze the Helm chart

Before you write the driver, render the chart, or install it in a test
namespace, and list the resources it creates:

```shell
helm install test-run <chart> -n test --dry-run --debug | less
kubectl get all -n test
```

Look for three things.

**The workloads**: every `Deployment`, `StatefulSet`, `Job`, or
`CronJob` that the chart creates. Styrmin may need to start, stop,
scale, or back up each of them separately. These are your candidate
**components**.

For `my-app`, the chart creates two workloads: the FastAPI server (a
`Deployment`) and a PostgreSQL primary (a `StatefulSet`).

Note any `progressDeadlineSeconds` on a chart `Deployment`. FluxCD
waits for the chart's resources with kstatus, which reports a
`Deployment` as failed after its progress deadline passes. FluxCD then
fails the change and rolls the release back. The readiness timeout of
Styrmin's operator is 270 seconds by default; when it expires, the
failed step names why the pods are not ready. With a deadline below
270 seconds, FluxCD fails the change first, so the failed step shows
FluxCD's `ProgressDeadlineExceeded` failure instead of the pods'
reason, such as `ImagePullBackOff`. The Kubernetes default deadline is
600 seconds.

**Stateful and replicated workloads**: workloads with replicas,
persistent volumes, clustering, leader election, or a required restart
order.

- **Stateful storage** (databases, caches, queues with disk): almost
  always its own component, with an application-specific backup
  strategy. A volume snapshot alone is usually not enough.
- **Replicated services** (an API server with N replicas): usually one
  component.
- **Background workers** (task queues, async processors): often a
  separate component, so that you can stop them during a migration.

For `my-app`, the FastAPI server is a stateless workload (one
component, no backup), and PostgreSQL is stateful (one component, with
the `postgres` backup strategy).

**The Helm hooks**: resources annotated `helm.sh/hook`, which Helm
creates at a given point of an install, upgrade, rollback, uninstall or
test, for example a pre-upgrade migration `Job`. The `--dry-run` output
lists them in its `HOOKS:` section, before the `MANIFEST:` section.
Styrmin applies its post-render patches to Helm hooks as it does to
the chart's other resources:

- **Styrmin's labels**: Styrmin adds them to every hook, even a hook
  without `metadata.labels`. A hook whose own `metadata.labels` include
  a component's first identifier label also gets that component's
  `styrmin/component` label.
- **The deployment's scheduling settings** (affinity, node affinity,
  tolerations, topology spread, resources and runtime class): Styrmin
  applies them to hook `Job`, `CronJob`, `Deployment`, `StatefulSet`,
  `DaemonSet` and `ReplicaSet` resources whose own `metadata.labels`
  include a component's first identifier label, with that component's
  settings. When the driver declares no components, Styrmin applies them
  to every hook of these kinds. A hook `Job` that must run on the
  deployment's nodes therefore needs the component's label on the `Job`
  itself, not only on its pod template.
- **Env var, image and container overrides, and the
  component-container check**: Styrmin applies them to a hook only when
  it is a `Deployment` or `StatefulSet` that matches a component. When
  an override applies to that component, a matching hook without the
  component container fails the install or upgrade with
  `COMPONENT_CONTAINER_NOT_FOUND`, as a template would (see
  [The component container](#the-component-container)).
- **The component's replica count** (replica override, driver default,
  or 0 pods while the component is stopped): Styrmin sets it on a hook
  `Deployment` or `StatefulSet` whose own `metadata.labels` include the
  component's identifier label (see
  [Replica overrides](../concepts-and-architecture/replica-overrides.md)).

**Result of this step:** a list of components, with what each one is
and how to back it up, and a list of the chart's Helm hooks with the
component each one matches, if any.

### Step 2: Write the driver specification

Create `driver.styrmin.yml`. The specification for `my-app`:

```yaml
---
apiVersion: "styrmin.io/v1"
kind: ApplicationDriver
metadata:
  name: my-app              # must be unique across the Styrmin install
spec:
  version: "1"              # the driver version
  supported_versions: ">=0.1,<1.0"   # the application versions this driver supports
  info:                     # required block; every key in it is optional
    icon: https://docs.infrahub.app/img/infrahub-logo.svg   # replace with the URL of your application's logo
    description: Example FastAPI application with PostgreSQL
    authors: [you]
    license: Apache-2.0
    links:
      - link: Documentation  # label shown on the driver detail page
        url: https://docs.example.com/my-app
  helm:
    main:
      location: my-app       # OCI URL or local path the server can resolve
      version: 0.1.0         # the chart version
```

Notes:

- **`metadata.name`** is the name users see. If you change it later,
  you must re-create every deployment that uses the old name.
- **`supported_versions`** is a [PEP 440 version
  specifier](https://peps.python.org/pep-0440/#version-specifiers) of
  the application versions this driver supports. Styrmin refuses to
  deploy an application version outside this range, so a user cannot
  select a version that you have not tested.
  - Styrmin reads the application version of a deployment as a PEP 440
    version, such as `1.6.0`, `1.6.0rc1` or `2026.8.5`. It refuses a
    version in another format, such as `latest`, a commit hash or
    `1.2.3-ls45`, and the same applies to `default_version`.
  - A pre-release such as `1.6.0rc1` is outside a range unless the range
    names a pre-release. For example, `>=1.5,<2.0` excludes `1.6.0rc1`,
    and `>=1.6.0rc0,<2.0` includes it.
  - If the application uses image tags in another format, let the user
    set the tag in a driver parameter. The [generic-app
    driver](./generic-app.md) does this with `image_tag`.
- **`helm.main.location`** is a chart location that the Styrmin server
  can pass to Helm: an OCI URL (`oci://registry.example.com/charts/foo`),
  an HTTP repository URL, or a relative path in a chart directory of
  the server image.
- **`info.icon`, `info.description` and `info.links`** describe the
  application on the driver list page and the driver detail page:
  - `icon` is the absolute `https` URL of the logo image. Use a square
    SVG or PNG that is visible on a white background: the pages show it
    on a white tile next to the driver name, in the light and the dark
    theme. They show a generic package icon until the image has loaded,
    and when `icon` is not set or cannot be loaded.
  - `description` is plain text. The driver list page shows its first
    line, and the driver detail page its first three lines, each with a
    "Show more" button when the text is longer.
  - Each `links` entry has exactly two keys: `link`, the label, and
    `url`, an absolute `http` or `https` URL. The Overview tab of the
    driver detail page lists the links with the host name of each URL.

  Styrmin does not download the logo. The browser of each person who
  opens the driver pages loads it from the URL, so use an image host
  that you trust and that those browsers can reach. Neither URL can
  contain a username or password. When `icon` or a `links` entry is
  invalid, the driver still loads: the load leaves that value out and
  returns a warning that names the field (see
  [Warnings about spec.info values](./loading-drivers.md#warnings-about-specinfo-values)).

### Step 3: Declare the components

For each candidate component from Step 1, add an entry under
`spec.components`:

```yaml
spec:
  components:
    server:
      container: my-app
      identifier:
        label:
          app.kubernetes.io/name: my-app
    database:
      container: postgresql
      identifier:
        label:
          app.kubernetes.io/name: postgresql
```

The **`identifier.label`** block tells the agent which pods belong to
each component. A pod that matches all the labels in the block is part
of that component.

Each component **must** therefore have pods with a label combination
that Styrmin can match. There are two ways to do this:

- **Use the labels the chart already sets.** Many charts label pods with
  `app.kubernetes.io/name` or a similar label, and subcharts use
  different names. The `my-app` example uses these labels: the embedded
  `postgresql` chart labels its pods `app.kubernetes.io/name: postgresql`,
  and the main chart labels its pods `app.kubernetes.io/name: my-app`.
- **Add a label through chart values.** Many charts accept `podLabels`
  or `extraLabels` in their `values.yaml`. Styrmin uses the label
  `styrmin/component: <name>` for its own components. For a chart that
  does not label its workloads separately, set this label in
  `values.j2.yml`:

  ```yaml
  server:
    podLabels:
      styrmin/component: server
  worker:
    podLabels:
      styrmin/component: worker
  ```

  Then identify each component by that label.

**Match on the fewest labels that identify the pods.** One stable label
is better than two. Use labels that the chart already sets.

#### The component container

The optional **`container`** field names the **component container**:
the container in the component's pod that receives the overrides users
set on one component of a deployment. These are env vars,
[image overrides](../concepts-and-architecture/image-overrides.md), and
container `command` and `args` overrides. Styrmin applies them after the
chart renders:

- Styrmin merges env vars by name: the chart's env entries stay, and a
  user value with the same name replaces the chart's value.
- An image override replaces the container's image.
- A `command` or `args` override replaces that whole list.

Do not pass these overrides to the chart in `values.j2.yml`. To choose
the name:

- Use the name of the application container in the rendered chart (from
  the `helm install --dry-run` output of Step 1), not the name of a
  sidecar.
- The name must exist in every `Deployment` and `StatefulSet` that the
  component's first identifier label selects. Styrmin matches that label
  against the workload's own `metadata.labels`, so the chart must label
  the workload, not only its pods (`podLabels` alone is not enough; many
  charts also expose a `labels` or `commonLabels` value).
- A wrong name makes the reconciliation fail the first time any
  override applies to that component, even a `command` or `args`
  override alone. Styrmin never adds a container: the deployment fails
  with `COMPONENT_CONTAINER_NOT_FOUND` and a message that names the
  component and the container.
- Without `container`, the component accepts no component-scope env
  vars, image override, or `command` or `args` override, and Styrmin
  does not apply deployment-scope or environment-scope env vars to it.

Styrmin applies the overrides only to this container. It does not apply
them to other containers in the pod, to init containers, or to chart
`Job`s and `CronJob`s, including Helm hook `Job`s. When any override
applies, the component container moves to the first position in the
pod, which changes the default container of `kubectl logs` for pods
with several containers. In the container's env list, user entries come
before the chart's entries.

If your driver used the removed `component_env_vars` filter, see
[Migrate env vars to component containers](./migrating-env-vars.md). If
it used the retired `component_command` or `component_args` filter, see
[Migrate command and args overrides to component containers](./migrating-container-overrides.md).

#### Replica counts: `replicas` and `singleton`

Two optional fields set how many pods (replicas) a component runs:

```yaml
spec:
  components:
    server:
      container: my-app
      replicas: 2
      identifier:
        label:
          app.kubernetes.io/name: my-app
    database:
      container: postgresql
      singleton: true
      identifier:
        label:
          app.kubernetes.io/name: postgresql
```

- **`replicas`** is the component's driver default: a whole number from 1
  to 2147483647. Styrmin sets it on `spec.replicas` of every `Deployment`
  and `StatefulSet` that the component's label selector matches, after the
  chart renders. Without `replicas`, Styrmin does not change the count, and
  the chart's count applies.
- **`singleton: true`** fixes the component's count at 1. Without
  `replicas`, Styrmin sets the count to 1, even when the chart renders
  more pods. Use it for a component that a second pod would break, such as
  a database that runs as a single primary. The flag limits the replica
  count, not the number of pods during a rolling update.

Users can set a [replica override](../concepts-and-architecture/replica-overrides.md)
on any component of a deployment, with or without these fields: the
override comes first, then `replicas`, then the chart's count. A
replica override greater than 1 on a singleton component is rejected. The
component needs no `container` for this, and `values.j2.yml` does not
pass a count to the chart, so do not add a parameter for a replica count.

The driver fails to load when it sets `singleton: true` with `replicas`
greater than 1, when `replicas` is below 1, above 2147483647, a string, a
float or a boolean, or when `singleton` is not a boolean. The error names
the field:

```text
- spec.components.database: Value error, a singleton component runs exactly 1 replica; `singleton: true` cannot be combined with `replicas: 3`
- spec.components.server.replicas: Input should be a valid integer (found '2')
```

`singleton: true` with `replicas: 1` loads. If your driver passes a replica
count parameter to the chart, see
[Retire a replica parameter in your own driver](./migrating-replica-parameters.md#retire-a-replica-parameter-in-your-own-driver).

:::warning Existing drivers: mark single-primary components before you upgrade Styrmin

Users can set a replica override on any component as soon as the Styrmin
server runs the release that adds replica overrides, even on a driver
version loaded before it. A driver version from an earlier release marks
no component as singleton, so a user can scale a database that runs as a
single primary to 2 pods, and each pod gets its own volume and data. If
you maintain a driver outside `driver/examples/`, load a new driver
version that marks each such component with `singleton: true` before you
upgrade Styrmin, and move your deployments onto it.

:::

### Step 4: Configure backups

Choose how to back up each component. The choices come from a fixed set
of **backup strategies**, which
[Backups and restores](../concepts-and-architecture/backups-and-restores.md)
lists and explains. Leave out the `backup` block for a stateless
component. For a stateful component, choose the strategy that matches
its storage:

```yaml
spec:
  components:
    server:
      identifier:
        label:
          app.kubernetes.io/name: my-app
      # no backup — stateless

    database:
      identifier:
        label:
          app.kubernetes.io/name: postgresql
      backup:
        enabled: true
        kind: postgres                # use pg_dump + Velero snapshot
        database_name: my_app         # strategy-specific config
```

If none of the built-in strategies fits, set `kind: action` and
implement the backup logic as a driver action (see Step 7).

### Step 5: Template the Helm values

Create `values.j2.yml`. This is a [Jinja2](https://jinja.palletsprojects.com/)
template that produces the values file Helm receives. The template
reads the [context](./context.md), the same context that Styrmin embeds
in the `StyrminDeployment` resource.

A short example for `my-app`:

```yaml
fullnameOverride: styrmin-my-app

image:
  repository: my-app
  tag: "{{ app.version }}"

ingress:
  enabled: true
  hosts:
    - host: "{{ services['my-app'].primary_fqdn }}"
      paths:
        - path: /
          pathType: Prefix

postgresql:
  enabled: true
  fullnameOverride: styrmin-postgresql
```

Common patterns:

- **`{{ app.version }}`** for the application version the user selected.
- **`{{ instance.config.X }}`** for the merged cluster, environment, and
  deployment configuration. Use it instead of reading the individual
  layers.
- **`{{ services['<name>'].primary_fqdn }}`** for the hostname that
  Styrmin generates for a service you declare (see Step 6).
- **Do not pass env vars to the chart.** Styrmin adds user env vars to
  the component container declared in Step 3, without template code. Do
  not write them into the chart's `env` or `extraEnv` keys: Helm
  replaces lists, so the chart's own env defaults would be removed.
- **Styrmin sets the Ingress class.** Styrmin sets the class of every
  Ingress after the chart renders, or removes it when the environment
  has a dedicated ingress controller. A template that still sets the
  class produces the same Ingress, so you can remove the line in the
  driver's next version. The class that the template sets is kept only
  when the environment has no dedicated ingress controller and no
  `ingress_class` is resolved. See
  [Dedicated ingress controller or shared ingress class](../concepts-and-architecture/ingress-and-networking.md#dedicated-ingress-controller-or-shared-ingress-class).

#### Container `command` and `args` overrides

A user can override the `command` or `args` of one component for one
deployment, for example to run a debug mode or change worker flags,
without forking your driver. The override needs only the component
container: Styrmin patches the override into that container after the
chart renders, whether or not the chart exposes `command` or `args` as
values. Do not pass the override to the chart in `values.j2.yml`.

- A set `command` or `args` replaces the whole list on the component
  container. A field without an override keeps the chart's value, so an
  `args`-only override keeps the chart's `command`.
- When the user clears the override, the next reconciliation restores
  the `command` and `args` that the chart renders.
- Adding or changing `command` or `args` on a component without a
  `container` is rejected with `COMPONENT_CONTAINER_NOT_DECLARED`.

The `component_command` and `component_args` filters are retired: a
template that calls either one fails to render. `spec.container_overrides`
is removed from `driver.styrmin.yml`, and a driver file that still
contains it fails to load. To migrate a driver that uses them, see
[Migrate command and args overrides to component containers](./migrating-container-overrides.md).

See [The context](./context.md) for all available fields.

### Step 6: Declare services

If the application accepts network connections, declare each service
under `spec.services`. The `scope` of a service determines whether Styrmin
builds an Ingress for it:

```yaml
spec:
  services:
    - name: my-app
      kind: http             # http | https | tcp | udp
      scope: external        # internal | external
      port: 8000
      component: server      # which component this service belongs to
```

Notes:

- **`scope: external`** means that Styrmin builds the Ingress of the
  service. For each service with this scope and `kind` `http` or `https`,
  Styrmin builds one Ingress named `styrmin-svc-<service name>` in the
  deployment's namespace. Its backend is the ClusterIP Service that Styrmin
  creates for the service, on the declared port. A service with `kind`
  `tcp` or `udp` gets no Ingress, because an Ingress cannot route it, even
  when it declares `scope: external`.
- **A chart must not render its own Ingress for an external service.**
  Styrmin does not render the chart to check, so a chart Ingress for an
  external service gives the service two Ingresses on the same host. Make
  sure `values.j2.yml` does not enable the chart's Ingress, and set it to off
  if the chart enables it by default. To move an existing driver,
  follow
  [Migrate a driver whose external service renders its own Ingress](./migrating-external-service-ingress.md).
- **`scope: internal`** means that Styrmin builds no Ingress for the
  service. The service is reachable only inside the cluster. If the chart
  renders an Ingress, the chart keeps it, and Styrmin sets its class and
  annotations after the chart renders, as it does for every chart Ingress.
- **Two hostnames.** A Styrmin-built Ingress has these hosts, both under the
  resolved FQDN suffix:
  - The readable host, `<service name>-<environment name>.<fqdn suffix>`.
    The service name is the resolved name, so a service name override of the
    deployment changes it. Every external service has this host.
  - The application address, `<driver name>-<deployment id>.<fqdn suffix>`.
    It is the same for every service of a deployment, so Styrmin puts it on
    one Ingress only: the Ingress of the first service in `spec.services`,
    and only when Styrmin builds an Ingress for that service: it is
    `external` and has kind `http` or `https`. When the first service is
    external with kind `tcp` or `udp`, no Styrmin-built Ingress has the
    application address. When the first service is `internal`, no Styrmin-built Ingress has the application address, and an
    Ingress that the chart renders for that service can keep it, as the
    `infrahub` drivers do. Put the service that carries the application
    address first.
- **Template data.** The template reads the addresses of a service from
  `{{ services['<service name>'].primary_fqdn }}` (the application
  address) and `{{ services['<service name>'].human_readable_fqdn }}` (the
  readable host). When a deployment sets a
  [service ingress override](../concepts-and-architecture/service-ingress-overrides.md)
  for the service, `human_readable_fqdn` has the override's suffix, and
  `primary_fqdn` does not change. `services['<service name>'].ingress_class`
  is the effective ingress class and `services['<service name>'].overridden`
  is `true` when the service has an override.
- **The other applications of the environment** can connect to each
  declared service, internal or external, on its port. A component that
  serves no declared service is reachable from its own deployment only, so
  declare every port that other applications need.
- See [Ingress and networking](../concepts-and-architecture/ingress-and-networking.md)
  for how Styrmin uses these declarations.

### Step 7: Lifecycle actions, only when you need them

Most drivers need no actions. The Helm chart and a backup strategy per
component cover install, uninstall, backup, and restore.

You need an action when:

- **The upgrade needs steps in a fixed order.** Stop the workers, run a
  migration, start the workers, run a smoke test. This is the most
  common reason for an action.
- **Setup needs work that the chart cannot do**, such as loading
  initial data, registering a webhook, or pre-loading a cache.
- **Backup needs custom logic** because no built-in strategy fits
  (`backup.kind: action`).

Declare actions in the specification:

```yaml
spec:
  actions:
    - name: upgrade
      hook: upgrade           # setup | upgrade
      mode: core              # pre | core | post
      description: Upgrade my-app
      location: "actions.py::upgrade"
```

A driver declares at most one action for each hook and mode. A load of a
driver that declares two actions for one hook and mode fails; to run
several steps in one hook and mode, call them from one action. The
function that `location` names must be defined in `actions.py`.

Implement them as plain functions in `actions.py`. An example for
`my-app`:

```python
from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    start_components,
    stop_components,
    upgrade_deployment_version,
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Upgrading my-app to {target_version}")
    await stop_components(components=["server"])
    await upgrade_deployment_version(target_version=target_version)

    # The migration runs with the image, environment and labels of the
    # target version's server component.
    await execute_commands(
        component="server", version="target", commands=["my-app-upgrade"]
    )
    await start_components(components=["server"])
```

#### The format of an action

- A hook is an `async def` or a `def` function, with no decorator.
- A setup hook takes `(context: GlobalContext)`. An upgrade hook takes
  `(context: GlobalContext, target_version: str)`.
- The hook receives the deployment's context as a read-only object.
  Attribute access works, for example `context.instance.namespace`, and
  every value is in its JSON form: an id or a date is a string, and an
  enum is its value. A change to the context has no effect on any
  primitive. See [The context](./context.md) for its fields.
- `print` writes to the hook step. Styrmin keeps the end of the printed
  text and of the output of the hook's commands: the last 200 lines, at
  most 64 KiB, with credentials replaced by `<redacted>`.

The Styrmin agent runs each hook in a sandboxed Python interpreter in the
agent pod. The interpreter has no access to the agent's files, its
environment or the network, and refuses names such as `__import__` and
`__globals__`. A hook acts on the cluster only through the primitives,
and the primitives act only on the deployment that the hook runs for.

#### What an action can import

`actions.py` can import only:

- `styrmin_backend.actions`, the module of the primitives and of
  `GlobalContext`;
- these standard modules: `asyncio`, `base64`, `binascii`, `bisect`,
  `collections`, `copy`, `csv`, `dataclasses`, `datetime`, `decimal`,
  `functools`, `hashlib`, `itertools`, `json`, `math`, `random`, `re`,
  `statistics`, `time` and `typing`.

Any other import is refused when the driver is loaded: `prefect`, other
modules of `styrmin_backend`, a relative import, a module of the driver
directory such as `helpers.py`, a third-party module such as `requests`
or the Styrmin Python SDK, and the standard modules that are not listed,
such as `os`, `sys`, `pathlib`, `subprocess`, `logging`, `shlex`,
`string` and `textwrap`.

#### Python features that do not work in an action

The sandbox runs a subset of Python. These features do not work:

- generators (`yield`); generator expressions, such as
  `sum(x for x in values)`, work;
- subclasses of `Exception`; raise and catch built-in exception types;
- decorators, on functions and on classes: the load check refuses every
  decorator, `@dataclass` included.

The `dataclasses` module provides `dataclass`, `field` and
`is_dataclass`. To make a dataclass, call `dataclass` on the class
instead of decorating it, for example `Point = dataclass(Point)`.

f-strings, comprehensions, `try` and `except`, `match`, classes without
decorators and `asyncio.gather` work.

#### The primitives

Import the primitives from `styrmin_backend.actions`. None of them takes
a context, a deployment, a namespace or an image.

| Primitive | What it does |
| --- | --- |
| `await stop_components(components: list[str]) -> None` | Disables the named components through a task that the hook step starts, and waits up to 900 seconds for it. |
| `await start_components(components: list[str]) -> None` | Starts the named components through a task that the hook step starts, and waits up to 900 seconds for it. |
| `await upgrade_deployment_version(target_version: str) -> None` | Applies the target version in the cluster and waits until its release is ready. Only in an upgrade hook, and `target_version` must equal the hook's `target_version`. Returns without a change when the target version is already applied. |
| `await execute_commands(component: str, commands: list[str], version: Literal["previous", "target"] = "target") -> str` | Runs `commands` in a Kubernetes Job built from the component profile of the selected version. Returns the last 200 lines of the Job's output and writes the output to the hook step. |
| `await get_component_images(component: str, version: Literal["previous", "target"] = "target") -> list[str]` | The images of the component's containers in the selected version, the component container's image first. |
| `await get_component_labels(component: str, version: Literal["previous", "target"] = "target") -> dict[str, str]` | The pod template labels of the component in the selected version. |

The `version` argument selects which version of the component a call
uses:

- `"target"`, the default, is the version that the hook installs or
  upgrades to. The call waits up to 10 minutes for that version to be
  applied in the cluster; call `upgrade_deployment_version` first in an
  upgrade `core` hook.
- `"previous"` is the version that ran when the upgrade started. It
  exists only in an upgrade hook.

A **component profile** records, for one instance of the deployment and
one component, the resolved image (with any image override applied),
the container's `env` and `envFrom` entries, the pod template labels,
the service account and the runtime class. The Styrmin agent captures
it from the rendered workload when the instance's release is ready, and
does not change it afterwards. The selection of `previous` and `target`
therefore stays the same for the whole upgrade, even after the workload
moves to the new version. `execute_commands` takes the Job's image,
environment, labels, service account and runtime class from the
profile. Secret references stay references: the kubelet resolves them
when the Job's pod starts.

When a driver declares an upgrade `core` hook, Styrmin runs the upgrade
in this order:

1. the upgrade `pre` hook, when declared;
2. the upgrade `core` hook, in which `upgrade_deployment_version`, or a
   task of `stop_components` or `start_components`, applies the target
   version;
3. Styrmin applies the target version, when the `core` hook did not;
4. the upgrade `post` hook, when declared.

A command can therefore run with the previous version before the
workload changes, and with the target version after it, in one hook:

```python
async def upgrade(context: GlobalContext, target_version: str) -> None:
    await execute_commands(
        component="server", version="previous", commands=["my-app", "export"]
    )
    await stop_components(components=["server"])
    await upgrade_deployment_version(target_version=target_version)
    await execute_commands(
        component="server", version="target", commands=["my-app", "migrate"]
    )
    await start_components(components=["server"])
```

Use the primitives instead of calling the Kubernetes API. They are the
only way an action can act on the cluster, and they are the same in
every driver.

The Job of `execute_commands` is named `<release reference>-job` in the
deployment's namespace, has the label `styrmin.io/action-job=true`, and
ends at its first failed pod. It stays in the cluster after it ends, so
you can read its output with `kubectl logs`. The next `execute_commands`
call on the same deployment deletes that Job and its pods once it has
ended, then creates its own; the hook step shows a line that names the
deleted Job. The call fails, and deletes nothing, when the Job is still
running, or when a Job of that name exists that no driver action
created.

An action that changes a resource of the chart directly, for example
with `kubectl patch` in a command, does not keep that change on a
deployment installed with server-side apply (see
[The HelmRelease](../concepts-and-architecture/operator-and-crds.md#the-helmrelease)).
At the next upgrade, a field that the chart sets returns to the
chart's value: helm-controller applies the chart with forced field
ownership, so it becomes the owner of the field again. The upgrade does
not fail. A field that the chart does not set keeps the action's value.
`stop_components` and `start_components` change the component's state
through Styrmin, which applies it in its next render, so their effect
lasts.

#### Limits of a hook

| Limit | Default | Agent chart value |
| --- | --- | --- |
| Memory of the interpreter | 64 MiB | `agent.actions.maxMemoryMb` |
| Interpreter time | 30 seconds | `agent.actions.maxCpuSeconds` |
| Wall-clock time of the whole hook, including primitives | 3600 seconds | `agent.actions.timeoutSeconds` |
| Total time in `asyncio.sleep` or `time.sleep` | 60 seconds | fixed |
| Primitive calls | 500 | fixed |
| Output kept on the hook step | last 200 lines, at most 64 KiB | fixed |

A hook that exceeds a limit stops, and its step fails.

#### How a hook fails

A primitive that fails raises a built-in exception type in the hook, so
the hook can catch it:

| Exception | When |
| --- | --- |
| `ValueError` | An invalid argument, a component that the driver does not declare, `previous` outside an upgrade hook, or `upgrade_deployment_version` outside an upgrade hook or with another version |
| `LookupError` | The selected version does not render the component (`COMPONENT_NOT_IN_VERSION`), or a Secret or key that the component's environment references is missing (`REQUIRED_SECRET_MISSING`) |
| `PermissionError` | Styrmin refused the request: an argument that a primitive does not take, or a request outside the hook's deployment |
| `RuntimeError` | A task started by the primitive failed, or the Job failed. The message holds the reason |
| `TimeoutError` | A wait exceeded its limit, such as 900 seconds for a task, or 10 minutes for the target version to be applied |

When an exception leaves the hook, the hook step fails, and the agent
records one of these error codes for the operation:

| Error code | Cause |
| --- | --- |
| `ACTION_LIMIT_EXCEEDED` | The hook exceeded a limit of the table above. |
| `ACTION_REFUSED` | The sandbox refused what the hook asked for, such as a module, a file, the environment or a name like `__globals__`, or a primitive raised `PermissionError`. |
| `HANDLER_ERROR` | Any other error: an exception that the hook raised, or a primitive that failed. |

#### Checks when the driver is loaded

When a driver that declares actions is loaded, Styrmin checks
`actions.py` before it stores the driver version:

- it refuses an import of `prefect`, an import that the sandbox does
  not provide, a relative import, and any decorator;
- it type-checks `actions.py` against the primitives, which refuses an
  unknown primitive, a wrong or missing argument, an unknown `version`
  value and an unknown context attribute.

A refusal fails the load with `INCOMPATIBLE_DRIVER_ACTION`. The message
names the action, the file, the line and the reason, for example:

```text
Action 'upgrade' at actions.py:11 is not supported: upgrade has the decorator @flow; actions are plain functions without decorators. See https://docs.styrmin.app/docs/drivers/migrating-driver-actions
```

To move a driver from the earlier Prefect format, see
[Migrate driver actions to the sandbox format](./migrating-driver-actions.md).

See [Lifecycle hooks and actions](../concepts-and-architecture/hooks-and-actions.md)
for hooks and modes.

### Step 8: Parameters, only when you need them

Hardcode a value when it is the same for every deployment. Declare a
parameter only for a value that changes per deployment. The UI shows
each declared parameter when a user creates a deployment. A replica
count is not a parameter: declare it as `replicas` on the component (see
[Replica counts](#replica-counts-replicas-and-singleton)).

```yaml
spec:
  parameters:
    - name: storage_size
      label: "Storage size (Gi)"
      kind: integer
      default: 10
```

The template reads the value from `{{ parameters.storage_size }}`.

When a later version of your driver removes a parameter, a deployment
that changes to that version drops the parameter's value if it equals the
parameter's default in the deployment's current driver version. Any other
value rejects the change with `RETIRED_PARAMETER_VALUE`, which names the
parameter and the value. See
[Change a deployment's driver version](./changing-driver-versions.md#parameters-the-target-driver-version-no-longer-declares).
Styrmin cannot drop a parameter without a default this way, so give a
default to every parameter that you may retire later.

### Step 9: Load and test

Before you load the driver, check it and view the Helm values it renders on
your machine. `styrmin-driver` needs no Styrmin server, database or cluster:

```shell
uv run styrmin-driver check driver/examples/my-app
uv run styrmin-driver render driver/examples/my-app > values.yml
```

`check` runs the checks of a load, then renders `values.j2.yml` with an
example context as the server does, and reports the errors it finds, each
with its file and, when it is known, its line. It reports the variables that
the context does not define and that the render uses, apart from some uses,
such as a name read on a parameter whose value is an empty string; see
[Undefined variables](../reference/styrmin-driver.md#undefined-variables).
On the server, such a variable gives no error with a line: it renders as an
empty string or another value, or the render fails with a message that gives
no line. Where the server's render fails, for example at
`{{ parameters.x + 1 }}`, the render of `check` fails too, and the rest of
the template is not checked in that run. Some errors hide others, so fix
what `check` reports and run it again, until it reports no error. `check`
does not check the variables of a branch of the template that the render
does not take; see
[What `check` checks](../reference/styrmin-driver.md#what-check-checks).
`render` writes the Helm values that the deployment would receive. To render
with other values, such as a parameter or an FQDN suffix, give a context file
with `--context`. See [`styrmin-driver`](../reference/styrmin-driver.md) for
every command and option.

When the check passes, load the driver:

```shell
uv run styrminctl drivers load-local-version /styrmin/drivers/my-app
```

(See [Load a driver](./loading-drivers.md) for the path inside the
container and for loading from a git repository.)

Then deploy:

```shell
uv run styrminctl deployments create my-app 0.1.0 <environment-id>
```

Open the deployment in the UI and check that:

- all components report `Running` when the deployment finishes;
- a backup completes and is stored in the environment's backup storage
  location (BSL);
- an upgrade to another version in `supported_versions` runs the
  upgrade action, and the new version starts without errors;
- deleting the deployment removes all of its resources.

To change the driver, edit it and run `load-local-version` again. When
`driver.styrmin.yml`, the values template, or `actions.py` changed, the
load creates a new application driver version, even when `spec.version`
is the same. Deployments keep their driver version until you upgrade
them, and each driver version runs the `actions.py` that was stored
when it was loaded, not the edited file. Create or upgrade your deployments with
the new driver version (see
[Reloading a local driver while you iterate](./loading-drivers.md#reloading-a-local-driver-while-you-iterate)).

### Validation checklist

Before you use the driver in production, check that:

- [ ] Every workload in the chart maps to a declared component, or you
      decided not to expose it.
- [ ] Each component's `identifier.label` matches the pods you expect.
      Check with `kubectl get pods -l <label>=<value>`.
- [ ] Each component that should receive env vars, an image override,
      or a `command` or `args` override declares a `container` that
      exists in every workload its label selects, and `values.j2.yml`
      passes none of these overrides to the chart.
- [ ] Every component that must run a single pod sets
      `singleton: true`, and every component whose count the chart does
      not set the way you want sets `replicas`.
- [ ] In a driver with components, each Helm hook `Job` that must run
      with the deployment's scheduling settings has a component's
      first identifier label in its own `metadata.labels`.
- [ ] Every stateful component has a `backup` block with the strategy
      that matches its storage.
- [ ] Every externally reachable service is declared under
      `spec.services` with `scope: external`, and the chart renders no
      Ingress for it.
- [ ] The values template reads cluster, environment, and deployment
      settings from `{{ instance.config.X }}`, not from hardcoded values.
- [ ] A deploy, a backup, a restore, and an upgrade on a test
      environment each succeeded.
- [ ] The driver is in version control, so each version can be
      reviewed.

### Next steps

- [**The context**](./context.md) — the fields your template and
  actions receive.
- [**Lifecycle hooks and actions**](../concepts-and-architecture/hooks-and-actions.md) —
  hooks, modes, and the available primitives.
- [**Backups and restores**](../concepts-and-architecture/backups-and-restores.md) —
  every backup strategy and what it does.
- [**Load a driver**](./loading-drivers.md) — how to load your driver
  from a git repository or a custom image.
