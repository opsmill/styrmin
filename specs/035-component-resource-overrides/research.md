# Research: Per-component CPU and memory resource overrides

**Date**: 2026-12-30 | **Spec**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md)

Each section records one decision, the reasons for it and the alternatives. Statements under **Not verified** were not checked.

## Neo4j sizes its heap and page cache within a container memory limit

**Decision**: Change neither the application driver nor its Helm chart. Document that a memory limit on the `database` component of `infrahub-enterprise` also changes the heap and page cache sizes of Neo4j.

**Rationale**: The spec asked for this to be verified ([assumptions taken from the PRD](./spec.md#assumptions-taken-from-the-prd)). With the configuration files that the chart renders, Neo4j computed its sizes from the memory limit of the container, not from the memory of the machine.

- The `infrahub-enterprise` chart 4.19.2 requests 2 CPU and 4Gi for Neo4j, sets no limit, and sets neither `server.memory.heap.max_size` nor `server.memory.pagecache.size` (rendered with `helm template`). A comment in the chart says that no limit is set "so Neo4j can burst above its requested memory instead of being OOMKilled".
- Measurement with the `neo4j:2026.05.0` image (Community edition), Docker 29.9.3 with cgroup v2 on a virtual machine with 40 GiB, and the configuration files of the chart:

| Container memory limit | Maximum heap | Page cache | Total memory that Neo4j reports |
|---|---|---|---|
| 2 GiB | 512 MiB | 768 MiB | 2 GiB |
| 4 GiB | 1 GiB | 1.5 GiB | 4 GiB |
| 8 GiB | 2 GiB | 3 GiB | 8 GiB |
| no limit | 10 GiB | 15 GiB | 40 GiB |

- With a 2 GiB limit, 3,000,000 nodes (3.1 GB on disk) were loaded without an out-of-memory kill. A query that needed more memory than Neo4j had failed with the Neo4j error `51N72`, and the server kept running.
- The Styrmin backup of Neo4j runs `neo4j-admin database backup` in the Neo4j container ([hooks.py](../../backend/styrmin_backend/agent/service/kubernetes/velero/hooks.py)). The Java process of `neo4j-admin` takes a maximum heap of 25 % of the limit, next to the server, whose heap and page cache can reach 62.5 % of the limit.

**Not verified**:

- APOC procedures and concurrent clients.

**Alternatives considered**: Set the heap and page cache sizes from the resource override. This needs a change to the driver or the chart, which is out of scope.

### A backup under a 2 GiB limit stopped the database container, until `neo4j-admin` was given less memory

Checked on 2026-12-30 with [scenario 7](./quickstart.md#scenario-7-back-up-infrahub-enterprise-with-a-database-memory-limit), on the local demo (vCluster with Kubernetes v1.36.0, node with 18 CPUs and 40 GiB) with `infrahub-enterprise` 1.6.0, chart 4.19.2 and `neo4j:2026.05.0-enterprise`. The chart accepts the Neo4j Enterprise license (`NEO4J_ACCEPT_LICENSE_AGREEMENT`).

- In a Kubernetes pod with the Enterprise edition, Neo4j computed the same sizes as above: a maximum heap of 512 MiB and a page cache of 768 MiB.
- With an almost empty database, the backup completed and no container was stopped.
- With 3,000,000 more nodes (3.8 GB on disk) and a full page cache, the kernel stopped the container for lack of memory during `neo4j-admin database backup`, and the backup ended `PartiallyFailed`. At that moment the server held 1,574 MiB and the two Java processes of `neo4j-admin` 511 MiB.
- A smaller heap alone was not enough. Run from a second pod, the backup used up to 785 MiB with the defaults and 665 MiB with `HEAP_SIZE=128m`. With `HEAP_SIZE=128m` and `-XX:ActiveProcessorCount=2` it used about 405 MiB, because Java then starts threads for 2 CPUs instead of the 18 of the node.
- Change in `hooks.py`: when the container has a memory limit, the backup command sets `HEAP_SIZE` to one sixteenth of the limit and adds `-XX:ActiveProcessorCount=2` to `JAVA_TOOL_OPTIONS`. A `HEAP_SIZE` or an `ActiveProcessorCount` that the container already sets is kept. Without a limit, the command runs as before. [`HEAP_SIZE`](https://neo4j.com/docs/operations-manual/current/backup-restore/online-backup/) is the documented way to set the heap of a backup.
- After the change, the same backup through Velero completed (22.7 MB), no container was stopped, and the container used at most 1,990 MiB of its 2,048 MiB.
- The restore of that backup with the same limit completed, returned the 3,000,000 nodes and stopped no container. The restore command is not changed.
- Loading the nodes with `cypher-shell` started inside the database container also stopped the container, because a command started there shares its memory limit.

**Not verified**:

- A backup under a 2 GiB limit while clients write. The margin was 58 MiB, so the server can use enough more memory for the container to be stopped again.
- Limits other than 2 GiB.
- A large database: the Java heap that its backup needs, and whether the backup with 2 CPUs ends within the 600 seconds of the hook.
- A node with cgroup v1. The command reads the limit of cgroup v2 only, and runs as before there.
- A restore into a server that already holds a full page cache.

## The override is applied to the component container by the existing component container patch

**Decision**: Add `resources` to the strategic merge patch that names the component container ([`ContainerMergePatch`](../../backend/styrmin_backend/agent/service/kubernetes/resources/blocks/patches.py)), for `Deployment` and `StatefulSet` workloads. The existing guard that follows it fails the rollout with `COMPONENT_CONTAINER_NOT_FOUND` when the chart renders no container of that name.

**Rationale**:

- A merge by container name reaches the declared container at any position, so no other container changes (FR-003).
- A key that the patch does not name keeps the value of the chart (FR-004).
- Env vars, image overrides and `command` and `args` overrides already use this patch ([ADR-057](../../dev/adr/0057-post-render-component-overrides.md), [ADR-069](../../dev/adr/0069-container-command-args-by-post-render.md)).
- A check with `kubectl kustomize` (kustomize 5.8.1) showed that the patch:
  - merges `cpu`, `memory`, `ephemeral-storage` and extended resource names one by one;
  - keeps the chart keys that it does not name;
  - works when the container has no `resources`;
  - leaves sidecars, init containers and `Job` workloads unchanged.

**Not verified**: The kustomize library inside the Flux helm-controller v1.7.1. The end-to-end test covers it.

**Alternatives considered**:

- Today's JSON6902 `replace` of `containers/0/resources`. It replaces the whole block, so chart values disappear, and it targets the first container instead of the declared one.
- A second patch type only for resources. Two patches would name the same container for the same purpose.

## Workloads that the override does not change keep today's injection

**Decision**: For a component with an applied override:

- its `Deployment` and `StatefulSet` workloads get no `ResourcesPatch`;
- its `Job`, `CronJob`, `DaemonSet` and `ReplicaSet` workloads get the same `ResourcesPatch` as today, with the values computed without the override.

A component without an applied override gets today's patches.

**Rationale**: FR-003 and FR-012. FR-003 names `Job`, `CronJob` and `DaemonSet`. A `ReplicaSet` that a chart renders on its own also keeps today's injection, because [decision 1 of the spec](./spec.md#decisions-on-points-that-the-prd-did-not-settle) limits the change to `Deployment` and `StatefulSet`.

**Difference with the PRD**: The [PRD](https://github.com/opsmill/styrmin/issues/382#issuecomment-8215428242), under its implementation decisions, stops today's injection for every component with a component container. The spec stops it only for components with an override, so that existing deployments do not change. The PRD reviewer has not confirmed this yet.

**Consequence to document**: The first override on a component brings back chart values that today's injection removes, for the keys that no level sets (decision 1). One example in `infrahub-enterprise` 4.19.2:

- The chart gives `task-manager` a memory limit of 1Gi.
- In an environment with a memory request above 1Gi, today's injection removes that limit.
- A CPU limit set on `task-manager` alone brings the 1Gi limit back. Kubernetes then refuses the workload because the request is above the limit.
- The write check cannot detect this, because Styrmin does not render the chart when the value is written.

**Alternatives considered**:

- Apply the override to every workload of the component. This contradicts FR-003.
- Remove today's injection from every workload of a component with an override. This changes `Job` pods, which the override must not change.
- Use the merge for every component with a component container. This restarts the pods of existing deployments (decision 1).

## The driver context holds the effective values and the values without the override

**Decision**:

- `components.<name>.scheduling.config.resources` holds the effective values. The override is merged on top of the application driver default, the deployment and the environment, with the source `component`. It is merged only when the component has a component container.
- A new field, `components.<name>.resource_override`, is present only when the override is applied, which means all of these:
  - the override holds at least one value;
  - the component has a component container;
  - resource injection is on.
- `resource_override.values_without_override` holds the values that the other workloads of the component keep.
- Both additions are absent for a component without an override.
- One function merges the values of a component for the driver context and for `Deployment.resolvedScheduling`. Today they are computed separately ([context.py](../../backend/styrmin_backend/services/context.py), [model.py](../../backend/styrmin_backend/api/definitions/deployment/model.py)), and the context skips a component when the environment, the deployment and the application driver set no scheduling. An override alone must be enough.

**Rationale**:

- FR-002 requires that driver templates read the effective values.
- The patch builder needs the values without the override. They cannot be computed back from the effective values, because an override replaces values key by key.
- The context of a deployment without an override stays the same as today. Its pods do not restart (SC-007), and an agent of an earlier release can still read it.

**Alternatives considered**:

- The agent computes the values without the override from `instance.config.scheduling` and the component configuration of the driver. This repeats the merge in the agent and reads raw driver configuration again.
- `scheduling` keeps today's values and only the new field holds the effective values. Templates that read `scheduling` would then not see the effective values (FR-002).

## The override is stored in the deployment configuration, without a database migration

**Decision**: Store `DeploymentConfig.components.<name>.resources` with the existing type `ResourceRequirements`: `requests` and `limits`, each with `cpu`, `memory`, `ephemeral_storage` and `extended`. An override that holds no value is treated as unset and is not stored.

**Rationale**: The configuration is a JSON column, so no Alembic revision is needed ([ADR-029](../../dev/adr/0029-config-additions-via-baseconfigsection-no-migration.md)). Leaving out an unset key lets an earlier release read a configuration without an override, as the replica override already does ([config.py](../../python_sdk/src/styrmin_sdk/driver_format/context/models/config.py)).

**Consequence**: A server or an agent of an earlier release cannot read a configuration that holds `resources`, because the component block refuses unknown keys. Operators upgrade the agents before they set the first override (decision 17).

## Quantities are checked when written, with the Kubernetes grammar

**Decision**:

- The write checks use a strict parser of the Kubernetes quantity grammar, in a new `resources` package of the shared validators in the SDK (`driver_format/context/validation`), as the PRD places it. It accepts the suffixes `n`, `u`, `m`, `k`, `M`, `G`, `T`, `P`, `E`, `Ki`, `Mi`, `Gi`, `Ti`, `Pi`, `Ei`, an exponent such as `e3`, or no suffix.
- A submitted quantity must be greater than zero (FR-006).
- A submitted `memory` or `ephemeral_storage` quantity with the suffix `n`, `u` or `m` is refused (decision 18). `400m` is 0.4 bytes, which the [Kubernetes documentation](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/) names as a likely typing mistake for `400Mi` or `400M`.
- A submitted `extended` quantity that is not a whole number, such as `0.5` or `1500m`, is refused (FR-006), because the Kubernetes API server [allows only whole numbers for extended resources](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/). `3000m` and `3Ki` are whole numbers and are accepted.
- Requests and limits are compared as decimal numbers (FR-007): `1000m` equals `1`, and `1Gi` is above `1G`.
- The model that loads stored configurations keeps its current pattern.

**Rationale**:

- The pattern that validates values today accepts `1K`, `0` and `-1` ([config.py](../../python_sdk/src/styrmin_sdk/driver_format/context/models/config.py)).
- A check with `kubectl set resources --local` (kubectl 1.36.1):
  - refuses `1K`, `1ki`, `2Gib` and `1e3Gi`;
  - reads `.5`, `5.`, `+1`, `1n`, `1u`, `1e3`, `1E3`, `1E`, `1Ei` and `0.0001`.
- A stricter loading model would stop a stored value from loading (decision 6).
- No installed dependency parses quantities: `kubernetes-asyncio` ships no quantity module.

**Alternatives considered**: Add the `kubernetes` client library for its quantity parser. This adds a dependency for one function.

## Write checks run before anything is saved

**Decision**: Run these checks in each write.

| Write | Quantities checked | Request against limit, one level | Request against limit, effective values |
|---|---|---|---|
| Create an environment | environment values | environment values | not run, there is no deployment |
| Update an environment | environment values | environment values | every deployment of the environment that is not deleted or being deleted |
| Create a deployment | deployment values and each override | deployment values and each override | every component |
| Update a deployment | deployment values and each override | deployment values and each override | every component |
| Change the application driver version | the submitted configuration, when one is submitted | the submitted configuration, when one is submitted | every component of the target version, with the configuration that will be in effect |
| Clone an environment | the configuration override of the clone | environment values of the clone | every deployment that the clone would create, before any record or backup |
| Restore an environment or a deployment | not run | not run | not run (FR-016) |

The error codes are checked in this order:

1. `UNKNOWN_COMPONENT_RESOURCE_OVERRIDE` or `COMPONENT_CONTAINER_NOT_DECLARED`;
2. `INVALID_RESOURCE_QUANTITY`;
3. `RESOURCE_REQUEST_EXCEEDS_LIMIT`.

The first two checks run before the Pydantic validation, so that a malformed quantity returns `INVALID_RESOURCE_QUANTITY` and not `INVALID_CONTEXT`.

For the comparison of effective values:

- a driver without components is compared on the merged environment and deployment values, without a component name;
- for a component with an applied override, the values without the override are compared too, because its `Job`, `CronJob`, `DaemonSet` and `ReplicaSet` workloads get them (decision 4);
- values that reach no pod are left out: resource injection is off, or the override is on a component without a component container (decision 4). The comparison of the values of one level does not look at injection;
- a stored value that the strict parser cannot read is refused with `INVALID_RESOURCE_QUANTITY`, which names it and the deployment.

An environment clone creates each counterpart through the same function as a new deployment ([clone.py](../../backend/styrmin_backend/workflows/templates/clone.py)). The creation takes the captured configuration as the stored one, so `UNKNOWN_COMPONENT_RESOURCE_OVERRIDE`, `COMPONENT_CONTAINER_NOT_DECLARED` and `INVALID_RESOURCE_QUANTITY` do not refuse what the source holds (FR-011, decision 22). Without this, an override that is orphaned or not applicable would count as added, and the counterpart would fail.

**Rationale**: FR-005 to FR-008 and FR-015. The existing override checks run at the same points ([deployment.py](../../backend/styrmin_backend/services/deployment.py)).

**Alternatives considered**: Compare only effective values. This misses invalid values in an environment that has no deployment yet (decision 8).

## Concurrent environment and deployment updates can store a request above its limit

**Finding** (critique [E6](./critiques/critique-20261230-093815.md), checked during the implementation): `updateEnvironment` and `updateDeployment` can run at the same time, and each can pass its check against the value that the other one is replacing.

- Neither write locks a row that the other one reads ([environments.py](../../backend/styrmin_backend/services/environments.py), [deployment.py](../../backend/styrmin_backend/services/deployment.py)).
- Reproduced on 2026-12-30 with a temporary test on PostgreSQL 16 at the `READ COMMITTED` isolation level, both writes held between their checks and their commits:
  - the environment update set `requests.cpu: "2"`;
  - the deployment update set an override with `limits.cpu: "1"`;
  - both were accepted, and the stored values break FR-007.
- `deploy` and `updateDeploymentVersion` read the environment in the same way. They were not reproduced.

**Consequence**: the next write of the environment or of the deployment is refused with `RESOURCE_REQUEST_EXCEEDS_LIMIT`, even when it changes something else, until one of the two values changes.

**Decision**: no lock is added, because adding one needs a decision that is not taken yet. One possibility, not tested, is that the writes of an environment and of its deployments lock the environment row (`SELECT … FOR UPDATE`) until they commit.

## `apply` finds unknown keys with the existing strict input check

**Decision**:

- Run [`validate_input_strict`](../../python_sdk/src/styrmin_sdk/_input_checks.py) on `spec.config` before the mutation of each manifest, where the SDK builds the input: against `DeploymentConfigInput` when the deployment is created, and against `UpdateDeploymentInput` when it is updated. Check each service name override row against `ServiceNameOverride`.
- Report the full path of every unknown key, such as `spec.config.components[0].resources.limts`.
- Keys inside fields typed as free JSON are accepted: `extended`, ingress `annotations`, `matchLabels` and parameter values.
- Not required by FR-009 (decision 21): refuse a field written under both of its names, such as `env_vars` and `envVars`, because one of the two is dropped today.
- `styrminctl deployments create`, `update` and `update-version` check `components[].resources` of their `--config` payload in the same way (FR-017). Their input models drop an unknown key without a message today, checked by running `model_validate` on a component with the key `limts`.

**Rationale**:

- The PRD names this function. It already checks cluster configuration updates.
- The generated models ignore unknown keys (checked in this repository), and the server cannot see a key that the SDK drops.
- The generated models follow the GraphQL schema, so a new field needs no second list.
- Both `apply()` and `apply_files()` build the input through these two functions, and both run them before any change on the server.

**Consequence**: `spec.config.name` and `spec.config.parameters` are refused when a deployment is created, because `DeploymentConfigInput` has neither and they are dropped today. An update still accepts them. No manifest in the repository uses them.

**Alternatives considered**:

- Check in the manifest loader, before the SDK knows whether it creates or updates. One field list would then refuse keys that an update honors today, or accept keys that a creation drops.
- Refuse extra keys in the base class of the generated models. Every generated request model and response model shares that class.

## Actions that send the component list again include the override

**Decision**: Add `resources` in the two places that turn the stored component list back into input:

- the SDK function `_stored_component_inputs`, which `styrminctl deployments scale` uses ([deployments.py](../../python_sdk/src/styrmin_sdk/resources/deployments.py));
- the web UI function `componentsDictToList`, which the save of the configuration drawer uses ([deployment-input.ts](../../frontend/src/lib/deployment-input.ts)).

**Rationale**: FR-013. Both actions replace the whole component list. The upgrade dialog of the web UI sends no configuration, so the server keeps the stored one.

**Consequence**: An SDK or a `styrminctl` of an earlier release sends no `resources`, so its `scale` and `apply` remove the stored overrides. The server does not read the version of a client, so it cannot refuse them. Platform operators upgrade these clients before they set the first override (decision 17).

**Alternatives considered**: Make the server keep an override that an update leaves out. Leaving it out is how an operator clears it (FR-011).

## The review before apply lists resource changes

**Decision**: The configuration diff of the web UI ([config-diff.ts](../../frontend/src/lib/config-diff.ts)) lists each changed value as `components[<name>].resources.requests.<key>` or `limits.<key>`, in the component overrides section.

**Rationale**: The edit drawer counts pending changes from this diff, and both footer buttons are disabled when the count is zero ([DrawerFooter.tsx](../../frontend/src/components/deployment/configuration/DrawerFooter.tsx)). The diff compares env vars, image, replicas, `command` and `args` today. The impact rule for `components[*].resources.**` already exists ([impact-rules.ts](../../frontend/src/lib/impact-rules.ts)).

## A `StatefulSet` pod that is not Ready is not replaced when a value is cleared

**Decision**: Do not delete pods from Styrmin. Document how the operator recovers (decision 19), and verify it during implementation.

**Rationale**:

- With the default `OrderedReady` pod management, the `StatefulSet` controller of Kubernetes 1.36.1 does not continue a rolling update while a pod is not Running and Ready ([controller source](https://github.com/kubernetes/kubernetes/blob/v1.36.1/pkg/controller/statefulset/stateful_set_control.go)). The Kubernetes documentation calls this a [forced rollback](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/#forced-rollback).
- In `infrahub-enterprise` 4.19.2, `cache`, `message-queue` and `task-manager-db` use `OrderedReady`, and `database` uses `Parallel` (rendered with `helm template`).
- With `Parallel` and the default feature gates, the controller deletes the pod of the old revision. With the feature gate `MaxUnavailableStatefulSet`, off by default, it would not.
- Scaling a `StatefulSet` to zero deletes a single pod that is not Ready, so stopping and starting the component is expected to recover it.

**Alternatives considered**: Delete the pod from the agent after a failed rollout. This removes a pod of a database or a queue without a decision of the operator.

### Both recovery methods work, after the failed Helm actions

Checked on 2026-12-30 with [scenario 8](./quickstart.md#scenario-8-recover-a-statefulset-pod-that-kubernetes-does-not-replace), on the local demo with `infrahub-enterprise` 1.6.0 and a request of 1000Gi on `task-manager-db`.

- The pod was `Pending` about one minute after the apply. The Helm upgrade waited its timeout of 5 minutes, failed, and Flux started a rollback that waited 5 more minutes. The deployment read `failed`.
- Removing the override was accepted and did not recover the pod. The `StatefulSet` had the earlier value again about 5 minutes after the first apply, through the rollback, and the pod stayed `Pending` with 1000Gi.
- Delete the pod once the `StatefulSet` has the new value: the pod was Ready 5 seconds later, and the deployment read `running` less than 2 minutes later. Deleted before that, the pod was created again with 1000Gi. To read the value: `kubectl get statefulset -n styrmin-<deployment-id> <name> -o jsonpath='{.spec.template.spec.containers[*].resources}'`.
- `styrminctl deployments stop-components` then `start-components` also recovers, and takes longer because each change waits for the running Helm action. The pod was deleted 9 minutes after the stop, was Ready 4 minutes after the start, and the deployment read `running` 7 minutes after the start.

**Not verified**: A recovery started after Flux has used its 3 retries of the failed release, about 40 minutes after the apply.

## GraphQL returns the stored overrides and the effective values

**Decision**:

- Input: `ComponentConfigInput.resources`, with the existing type `ResourceRequirementsInput`.
- Read: `Deployment.componentResources`, one row for each stored override, with `component`, `resources`, `isOrphaned` and `isApplicable`, as the PRD lists them.
- Read: `Deployment.resolvedScheduling` includes the override, with the source `component`.

`isApplicable` is false when the component is not declared, has no component container, or has resource injection turned off (decision 3).

**Rationale**: FR-001 and FR-002. The typed rows follow `componentImageOverrides` and `componentContainerOverrides`.

**Alternatives considered**: Return the stored override as free JSON. The reads of the other overrides are typed.

## A newer CLI reads the new fields in separate queries

**Decision**:

- `apply` reads `componentResources` in its own query, and only when the manifest sets `resources`.
- `styrminctl deployments get` reads the resources in its own query. Against a server without these fields, it prints the rest and a note.

**Rationale**: A GraphQL server refuses a whole query that names a field it does not have. `apply` runs the [existing applicability query](../../python_sdk/src/styrmin_sdk/graphql/get_deployment_override_applicability.graphql) after each update that sets any component override. With the new field in that query, `apply` against a server of an earlier release could no longer list the other overrides that are not applied.

**Alternatives considered**: Require the same release of CLI and server. The SDK already handles a server of an earlier release when it reads overrides back ([deployments.py](../../python_sdk/src/styrmin_sdk/resources/deployments.py)).

## Tests extend deployments that existing tests already create

**Decision**:

- Unit tests: quantity parser, write checks, patch builders, merge with an override, context serialization, unknown keys, `_stored_component_inputs`, and the resource entries of the configuration diff (Vitest).
- Merge with an override on a component that has no other scheduling value.
- CLI tests: the Resources table of `get`, the warnings of `apply`, and the key check of the `--config` payloads.
- Integration test: the resources patch, in [test_component_container_kustomize.py](../../backend/tests/integration/test_component_container_kustomize.py).
- Functional propagation tests: create, update, version change, environment update and clone, the clone of a deployment with an orphaned override included.
- Restore tests: an in-place restore returns the override of the backup, and an environment restore with a conflict is not refused (FR-016).
- End-to-end tests:
  - [test_pod_scheduling.py](../../backend/tests/e2e/test_pod_scheduling.py) (`shard_compute`), whose `hook-job` driver renders a `Job` with the component label;
  - [test_deployments_apply.py](../../backend/tests/e2e/test_deployments_apply.py) (`shard_apply`), for unknown keys;
  - [test_drawer_scheduling_edit.py](../../backend/tests/e2e/configuration/test_drawer_scheduling_edit.py) (`shard_configuration`, web UI only), for the edit drawer.

**Rationale**: Constitution §V asks to extend an existing end-to-end test instead of adding a new one that deploys another application.

**Alternatives considered**: A new end-to-end test with `infrahub-enterprise`. It deploys a large application again for assertions that `simple-app` covers.
