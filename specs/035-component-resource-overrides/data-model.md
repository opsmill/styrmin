# Data model: Per-component CPU and memory resource overrides

**Spec**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md) | **Reasons**: [research.md](./research.md)

No database table or column changes. The resource override is part of the JSON configuration of a deployment.

## Resource override, stored with the deployment

Stored at `Deployment.config.components.<name>.resources`:

```yaml
components:
  database:
    resources:
      requests:
        cpu: "16"
        memory: "32Gi"
      limits:
        memory: "32Gi"
        ephemeral_storage: "10Gi"
        extended:
          nvidia.com/gpu: "1"
```

| Field | Type | Rules |
|---|---|---|
| `resources` | object, optional | absent when it holds no value |
| `resources.requests`, `resources.limits` | object, optional | same four fields each |
| `cpu`, `memory`, `ephemeral_storage` | quantity string, optional | see the validation rules below; `memory` and `ephemeral_storage` take no `n`, `u` or `m` suffix |
| `extended` | map of resource name to quantity string | the name must not be `cpu`, `memory` or `ephemeral-storage`; the quantity is a whole number |

The override sits next to the other settings of the same component: `env_vars`, `image`, `command`, `args` and `replicas`. It has no environment level.

## Component container, declared by the application driver

`components.<name>.container` in the driver specification file. A resource override applies only to this container, in the `Deployment` and `StatefulSet` workloads that have the component's label. A component without it takes no resource override.

## Effective resources, computed for each component

The values that the levels set, merged key by key. A later level wins.

| Order | Level | Source reported |
|---|---|---|
| 1 | `scheduling.resources` of the environment | `environment` |
| 2 | `scheduling.resources` of the deployment | `deployment` |
| 3 | default of the application driver for the component | `component` |
| 4 | resource override of the component | `component` |

`extended` is merged by resource name. A key that no level sets keeps the value of the Helm chart.

The levels merged, whether the override is applied and what the pods get depend on the case:

| Case | Levels merged | Override applied | What the pods get |
|---|---|---|---|
| Component container declared, resource injection on | 1 to 4 | yes | component container: the effective values. `Job`, `CronJob`, `DaemonSet` and `ReplicaSet`: levels 1 to 3, as today. Other containers: the chart |
| Component container declared, resource injection off | 1 to 4 | no | the chart |
| No component container | 1 to 3 | no | as today for a component without an override |
| Component not declared by the driver version (orphaned) | the component is not listed | no | nothing |
| Component stopped | as the case that applies | as the case that applies | no pod runs; the values apply when the component is started |

## Driver context, read by driver templates and by the agent

| Field | Content | Present when |
|---|---|---|
| `deployment.config.components.<name>.resources` | the stored override | an override is stored |
| `components.<name>.scheduling.config.resources` | the effective resources | any level sets a value |
| `components.<name>.scheduling.provenance` | the source of each value, such as `resources.limits.memory: component` | same |
| `components.<name>.resource_override.values_without_override` | levels 1 to 3, used for `Job`, `CronJob`, `DaemonSet` and `ReplicaSet` | the override is applied |

`resource_override` is the only new context field. It is left out, not set to `null`, when the override is not applied, so the context of a deployment without an override does not change.

A driver that declares no components has no per-component context, and takes no resource override.

## Stored override, read through GraphQL

`Deployment.componentResources` returns one row for each stored override, sorted by component name, orphaned ones included.

| Field | Content |
|---|---|
| `component` | component name |
| `resources` | the stored `requests` and `limits`; each of the two is `null` when the override does not set it |
| `isOrphaned` | the driver version of the deployment does not declare the component |
| `isApplicable` | the component is declared, has a component container and has resource injection on |

## Validation rules and error codes

| Rule | Error code | Applies to | Details returned |
|---|---|---|---|
| An added or changed override targets a component that the target driver version does not declare | `UNKNOWN_COMPONENT_RESOURCE_OVERRIDE` | create, update, version change | `component_name`, `known_components`, `checked_against` |
| An added or changed override targets a component without a component container | `COMPONENT_CONTAINER_NOT_DECLARED` (existing code) | create, update, version change | `component_name`, `components_with_container`, `override: "resources"` |
| A submitted quantity is not a Kubernetes quantity greater than zero, a `memory` or `ephemeral_storage` quantity has the suffix `n`, `u` or `m`, an `extended` quantity is not a whole number, or `extended` holds `cpu`, `memory` or `ephemeral-storage` | `INVALID_RESOURCE_QUANTITY` | every write of `scheduling.resources` or of an override | `path`, `value`, and `deployment_id` and `deployment_name` for a stored value that cannot be compared |
| A request is above the limit of the same resource | `RESOURCE_REQUEST_EXCEEDS_LIMIT` | see [Write checks](./research.md#write-checks-run-before-anything-is-saved) | `resource`, `request`, `limit`, `request_source`, `limit_source`, and `component_name`, `deployment_id` and `deployment_name` when there is one |

An override is **unchanged** when the submitted values equal the stored values field by field. `1` and `1000m` are different values for this purpose. Removing an override, and submitting it unchanged, is always accepted by the first two rules.

For a component with an applied override, the request and limit rule runs twice: on the effective values, and on the values without the override that its `Job`, `CronJob`, `DaemonSet` and `ReplicaSet` workloads get.

An environment clone takes the configuration of the source deployment as the stored one when it creates the counterpart. The first three rules therefore do not refuse what the source already holds.

## Changes of a stored override

| Operation | Effect on the override |
|---|---|
| Set on create, update or version change | stored, applied at the next reconciliation |
| Left out, or `resources: null` | removed; the pods get the values of the other levels or of the chart |
| Version change that removes the component | kept, reported as orphaned, changes no pod |
| Version change that removes the component container | kept, reported as not applicable, changes no pod |
| Version change that brings the component and its container back | applied again; the version change is checked |
| Resource injection turned off, then on | not applied while off; turning it on is a checked write |
| Environment clone | copied to the counterpart deployment, also when it is orphaned or not applicable |
| In-place restore or environment restore | replaced by the override captured with the backup |
