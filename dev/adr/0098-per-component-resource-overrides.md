# ADR-098: Per-Component Resource Overrides Applied to the Component Container

**Status**: Proposed: the PRD reviewer has not confirmed the first two [open points](#open-points)
**Date**: 2026-12-30
**Source**: [issue #382](https://github.com/opsmill/styrmin/issues/382) and its
[PRD](https://github.com/opsmill/styrmin/issues/382#issuecomment-8215428242);
[specs/035-component-resource-overrides/](../../specs/035-component-resource-overrides/) (spec,
plan, [research](../../specs/035-component-resource-overrides/research.md),
[data model](../../specs/035-component-resource-overrides/data-model.md), contracts)
**Extends**: [ADR-057](0057-post-render-component-overrides.md). A resource override goes to the
declared component container through the same post-render merge patch as env vars, images and
container `command` and `args`.
**Related**: [ADR-029](0029-config-additions-via-baseconfigsection-no-migration.md) (config
additions without a migration),
[ADR-035](0035-post-render-injection-toggles-and-kind-list.md) (post-render injection),
[ADR-045](0045-container-override-no-layering-and-omit-marker.md) (component scope),
[ADR-058](0058-image-overrides-and-component-container-guard.md) (component container guard),
[ADR-069](0069-container-command-args-by-post-render.md) (`command` and `args` by post-render),
[ADR-070](0070-replica-overrides-and-retired-parameters.md) (replica overrides); user page
[Resource Overrides](../../docs/docs/concepts-and-architecture/resource-overrides.md).

## Context

A platform operator could set `scheduling.resources` on an environment or a deployment only, and a
driver author could set defaults per component. The operator could not size one component of one
deployment. [Issue #382](https://github.com/opsmill/styrmin/issues/382) reproduces the Linux kernel
killing the Neo4j of a deployment after a pod without a memory limit filled the memory of the node, and reports
that a manifest which set resources on a component was reported as applied and stored nothing.

Styrmin injects `scheduling.resources` with a JSON6902 `replace` of the whole `resources` block of
the first container of every workload that has the component's label, `Job` workloads included.
This removes the values that the chart sets on that container.

## Decision

### 1. The override is stored in the deployment config

`ComponentConfigBlock` gains `resources`, with the existing type `ResourceRequirements`:
`requests` and `limits`, each with `cpu`, `memory`, `ephemeral_storage` and `extended`. It is
stored in `Deployment.config` under `components.<name>.resources`, so there is no Alembic revision
(ADR-029). A value without any quantity is read as `None`.

For each key, the value of a component is the first one set by: the override, the driver default
(`components.<name>.scheduling.resources`), the deployment, the environment. A key that no level
sets keeps the value of the chart.

### 2. The component container patch sets the override

A component has an applied override when the override holds a value, the component declares a
component container and resource injection is on. For such a component:

- its `Deployment` and `StatefulSet` workloads get the effective values in the strategic merge
  patch that names the component container (`ContainerMergePatch`), and no injection of
  resources. The guard that follows fails the rollout with `COMPONENT_CONTAINER_NOT_FOUND` when
  the chart renders no container of that name;
- its `Job`, `CronJob`, `DaemonSet` and `ReplicaSet` workloads get the same injection as before,
  with the values computed without the override.

A component without an applied override gets the same patches as before, so existing deployments
do not restart.

### 3. The driver context holds both sets of values

`components.<name>.scheduling.config.resources` holds the effective values, the override included.
`components.<name>.resource_override` is present only when the override is applied; its
`values_without_override` holds the values of the other workloads. One function merges the values
for the driver context and for `Deployment.resolvedScheduling`. Both additions are left out when
unset, so that an earlier agent can read a context without an override.

### 4. Writes are checked before anything is saved

- A strict parser of the Kubernetes quantity grammar checks every submitted quantity of
  `scheduling.resources` and of an override. A quantity is greater than zero, `memory` and
  `ephemeral_storage` take no suffix `n`, `u` or `m`, and an extended resource takes a whole number.
  The model that loads stored configs keeps its looser pattern, so a stored value still loads.
- A request above its limit is refused, in each config on its own and in the effective values of
  each component, including the values without the override of a component with one.
- The errors are checked in this order: `UNKNOWN_COMPONENT_RESOURCE_OVERRIDE` or
  `COMPONENT_CONTAINER_NOT_DECLARED`, then `INVALID_RESOURCE_QUANTITY`, then
  `RESOURCE_REQUEST_EXCEEDS_LIMIT`.
- Removing an override, or sending the stored one again, is not refused because of its component.
- An environment clone checks every deployment it would create before it creates any record or
  backup, and copies overrides as they are. An environment restore and an in-place restore are not
  checked.

### 5. `apply` and `--config` refuse unknown keys

`styrminctl deployments apply` and the manifest loader of the Python SDK refuse an unknown key
under `spec.config`, with its full path. `styrminctl deployments create`, `update` and
`update-version` refuse an unknown key under `components[].resources` in `--config`, because a
misspelled key would store an override without that value and remove the stored one.

### 6. Styrmin does not delete pods

A value can be accepted and keep a pod from becoming Ready. A `StatefulSet` with `OrderedReady` pod
management does not replace that pod when the value is cleared. The user page describes the
recovery, which was checked on a virtual cluster
([research](../../specs/035-component-resource-overrides/research.md#both-recovery-methods-work-after-the-failed-helm-actions)).

### 7. A Neo4j backup under a memory limit uses less memory

The backup of Neo4j runs `neo4j-admin` in the database container. With a memory limit on the
container, the backup command sets `HEAP_SIZE` to one sixteenth of the limit and adds
`-XX:ActiveProcessorCount=2` to `JAVA_TOOL_OPTIONS`, unless the container already sets them. The
application driver and its chart are not changed.

## Consequences

- A platform operator sets the CPU and memory of one component of one deployment without a change
  to the driver.
- The first override on a component brings back the chart values that the injection removed, for
  the keys that no level sets. The write check cannot detect a conflict with them, because Styrmin
  does not render the chart when a value is written.
- A driver template that reads `scheduling.config.resources` now reads override values too.
- A server, an agent, an SDK or a `styrminctl` of an earlier release does not handle overrides.
  Operators upgrade them before the first override, and clear the overrides before going back.
- A memory limit on a `database` component also changes the heap and page cache sizes of Neo4j.

## Alternatives considered

- **Keep the JSON6902 `replace` of the first container for the override.** It replaces the whole
  block, so chart values disappear, and it targets the first container, not the declared one.
- **Apply the override to every workload of the component.** The override must not change `Job`,
  `CronJob` and `DaemonSet` workloads.
- **Stop the injection for every workload of a component with an override.** It would change `Job`
  pods.
- **Merge into the component container for every component that declares one.** It would restart
  the pods of existing deployments.
- **Delete the pod from the agent after a failed rollout.** It removes a pod of a database or a
  queue without a decision of the operator.
- **Set the Neo4j heap and page cache from the override.** It needs a change to the driver or its
  chart.
- **Add the `kubernetes` client library for its quantity parser.** It adds a dependency for one
  function.

## Open points

- The PRD stops the injection for every component with a component container; this decision stops
  it only for components with an override. The PRD reviewer has not confirmed this.
- A request below the limit of an extended resource is accepted and the rollout fails, because
  Kubernetes requires the two to be equal. The PRD reviewer has not confirmed this either.
- Concurrent environment and deployment updates can each pass the check and store a request above
  its limit. No lock was added
  ([research](../../specs/035-component-resource-overrides/research.md#concurrent-environment-and-deployment-updates-can-store-a-request-above-its-limit)).
- Not verified: a recovery of a `StatefulSet` pod after Flux has used its 3 retries; a Neo4j
  backup while clients write, with a limit other than 2 GiB, with a large database or on a node
  with cgroup v1; a Neo4j restore into a server with a full page cache; the merge of an extended
  resource, or into a container without `resources`, on a cluster.
