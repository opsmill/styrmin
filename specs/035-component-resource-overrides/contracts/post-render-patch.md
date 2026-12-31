# Contract: post-render patches for a resource override

The agent appends these patches to `HelmRelease.spec.postRenderers`, as it does today for scheduling settings and component container overrides ([application.py](../../../backend/styrmin_backend/agent/service/kubernetes/resources/builders/application.py)). The order of the patch groups does not change: scheduling patches first, component container patches last.

## Component without an applied override

The patches do not change. A component with no override, with an override on a container that is not declared, or with resource injection off gets exactly today's patches.

## Component with an applied override

Example: the `database` component of `infrahub-enterprise` (container `neo4j`, label `infrahub/service: database`). The environment requests `cpu: 100m` and `memory: 256Mi`. The override requests `cpu: "16"` and limits `memory: 32Gi`.

### Scheduling patches

| Workload kind | Resources patch |
|---|---|
| `Deployment`, `StatefulSet` | none |
| `Job`, `CronJob`, `DaemonSet`, `ReplicaSet` | today's JSON6902 `replace` of `containers/0/resources`, with the values without the override |

The patch for a `Job`, unchanged from today:

```yaml
- op: replace
  path: /spec/template/spec/containers/0/resources
  value:
    requests:
      cpu: 100m
      memory: 256Mi
```

When no level except the override sets a value, these kinds get no resources patch.

The other scheduling patches of the component (affinity, tolerations, topology spread, runtime class) do not change.

### Component container patches

For `Deployment` and `StatefulSet` only, a strategic merge patch that names the container, then the existing guard:

```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: any
spec:
  template:
    spec:
      containers:
      - name: neo4j
        resources:
          requests:
            cpu: '16'
            memory: 256Mi
          limits:
            memory: 32Gi
```

- The values are the effective values: here `memory: 256Mi` comes from the environment.
- `ephemeral_storage` is written as `ephemeral-storage`. Each `extended` name is written next to `cpu` and `memory`.
- A key that the patch does not name keeps the chart value.
- The same merge patch carries `env`, `command` and `args` when the component has them. A component whose only override is `resources` gets this patch too.
- The guard fails the rollout with `COMPONENT_CONTAINER_NOT_FOUND` when the chart renders no container named `neo4j`. No container is added.

## Workloads that the override never changes

- Containers other than the component container, and init containers, keep the chart values.
- `Job`, `CronJob` and `DaemonSet` workloads are identical with and without the override.
- Workloads of other components are identical with and without the override.
