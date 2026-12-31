---
title: Resource overrides
sidebar_position: 8
description: Set the CPU and memory requests and limits of one component of a deployment.
---

## Resource overrides

A **resource override** sets the CPU and memory requests and limits of one
component of one deployment. Use it to give a large component, such as a
database, more CPU or memory than the other components, or to limit a
component that could take CPU or memory that other pods on a shared cluster
need. Without overrides, you can set resources for a whole environment or a
whole deployment, and only the driver can set them for one component.

An override holds `requests` and `limits`, each with these keys:

- `cpu`;
- `memory`;
- `ephemeral_storage`;
- `extended`, a map of other resource names, for example
  `nvidia.com/gpu`.

Set only the keys that you want to change. A key that you leave out keeps
the value that applies without the override.

A component takes a resource override only when the driver version
declares a
[component container](../drivers/creating-a-driver.md#the-component-container)
for it. The driver needs no parameter or template code.

Write each quantity as a string. In YAML and JSON, quote a quantity that
is a plain number: `cpu: "1"`, not `cpu: 1`.

### Set resource overrides in a manifest

```yaml
apiVersion: styrmin/v1
kind: Deployment
metadata:
  name: my-app
spec:
  driver: acme/my-driver
  version: "1.4.2"
  environment: production
  config:
    components:
      - name: database
        resources:
          requests:
            cpu: "16"
          limits:
            memory: 32Gi
      - name: task-worker
        resources:
          limits:
            cpu: 500m
```

Apply it with `styrminctl deployments apply -f <file>`. `spec.config`
replaces the stored config on every apply, so list every override that you
want to keep. To clear an override, remove `resources` or set
`resources: null`, and apply again. When the override is the only setting
left in `spec.config`, write `components: []` instead of deleting
`spec.config`, because an omitted or empty `spec.config` keeps the stored
config.

`apply` fails a manifest that has an unknown key under `resources`, such as
`limts`, and changes nothing for that deployment. The
[`styrminctl` reference](../reference/styrminctl.md#manifest-specconfig-format)
describes this check.

### Set resource overrides in the web UI

1. Open the deployment, go to the **Settings** tab, and click **Update
   Settings**.
2. In the **Edit configuration** drawer, under **Components**, expand the
   component. When the component has no override yet, click **Add
   override**.
3. Under **Resources**, type values in **CPU request**, **CPU limit**,
   **Memory request** and **Memory limit**. An empty field keeps the value
   of the application driver, the deployment, the environment or the
   chart.
4. Click **Review & apply**. The review dialog lists each changed value.
   Confirm.

To remove the CPU and memory values of an override, empty the four fields
and apply. The drawer has no fields for `ephemeral_storage` and `extended`.
It keeps the stored values of these keys when you save. The **Deploy** form
has no resource fields: set resource overrides after you create the
deployment, or create it with a manifest or the API.

The **Component Overrides** card on the **Settings** tab lists each
effective value of each component with its source, and shows a **not
applied** badge next to values that reach no pod.

### Set resource overrides with the Python SDK or GraphQL

The override is `ComponentConfigInput.resources` on `deploy`,
`updateDeployment` and `updateDeploymentVersion` (in `input`).

```python
from styrmin_sdk import StyrminClient
from styrmin_sdk.models import (
    ComponentConfigInput,
    ResourceRequirementsInput,
    ResourceSpecInput,
    UpdateDeploymentInput,
)

# The client reads its token from STYRMIN_TOKEN, or takes token=... explicitly.
async with StyrminClient(server_address="https://styrmin.example") as client:
    await client.deployments.update(
        deployment_id,
        input=UpdateDeploymentInput(
            components=[
                ComponentConfigInput(
                    name="database",
                    resources=ResourceRequirementsInput(
                        requests=ResourceSpecInput(cpu="16"),
                        limits=ResourceSpecInput(memory="32Gi"),
                    ),
                ),
            ],
        ),
    )

    read = await client.deployments.get_component_resources(deployment_id)
    for override in read.component_resources:
        print(override.component, override.resources, override.is_applicable)
```

`components` replaces every stored component block. Resubmit the env vars,
`command`, `args`, image, replica and resource overrides of every component
that you want to keep. `styrminctl deployments scale` and the web UI send
every stored resource override again.

`Deployment.componentResources` lists the stored overrides.
`Deployment.resolvedScheduling` lists the effective values of each
component, with the source of each value in `provenance`.

### Order of precedence of resource values

For each key of each component, Styrmin takes the value from the first of
these sources that sets it:

1. **The resource override** of the component
   (`components.<name>.resources` in the deployment config).
2. **The driver default** of the component
   (`components.<name>.scheduling.resources` in the driver version).
3. **The deployment**: `scheduling.resources` of the deployment config.
4. **The environment**: `scheduling.resources` of the environment config.

A key that none of these sets keeps the value that the Helm chart renders.
`extended` values are combined by resource name.

The API, the web UI and `styrminctl` show the source of each value:
`component` for the override and the driver default, `deployment` or
`environment`. Values that only the chart sets are not listed, because
Styrmin does not render the chart to read them.

For example, an environment requests a CPU of `100m` and a memory of
`256Mi`, and a deployment uses the manifest above:

| Component | CPU request | Memory request | CPU limit | Memory limit |
|-----------|-------------|----------------|-----------|--------------|
| `database` | 16 (component) | 256Mi (environment) | from the chart | 32Gi (component) |
| `task-worker` | 100m (environment) | 256Mi (environment) | 500m (component) | from the chart |
| `server` | 100m (environment) | 256Mi (environment) | from the chart | from the chart |

`styrminctl deployments get` shows these values with their sources. This is
its table without the borders and without the `note` column, which says why
a value is not applied:

```text
component    resource  request              limit
database     cpu       16 (component)       -
database     memory    256Mi (environment)  32Gi (component)
server       cpu       100m (environment)   -
server       memory    256Mi (environment)  -
task-worker  cpu       100m (environment)   500m (component)
task-worker  memory    256Mi (environment)  -
```

### Which pods and containers get the values

- Only the component container gets the values. Sidecar and init containers
  keep the values of the chart.
- Only `Deployment` and `StatefulSet` workloads get the override. `Job`,
  `CronJob`, `DaemonSet` and `ReplicaSet` workloads with the component's
  label get the values of the other sources, as without an override.
- Every pod of a component with several replicas gets the values.
- A stopped component keeps its override. Its pods get the values when you
  start it.
- A chart that renders no container with the declared name fails the rollout
  with `COMPONENT_CONTAINER_NOT_FOUND`.
- With `scheduling.inject.resources: false` on the deployment or the driver's
  component, Styrmin stores the override and does not apply it.

### Chart values that come back with a first override

Without an override, when the driver default, the deployment or the
environment sets a value, Styrmin writes these values over the whole
`resources` block of the first container of every workload of the
component. The values that the chart sets on that container are removed.

When you set the first override on a component, its `Deployment` and
`StatefulSet` workloads get the values on the component container, key by
key. This has two effects:

- Chart values come back for the keys that no source sets.
- When the component container is not the first container, the first
  container gets its chart values back.

For example, the `infrahub-enterprise` chart 4.19.2 gives `task-manager` a
memory limit of `1Gi`. In an environment with a memory request above
`1Gi`, this limit is removed while `task-manager` has no override. A CPU
limit set on `task-manager` alone brings the `1Gi` limit back, and
Kubernetes refuses the workload because the request is above the limit. In
this case, set a memory limit in the same override. Clearing the override
removes the chart values again.

### Effect of a memory limit on Neo4j

Neo4j sizes its heap and page cache from the memory limit of its container.
A memory limit on the `database` component of `infrahub-enterprise`
therefore changes both. These sizes were measured with the configuration
files of chart 4.19.2 and the Community edition of Neo4j 2026.05.0, on a
node with 40 GiB. The chart runs the Enterprise edition of Neo4j, which
computed the same sizes under a 2 GiB limit. The other limits were not
measured with the Enterprise edition.

| Memory limit of the container | Maximum heap | Page cache |
|-------------------------------|--------------|------------|
| 2 GiB | 512 MiB | 768 MiB |
| 4 GiB | 1 GiB | 1.5 GiB |
| 8 GiB | 2 GiB | 3 GiB |
| no limit | 10 GiB | 15 GiB |

A backup runs `neo4j-admin` inside the database container, so it uses part
of the same limit. When the container has a memory limit and the node uses
cgroup v2, the backup command sets `HEAP_SIZE` to one sixteenth of the limit and adds
`-XX:ActiveProcessorCount=2` to `JAVA_TOOL_OPTIONS`, unless the container
already sets them.

A backup of a database of 3.8 GB on disk completed under a 2 GiB limit,
without client writes. During that backup, the container used up to 1,990
MiB of its 2,048 MiB. The restore of the backup completed under the same
limit. These cases were not checked:

- a backup with another limit;
- a backup of a large database;
- a backup while clients write;
- a backup on a node with cgroup v1, where the backup command does not read
  the limit and changes neither setting;
- a restore into a server with a full page cache.

Run a backup after you set a limit, and check that it completes. A command
that you start in the database container, such as `cypher-shell`, also uses
the limit and can stop the container.

### Writes that are refused

Styrmin checks resource values when you create or update an environment,
when you create or update a deployment or change its driver version, and
when you clone an environment. When a check fails, nothing is saved.

| Error code | When the write is refused |
|------------|---------------------------|
| `UNKNOWN_COMPONENT_RESOURCE_OVERRIDE` | It adds or changes an override on a component that the driver version does not declare |
| `COMPONENT_CONTAINER_NOT_DECLARED` | It adds or changes an override on a component without a component container |
| `INVALID_RESOURCE_QUANTITY` | A quantity of an override, or of `scheduling.resources` of an environment or a deployment, breaks a rule below |
| `RESOURCE_REQUEST_EXCEEDS_LIMIT` | A request is above the limit of the same resource |

A quantity must follow these rules:

- It is a string with a Kubernetes quantity, such as `500m`, `2`, `1.5Gi` or
  `1e3`.
- It is greater than zero.
- A `memory` or `ephemeral_storage` quantity takes no suffix `n`, `u` or
  `m`. `400m` of memory is 0.4 bytes, a likely typing mistake for `400Mi`
  or `400M`.
- An `extended` quantity is a whole number, such as `1`. Kubernetes refuses
  a part of an extended resource, such as `0.5` or `1500m`.
- `extended` holds no `cpu`, `memory` or `ephemeral-storage`, which have
  their own keys.

The comparison of a request with a limit covers each configuration on its
own and the effective values of each component. An environment update is
refused when it would give a deployment of the environment a request above
its limit, and the error names the deployment and the component. The
comparison of effective values leaves out the values that reach no pod:
injection is off, or the component is not declared or has no component
container. A request above a limit in one configuration is refused even when
injection is off.

Removing an override, or sending a stored override again unchanged, is not
refused because of its component.

The checks do not compare values with the chart, because Styrmin does not
render the chart when you save a value. These writes are accepted, and the
rollout fails:

- A memory limit of `2Gi` on a component whose chart requests `4Gi`.
- An `extended` request below its limit. Kubernetes requires the two to be
  equal when both are set.
- An `extended` request without a limit, unless the chart sets an equal
  limit. Kubernetes requires a limit for these resources.

A limit with no request from any source or from the chart makes Kubernetes
set the request to the limit, unless the cluster applies a default request.

### Overrides that a new driver version does not apply

When you change a deployment to a driver version that removes a component or
its component container, the override stays stored and changes no pod:

- `Deployment.componentResources` reports it with `isApplicable: false`, and
  with `isOrphaned: true` when the component is not declared.
- The web UI and `styrminctl deployments get` mark it as not applied.
- It causes no other change to be refused, and you can remove it.
- `styrminctl deployments apply` warns on stderr when a manifest still holds
  it.

When a later driver version brings the component and its container back,
Styrmin applies the override again and checks its values.

### Resource overrides through version changes, clones and restores

- A change of the application version or of the driver version keeps the
  overrides.
- An environment clone copies the overrides to the counterpart deployments,
  including those that are not applied. A clone that would create a
  deployment with a request above its limit is refused before anything is
  created. The values can come from the config override of the clone or from
  the source environment.
- An in-place restore returns the overrides that the deployment had when the
  backup was taken.
- An environment restore is not refused when the restored environment values
  conflict with an override. The deployment in conflict reports a failed
  rollout.

### Recover a `StatefulSet` pod that Kubernetes does not replace

A value that is accepted can still keep a pod from becoming Ready, for
example a request that no node can provide. With the default `OrderedReady`
pod management, a `StatefulSet` does not replace a pod that is not Ready, so
clearing the value does not recover the pod. In `infrahub-enterprise`
4.19.2, this applies to `cache`, `message-queue` and `task-manager-db`, and
not to `database`, which uses `Parallel` pod management.

1. Remove or lower the value in the override.
2. Wait until the `StatefulSet` holds the new value. It gets the value when
   the running Helm upgrade or rollback ends, which took about 5 minutes in
   the check of these steps:

   ```shell
   kubectl get statefulset -n styrmin-<deployment-id> <name> \
     -o jsonpath='{.spec.template.spec.containers[*].resources}'
   ```

3. Delete the pod:

   ```shell
   kubectl delete pod -n styrmin-<deployment-id> <pod>
   ```

If you delete the pod before the `StatefulSet` holds the new value, the new
pod gets the old value.

Instead of steps 2 and 3, you can run
`styrminctl deployments stop-components <deployment-id> --component <name>`
and then `start-components`. This takes longer, because each change waits
for the running Helm action.

These steps were not checked for a recovery that starts after Flux has used
its 3 retries of the failed release, about 40 minutes after the failed
change.

### Refused writes, failed rollouts and pods that do not start

| What happens | Why | What to do |
|--------------|-----|------------|
| The write fails with `UNKNOWN_COMPONENT_RESOURCE_OVERRIDE` | The driver version does not declare that component | Check the name against the components listed in the error |
| The write fails with `COMPONENT_CONTAINER_NOT_DECLARED` | The component has no component container | Set the values on the deployment or the environment, or load a driver version that declares the container |
| The write fails with `INVALID_RESOURCE_QUANTITY` | A quantity breaks a rule | Fix the value at the path named in the error |
| The write fails with `RESOURCE_REQUEST_EXCEEDS_LIMIT` | A request is above its limit, possibly from two different sources | Change the value at one of the two sources that the error names |
| The rollout fails with `COMPONENT_CONTAINER_NOT_FOUND` | The chart renders no container with the declared name | Report it to the driver's author, or remove the override |
| Pods stay in the `Pending` phase | The cluster has no node with room for the requests | Lower the requests or add capacity. For a `StatefulSet`, follow [Recover a `StatefulSet` pod](#recover-a-statefulset-pod-that-kubernetes-does-not-replace) |
| A pod is stopped for lack of memory (`OOMKilled`) | The memory limit is too low for the component | Raise the limit or remove it |

### Upgrading and rolling back Styrmin

- Upgrade the server, the agents, the SDK and `styrminctl` before you set the
  first resource override. An earlier server or agent cannot read a
  deployment config that holds a resource override. `scale` and `apply` of an
  earlier SDK or `styrminctl` leave `resources` out of the component list that
  they send, so they remove the stored overrides and report success.
- Before you go back to an earlier release, clear every resource override,
  and wait until the new instance of each of these deployments is active,
  because the server also reads the driver context that is stored on the
  active instance. Then take a new backup: an earlier release cannot read the
  configuration of an instance that was backed up with an override.
- Check the stored values of `scheduling.resources`. A value that the rules
  above refuse, such as `"0"` or a request above a limit, stays stored. The
  next write that sends it again, or that compares it, is refused, even when
  the write changes something else. The error names the value and, when there
  is one, the deployment.

### Restrictions of resource overrides

- A cluster config takes no `scheduling`, so there is no default for a whole
  cluster.
- The web UI edits CPU and memory only, and the **Deploy** form has no
  resource fields.
- Two writes at the same time, one of an environment and one of its
  deployments, can store a request above a limit. The next write is then
  refused with `RESOURCE_REQUEST_EXCEEDS_LIMIT` until you change one of the
  two values.

### Next steps

- [Replica overrides](./replica-overrides.md): set how many pods a component
  runs.
- [Node affinity](./node-affinity.md): choose the nodes that run the pods.
- [Create a driver](../drivers/creating-a-driver.md#the-component-container):
  declare the component container that resource overrides need.
- [`styrminctl` reference](../reference/styrminctl.md#manifest-specconfig-format):
  the format of the manifest `spec.config`.
