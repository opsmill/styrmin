# Feature Specification: Per-component CPU and memory resource overrides

**Feature Branch**: `035-component-resource-overrides`

**Created**: 2026-12-30

**Status**: Draft

**Input**: User description: "https://github.com/opsmill/styrmin/issues/382#issuecomment-8215428242" (the [PRD comment](https://github.com/opsmill/styrmin/issues/382#issuecomment-8215428242) on issue [#382](https://github.com/opsmill/styrmin/issues/382), "fix(scheduling): per-component resource requests and limits cannot be set by operators, so one deployment can get another's pods OOM-killed"). The PRD records that Fatih Acar reviewed it on 2026-12-29 and approved it with one suggestion, cloning with different resources, which it leaves out of scope.

## Problem

A platform operator cannot give one component of a deployment its own CPU and memory requests or limits. `scheduling.resources` can be set only on an environment or a deployment, so every component of a deployment gets the same values. This affects the operator in three ways:

- The operator cannot size a large Infrahub deployment component by component, for example 16 CPU and 32 GiB for `database` without the same values on `server`, `task-worker`, `cache` and `message-queue`.
- On a shared cluster, one component without a limit can take memory or CPU that other deployments need:
  - issue [#382](https://github.com/opsmill/styrmin/issues/382) reproduces the Linux kernel killing the Neo4j of an Infrahub deployment after a pod without a memory limit filled the node;
  - on OpsMill's public sandboxes, stuck `task-worker` pods kept one node at 99.6 % CPU for more than 7 hours ([report](https://github.com/opsmill/styrmin/issues/382#issuecomment-7800283951)). The cause is an Infrahub bug. A CPU limit on `task-worker` alone would have reduced its effect (not tested).
- A manifest that sets resources on a component is accepted and the resources are dropped: `styrminctl deployments apply` reports `1 updated, 0 failed` and nothing is stored.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Size one component without changing the others (Priority: P1)

A platform operator sets CPU and memory requests and limits for chosen components of a deployment, through the GraphQL API, the Python SDK or a manifest applied with `styrminctl deployments apply`. For a resource key that the override does not set, the component keeps the value from the application driver, the deployment, the environment or the Helm chart. The operator views what each component gets, and clears a value that is no longer needed.

**Why this priority**: The operator can size a large deployment component by component and prevent the failures that issue #382 reports, without the web UI.

**Independent Test**: In an environment that sets `scheduling.resources.requests`, deploy an application with several components, set resource overrides on two of them, check the running pods and the read views, then clear the overrides and check the pods again.

**Acceptance Scenarios**:

1. **Given** an environment with requests of `cpu: 100m` and `memory: 256Mi`, and a deployment whose application driver declares a component container for `database`, `server` and `task-worker`, **When** the operator sets `requests.cpu: "16"` and `limits.memory: "32Gi"` on `database`, and `limits.cpu: "500m"` on `task-worker`, **Then**:
   - `database` pods run with a CPU request of 16, a memory request of 256Mi and a memory limit of 32Gi;
   - `task-worker` pods run with a CPU request of 100m, a memory request of 256Mi and a CPU limit of 500m;
   - the pod specs of `server` do not change.
2. **Given** no `scheduling.resources` on the environment or the deployment, and a component whose Helm chart sets a memory request of 4Gi and a CPU request of 1 on the component container, next to a sidecar and a migration `Job` with the same component label, **When** the operator sets only `limits.memory: "8Gi"` on the component, **Then** the component container has both requests from the chart and the memory limit of 8Gi, and the sidecar, the init containers and the `Job` do not change.
3. **Given** a deployment with a stored resource override on `database`, **When** the operator submits the component without `resources`, or with `resources: null`, **Then** after the next reconciliation the `database` pods have the values of the deployment, the environment or the chart, and no value of the override remains.
4. **Given** the overrides of scenario 1, **When** the operator views the deployment through the GraphQL API or with `styrminctl deployments get`, **Then** each component shows its effective CPU and memory requests and limits, each value with its source: `environment`, `deployment` or `component`.
5. **Given** a deployment with resource overrides, **When** the operator scales a component with `styrminctl deployments scale`, or saves another change in the web UI, **Then** every stored resource override is unchanged, including `ephemeral_storage` and `extended` values.
6. **Given** a deployment without a resource override, in an environment that sets `scheduling.resources`, **When** the release that adds this feature reconciles it, **Then** this feature changes none of its pod specs.

---

### User Story 2 - Refuse invalid resource values before they are saved (Priority: P1)

An operator who enters an invalid quantity, or a request above a limit, gets an error when writing the value, not a failed rollout on the cluster.

**Why this priority**: A value that Kubernetes refuses makes the rollout fail after the write was accepted. With values coming from several levels, the operator cannot detect this by reading one configuration.

**Independent Test**: Submit each invalid case through the GraphQL API and check the error code, that the stored configuration is unchanged and that no reconciliation starts.

**Acceptance Scenarios**:

1. **Given** an environment with a CPU limit of `"1"`, **When** the operator sets `requests.cpu: "2"` on `database`, **Then** the write is refused with `RESOURCE_REQUEST_EXCEEDS_LIMIT`, which names the deployment, the component, the resource and both values, and nothing is saved.
2. **Given** a deployment that caps `task-worker` with `limits.cpu: "500m"`, **When** the operator updates its environment with `requests.cpu: "2"`, **Then** the environment update is refused with the same error code, naming that deployment and component, and no deployment is redeployed.
3. **Given** an environment, a deployment or a component, **When** the operator submits `"0"`, a negative value, a malformed quantity such as `"2Gib"`, or a memory value such as `"400m"`, **Then** the write is refused with `INVALID_RESOURCE_QUANTITY`.
4. **Given** a write that puts `cpu`, `memory` or `ephemeral-storage` under `extended`, **When** the operator submits it, **Then** it is refused.
5. **Given** a component that the application driver version does not declare, or one without a component container, **When** the operator adds or changes a resource override on it, **Then** the write is refused with `UNKNOWN_COMPONENT_RESOURCE_OVERRIDE` or `COMPONENT_CONTAINER_NOT_DECLARED`.

---

### User Story 3 - Fail `apply` on an unknown configuration key (Priority: P2)

An operator who misspells a key, or uses a key that does not exist, under `spec.config` in a `styrmin/v1` manifest gets a failure that names the key, instead of a success report.

**Why this priority**: In issue #382, a manifest with an unsupported key was reported as `1 updated, 0 failed` and stored nothing. This story is useful on its own, without resource overrides.

**Independent Test**: Apply manifests with unknown keys under `spec.config`, `spec.config.components[]` and `spec.config.components[].resources`, and check the report, the exit code and that nothing changed on the server.

**Acceptance Scenarios**:

1. **Given** a manifest with `spec.config.components[0].scheduling` or `spec.config.components[0].resources.limts`, **When** the operator runs `styrminctl deployments apply -f <file>`, **Then** the manifest is reported as failed with the full path of each unknown key, the command exits non-zero, and no deployment is created or changed from that manifest.
2. **Given** a manifest whose `resources.limits.extended` holds `nvidia.com/gpu: "1"`, **When** the operator applies it, **Then** the extended resource name is accepted, and an unknown key next to `extended` is still refused.
3. **Given** two manifests in one run, one of them with an unknown key, **When** the operator applies them, **Then** the valid manifest is applied, the other is reported as failed and the command exits non-zero.

---

### User Story 4 - View and edit component CPU and memory in the web UI (Priority: P3)

An operator views the effective resources of each component in the configuration summary of a deployment, and sets or clears CPU and memory requests and limits in the edit drawer.

**Why this priority**: The operator already edits replicas, image, `command` and `args` per component in the web UI. Resource overrides are usable through the API and manifests without this story.

**Independent Test**: Open a deployment where one component has `ephemeral_storage` and `extended` values, change CPU and memory on another component, save, and check the summary and the stored configuration.

**Acceptance Scenarios**:

1. **Given** a `database` override with `ephemeral_storage: "10Gi"` and `extended: {"nvidia.com/gpu": "1"}` set by a manifest, **When** the operator sets `limits.cpu: "500m"` on `task-worker` in the edit drawer and saves, **Then** `task-worker` gets the limit and the `database` override is stored unchanged.
2. **Given** a stored override on a component, **When** the operator empties its CPU and memory fields and saves, **Then** the CPU and memory values of the override are removed, and its `ephemeral_storage` and `extended` values are kept.
3. **Given** a stored override on a component that is orphaned or has no component container, **When** the operator opens the edit drawer, **Then** the override is shown read-only, marked as not applied, and the operator can remove it.
4. **Given** a component without a component container and without a stored override, **When** the operator opens the edit drawer, **Then** the drawer offers no resource fields for it.
5. **Given** a value that the write refuses, **When** the operator saves, **Then** the drawer shows the error with the component and the resource, and nothing is saved.
6. **Given** a change of CPU or memory only, **When** the operator reviews it in the edit drawer, **Then** the review lists each changed value and the operator can apply it.

---

### User Story 5 - Keep resource overrides through upgrades, clones and restores (Priority: P3)

An operator upgrades the application driver version, clones an environment or restores a backup without entering the resource values again.

**Why this priority**: These operations copy or replace the configuration of a deployment. An operator runs them less often than they set and view the values.

**Independent Test**: Run each operation on a deployment with a resource override, then check the stored configuration and the pods.

**Acceptance Scenarios**:

1. **Given** a resource override on a component, **When** the operator upgrades to an application driver version that removes the component or its component container, **Then** the upgrade succeeds, and the override stays stored, is reported as orphaned or not applicable, changes no pod, can be removed, and causes no other change to be refused. Applying a manifest that still holds it reports a warning.
2. **Given** an environment whose deployments have resource overrides, **When** the operator clones it, **Then** each counterpart deployment has the resource overrides of its source, including an override that is orphaned or not applicable.
3. **Given** a clone request whose environment config override puts a request above the limit of a component of a copied deployment, **When** the operator submits it, **Then** the clone is refused before any record or backup is created.
4. **Given** a backup taken while a resource override was set, and a later change of that override, **When** the operator restores the backup in place, **Then** the deployment has the override that it had when the backup was taken.
5. **Given** an environment backup whose environment configuration puts a request above the limit of a component, **When** the operator restores the environment, **Then** the restore runs, and the deployment in conflict reports a failed rollout.

### Edge Cases

- A component gets a limit, and no request from any level or from the chart. Kubernetes then sets the request to the limit, unless the cluster applies a default request ([Kubernetes documentation](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)), and the scheduler reserves that amount for each pod.
- The chart sets a memory request of 4Gi and the operator sets only a memory limit of 2Gi. The write is accepted, because the chart is not rendered at write time. Kubernetes refuses the workload and the deployment reports the failure.
- An extended resource has a request below its limit. The write is accepted. Kubernetes requires the two to be equal when both are set ([same page](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)), so the rollout fails.
- The application driver declares a container name that the chart does not render. The rollout fails with `COMPONENT_CONTAINER_NOT_FOUND` and no container is added.
- Resource injection is turned off with `scheduling.inject.resources: false`. Overrides are stored and reported as not applied.
- A component is stopped. Its override is kept and applies to its pods when the operator starts it.
- A component has several replicas. Each pod gets the values.
- An override with no value left, such as empty `requests` and `limits`, is the same as no override.
- An application driver declares no components. A resource override is refused as an unknown component, and the `scheduling.resources` of the environment and the deployment apply as they do today.
- A value stored before this feature breaks a new rule, such as a request of `"0"` or a request above a limit. The operator can still view the environment and the deployment. A write that submits that value again is refused (FR-006), and so is a write whose comparison finds a request above a limit (FR-007), even when the write changes something else. The error names the value.
- A value is accepted and keeps a pod from becoming Ready, such as a request larger than any node can provide or a memory limit that is too small. For a `StatefulSet` with the default `OrderedReady` pod management, such as `cache`, `message-queue` and `task-manager-db` in `infrahub-enterprise` 4.19.2, Kubernetes does not replace that pod when the operator clears the value ([forced rollback](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/#forced-rollback)). The operator deletes the pod. Stopping and starting the component is expected to work too, and [quickstart scenario 8](./quickstart.md#scenario-8-recover-a-statefulset-pod-that-kubernetes-does-not-replace) verifies it.
- `apply` refuses `spec.config.name` and `spec.config.parameters` when it creates a deployment, because they are dropped today, and accepts them when it updates one.
- A manifest writes a field under both of its names, such as `env_vars` and `envVars`. `apply` refuses it, because one of the two values is dropped today.

## Requirements *(mandatory)*

### Functional Requirements

FR-001 to FR-012 keep the numbers of the PRD. FR-013 to FR-017 come from the decisions listed under Assumptions.

- **FR-001**: Platform operators MUST be able to set, change and clear a resource override, `components.<name>.resources`, with `requests` and `limits` for `cpu`, `memory`, `ephemeral_storage` and `extended`. They MUST be able to do this when they create a deployment, update it or change its application driver version, through the GraphQL API, the Python SDK and `styrminctl deployments apply`.
- **FR-002**: For each resource key, the effective value MUST be the first one set in this order:
  1. the resource override of the component;
  2. the default of the application driver for the component, when it declares one;
  3. the `scheduling.resources` of the deployment;
  4. the `scheduling.resources` of the environment.

  A key that none of them sets keeps the value of the Helm chart.
  - Read views MUST give each effective value its source: `component` for the first two, `deployment` or `environment` for the others.
  - In the GraphQL API, `Deployment.resolvedScheduling` MUST return these values and sources, and `Deployment.componentResources` MUST return each stored override with `isOrphaned` and `isApplicable`.
  - The context that application driver templates read MUST hold the same effective values.
- **FR-003**: On a component with a resource override, the effective values MUST be set on the component container only, in its `Deployment` and `StatefulSet` workloads. The other containers and the init containers of those workloads MUST keep the values of the chart. A resource override MUST NOT change the `Job`, `CronJob` and `DaemonSet` workloads that have the component's label.
- **FR-004**: On a component with a resource override, a value that the chart sets for a key that no level sets MUST remain. When resource injection is turned off for a component, its resource values MUST NOT be applied to its pods.
- **FR-005**: Adding or changing a resource override MUST be refused when the target application driver version does not declare the component (`UNKNOWN_COMPONENT_RESOURCE_OVERRIDE`) or declares no component container for it (`COMPONENT_CONTAINER_NOT_DECLARED`). Removing an override, or submitting it unchanged, MUST be accepted.
- **FR-006**: Every resource quantity submitted in a write, on an environment, a deployment or a component, MUST be a well-formed Kubernetes quantity greater than zero. A `memory` or `ephemeral_storage` quantity MUST NOT use the suffix `n`, `u` or `m`, an `extended` quantity MUST be a whole number, and `extended` MUST NOT contain `cpu`, `memory` or `ephemeral-storage`. A write that breaks one of these rules MUST be refused with `INVALID_RESOURCE_QUANTITY` before anything is saved.
- **FR-007**: A request MUST NOT be above the limit of the same resource, compared across unit forms (millicores and decimals, binary and SI suffixes, scientific notation). A write that breaks this rule MUST be refused with `RESOURCE_REQUEST_EXCEEDS_LIMIT` before anything is saved or rolled out, naming the resource, both values and, when there is one, the deployment and the component. The rule applies:
  - to the values of one level, including when an environment is created;
  - to the effective values of each component when a deployment is created, updated or moved to another application driver version;
  - to every deployment of an environment that is not deleted or being deleted, when the environment is updated.

  For a component with an applied override, the comparison also runs on the values without the override, which its `Job`, `CronJob`, `DaemonSet` and `ReplicaSet` workloads get. The comparison of effective values leaves out the values that are not applied to any pod (FR-004, FR-008).
- **FR-008**: A stored override whose component or component container a later application driver version removes MUST be kept, MUST change no pod, MUST be reported as orphaned or not applicable, MUST be removable, and MUST NOT cause another change to be refused. `styrminctl deployments apply` MUST warn when a manifest submits such an override.
- **FR-009**: `styrminctl deployments apply` and the manifest loader of the Python SDK MUST refuse an unknown key at any depth under `spec.config`. Resource names under `extended` MUST be accepted as they are. The refusal MUST name the full path of every unknown key and MUST happen before any change on the server for that manifest, and the command MUST exit non-zero.
- **FR-010**: Operators MUST be able to view, in the configuration summary of the web UI, the effective resources of each component, their source and whether they are applied. They MUST be able to set and clear CPU and memory requests and limits per component in the edit drawer.
- **FR-011**: Clearing a resource override, by leaving it out or setting it to `null`, MUST return the component's pods at the next reconciliation to the values of the driver default, the deployment, the environment or the chart. An environment clone MUST copy resource overrides to the counterpart deployments, orphaned and not applicable ones included: creating a counterpart MUST NOT refuse a value that the source deployment holds (FR-005, FR-006). An in-place restore MUST return the overrides that the deployment had when the backup was taken.
- **FR-012**: A component without a resource override, and a deployment whose application driver declares no components, MUST get the same pod resources as before this feature.
- **FR-013**: An action that sends the component list of a deployment again for the operator, such as saving in the web UI or `styrminctl deployments scale`, MUST keep every resource override that the operator did not change, including `ephemeral_storage` and `extended` values. This holds for the web UI, the SDK and `styrminctl` of this release or later (decision 17).
- **FR-014**: `styrminctl deployments get` MUST show the effective resources of each component with their source, and MUST mark the stored overrides that are not applied.
- **FR-015**: An environment clone that would create a deployment breaking FR-007 MUST be refused before it creates any record or backup.
- **FR-016**: An environment restore MUST NOT be refused because the restored environment values conflict with a resource override. The deployment in conflict MUST report the failed rollout.
- **FR-017**: `styrminctl deployments create`, `update` and `update-version` MUST refuse an unknown key under `components[].resources` in their `--config` payload, before any change on the server.

### Key Entities

- **Resource override**: The CPU, memory, ephemeral storage and extended resource requests and limits that a deployment sets for one of its components. It is part of the configuration of the deployment, next to the component's env vars, image override, container override and replica override.
- **Component container**: The container that the application driver declares for a component. A resource override applies to it.
- **Effective resources**: The requests and limits that the levels set for a component, each with its source and whether it is applied.
- **Scheduling resources of an environment or a deployment**: The `scheduling.resources` values from which a component takes the keys that its override does not set.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: An operator can deploy `infrahub-enterprise` with a different CPU and memory size per component in one manifest, without changing the application driver, and 100 % of the targeted pods have the requested values.
- **SC-002**: An operator can cap the CPU of `task-worker` alone, and the pod specs of every other component stay the same.
- **SC-003**: 100 % of writes and manifests with an invalid quantity, `cpu`, `memory` or `ephemeral-storage` under `extended`, a request above a limit (both set in Styrmin) or an unknown manifest key are refused before anything changes on the cluster. The error names the component and field, or the path of the key.
- **SC-004**: For every component, an operator can read each effective resource value and its source in the GraphQL API, the CLI and the web UI.
- **SC-005**: After an operator clears an override, 100 % of the component's pods have the values of the next level or of the chart after the next reconciliation. The exception is a `StatefulSet` pod that is not Ready and that Kubernetes does not replace (see Edge Cases).
- **SC-006**: No stored resource override is lost or changed by a web UI save or a scale command that did not target it, with an SDK and `styrminctl` of this release or later.
- **SC-007**: No pod of a deployment without a resource override restarts because of this feature.

## Assumptions

### Decisions on points that the PRD did not settle

1. Only components with a resource override use the new rules (FR-003, FR-004, FR-012).
   - Today, the `scheduling.resources` of an environment or a deployment [replace the whole `resources` block of the first container](../../backend/styrmin_backend/agent/service/kubernetes/resources/blocks/patches.py), in [every workload that has the component's label](../../backend/styrmin_backend/agent/service/kubernetes/resources/builders/application.py), `Job` workloads included.
   - Using the new rules for every component with a component container would change and restart the pods of existing deployments. The PRD states that existing deployments see no change.
   - This narrows one implementation decision of the PRD, which stops today's injection for every component with a component container. In this specification, it stops only for the `Deployment` and `StatefulSet` workloads of components with a resource override.
   - When a component gets its first override, chart values that today's injection removes come back for the keys that no level sets. Clearing the override removes them again.
   - With a first override, the values of the environment and the deployment also move from the first container to the component container. When these are two containers, the first one gets the chart values back.
2. "Effective resources" means the values that the levels set. Values that only the chart sets are not listed in the read views, because the chart is not rendered to read them.
3. When resource injection is turned off, an override is reported as not applied. The PRD describes "not applicable" only for removed components and missing component containers.
4. Values that are not applied to any pod take no part in the request and limit comparison of effective values, so that a value without effect on the cluster never refuses a write. The write that makes such a value apply again, for example turning injection on or changing the application driver version, is checked. The values without the override of a component count as applied, even when the chart renders no `Job`, `CronJob`, `DaemonSet` or `ReplicaSet` for it, because Styrmin does not render the chart when a value is written.
5. A request above a limit that was stored before this feature refuses the next checked write, even one that changes something else. The PRD checks the whole effective result, and Kubernetes already refuses such values when they are applied.
6. The `scheduling.resources` of an environment or a deployment [accept `"0"` and negative quantities today](../../python_sdk/src/styrmin_sdk/driver_format/context/models/config.py). The new rule applies to what a write submits. Stored values load unchanged and no data is migrated.
7. `cpu`, `memory` or `ephemeral-storage` under `extended` is refused with `INVALID_RESOURCE_QUANTITY`, like an invalid quantity.
8. The request and limit comparison also runs on the values of a new environment, so that an operator cannot create an environment in which deployments are refused. The PRD names only environment updates. A cluster configuration takes no `scheduling`, so there is no cluster level.
9. An environment clone whose config override creates a conflict is refused before anything is created, as the clone [already does for affinity terms](../../CONTEXT.md) that name a deployment it does not copy.
10. An environment restore is not refused for a resource conflict, because a refusal would delay the recovery of data. The deployment in conflict reports a failed rollout, as for a conflict with a chart value.
11. The PRD says that restores keep resource overrides. A restore returns the override captured with the backup, which replaces later changes, [as for the rest of the deployment configuration](../../backend/styrmin_backend/services/deployment.py).
12. `styrminctl deployments get` is the CLI read view. The success criteria of the PRD name the CLI, but none of its requirements names a command.
13. FR-013 is delivered with User Story 1, not with User Story 4. A web UI save and `styrminctl deployments scale` both send the whole component list and would otherwise remove overrides.
14. In a run with several manifests, only the manifest with the unknown key fails, as `apply` already does for other manifest errors. The command can read from the server before the check, but changes nothing for that manifest. Unknown keys outside `spec.config` are [already refused today](../../python_sdk/src/styrmin_sdk/models/deployment_manifest.py).
15. A manifest that passes today with an unknown key under `spec.config` starts to fail. This is intended, and the changelog announces it as a change in behavior.
16. The web UI offers the resource fields in the edit drawer only. [The deploy form offers replicas per component](../../frontend/src/pages/deployments/DeployFormPage.tsx) today, but the PRD names only the drawer and the summary.
17. A server, an agent, an SDK or a `styrminctl` of an earlier release does not handle resource overrides:
    - a server or an agent [cannot read a configuration that holds a new key](../../python_sdk/src/styrmin_sdk/driver_format/context/models/config.py), so it cannot read one that holds a resource override;
    - an SDK or a `styrminctl` [leaves `resources` out of the component list that it sends](../../python_sdk/src/styrmin_sdk/resources/deployments.py), so `scale` and `apply` remove the stored overrides and report success.

    The platform operator upgrades the server, the agents, the SDK and `styrminctl` before setting the first override. Before going back to an earlier release, the platform operator clears the overrides and waits until the new instance of each of these deployments is active, because the server also reads the context of the active instance. Deployments without an override are not affected.
18. A `memory` or `ephemeral_storage` quantity with the suffix `n`, `u` or `m` is refused, although Kubernetes accepts it. `400m` of memory is 0.4 bytes, which the [Kubernetes documentation](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/) names as a likely typing mistake.
19. When an accepted value keeps a pod from becoming Ready and Kubernetes does not replace that pod after the value is cleared, the operator recovers it. Styrmin does not delete pods. SC-005 states this exception.
20. FR-017 adds the unknown key check to the `--config` payloads, for `components[].resources` only. Without it, a misspelled key leaves an override without a value, which removes the stored override. The key is new, so no existing script uses it.
21. `apply` refuses a field written under both of its names. FR-009 does not require it.
22. A clone copies the configuration of each deployment as it is, as the PRD states, orphaned and not applicable overrides included.

### Assumptions taken from the PRD

- Every application driver in `driver/examples` declares a component container for each of its components (checked on 2026-12-30). A component of another driver without one gets no resource override.
- With a memory limit on its container, Neo4j sizes its heap and page cache within that limit, without a change to the Helm chart. This is not verified here, and the plan must verify it, because a Neo4j that ignored the limit would be killed when it reached it.
- The permissions that already allow writing a deployment or an environment also allow setting resource values.

### Tests and documents required before the feature is complete

- An end-to-end test on a real cluster, extending the existing scheduling or component override tests, observed to pass ([Constitution §V](../../dev/constitution.md)).
- Propagation tests from the GraphQL API to the database for the new and changed fields ([Constitution §V](../../dev/constitution.md)).
- Documentation ([Constitution §VII](../../dev/constitution.md)):
  - public and developer documentation, which includes the upgrade order and the steps to go back of decision 17, and how to recover a `StatefulSet` pod that Kubernetes does not replace;
  - a new ADR;
  - a changelog fragment;
  - `CONTEXT.md`: add "Resource override", and update "Component overrides" and "Component container".

## Out of Scope

- Other per-component `scheduling` settings: affinity, tolerations, topology spread, runtime class and `inject` toggles.
- Creating or enforcing `ResourceQuota` or `LimitRange`, and checking node capacity.
- Removing a request or limit that the Helm chart sets.
- Resource overrides for init containers, sidecars, `Job`, `CronJob` and `DaemonSet`.
- Changes to application drivers or their Helm charts.
- Editing `ephemeral_storage` or `extended` values in the web UI.
- Resource fields in the deploy form of the web UI.
- Cloning an environment with different per-component resources than the source (issue [#666](https://github.com/opsmill/styrmin/issues/666)).

## Governance Gates Crossed

- [x] GraphQL schema modifications: a `resources` field on the component input, and a read of the resource override of each component.
- [ ] Database schema or migration changes: none.
- [ ] New dependencies: none.
- [ ] CI/CD workflow changes: none.
- [ ] Authentication or authorization changes: none.

## Related Material

- Issue [#382](https://github.com/opsmill/styrmin/issues/382), its [PRD](https://github.com/opsmill/styrmin/issues/382#issuecomment-8215428242) and the [sandbox CPU report](https://github.com/opsmill/styrmin/issues/382#issuecomment-7800283951)
- Decisions on configuration and merging:
  - [ADR-029](../../dev/adr/0029-config-additions-via-baseconfigsection-no-migration.md)
  - [ADR-032](../../dev/adr/0032-resourcespec-first-class-plus-extended-map.md)
  - [ADR-033](../../dev/adr/0033-scheduling-merge-semantics.md)
  - [ADR-035](../../dev/adr/0035-post-render-injection-toggles-and-kind-list.md)
  - [ADR-036](../../dev/adr/0036-scheduling-provenance-map.md)
- Decisions on component overrides:
  - [ADR-057](../../dev/adr/0057-post-render-component-overrides.md)
  - [ADR-058](../../dev/adr/0058-image-overrides-and-component-container-guard.md)
  - [ADR-069](../../dev/adr/0069-container-command-args-by-post-render.md)
  - [ADR-070](../../dev/adr/0070-replica-overrides-and-retired-parameters.md)
- Decision on environment clones: [ADR-056](../../dev/adr/0056-environment-clone-record-and-cross-target-restore.md)
- Earlier specifications:
  - [pod scheduling configuration](../archive/001-pod-scheduling-config/spec.md)
  - [environment clone](../archive/010-environment-clone/spec.md)
  - [post-render env vars](../archive/017-post-render-env-vars/spec.md)
  - [component image overrides](../archive/018-component-image-overrides/spec.md)
  - [post-render container overrides](../archive/022-post-render-container-overrides/spec.md)
  - [per-component replicas](../archive/023-per-component-replicas/spec.md)
  - [service ingress override](../033-service-ingress-override/spec.md)
