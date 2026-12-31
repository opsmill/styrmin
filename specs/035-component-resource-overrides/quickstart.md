# Quickstart: validate per-component resource overrides

Run these checks on the implementation. Expected values and formats are in the [contracts](./contracts/) and the [data model](./data-model.md).

## Prerequisites

- Docker running, and `vcluster`, `helm`, `kubectl`, `uv` and `pnpm` installed.
- `uv sync`, then `cd frontend && pnpm install`.

## Automated checks

```bash
uv run invoke format lint
uv run invoke validate-graphql
uv run invoke generate-validate
uv run invoke test                               # backend tests, without end-to-end tests
uv run pytest python_sdk/tests cli/tests
(cd frontend && pnpm test)
```

End-to-end tests, one at a time. In a shell without a terminal, put `sleep infinity |` before the command, so that a failure does not delete the cluster ([AGENTS.md](../../AGENTS.md)).

```bash
uv run pytest backend/tests/e2e/test_pod_scheduling.py -v -s --pdb
uv run pytest backend/tests/e2e/test_deployments_apply.py -v -s --pdb
uv run pytest backend/tests/e2e/configuration/test_drawer_scheduling_edit.py -v -s --pdb
```

For each new or changed end-to-end test, record the evidence that Constitution §V requires.

## Manual checks on the local demo

```bash
uv run invoke start --build-image
uv run styrminctl drivers load-version https://github.com/opsmill/styrmin.git develop \
  --driver-directory driver/examples/infrahub-enterprise
```

`start` creates the cluster `local` and the environment `local` ([local demo](../../dev/guides/local-demo.md)). Log in as described in [the CLI authentication guide](../../cli/README.md#authentication).

To read the resources of the pods of a deployment:

```bash
kubectl get pods -n "styrmin-<deployment-id>" \
  -o jsonpath='{range .items[*]}{.metadata.labels.infrahub/service}{"  "}{range .spec.containers[*]}{.name}{" "}{.resources}{" "}{end}{"\n"}{end}'
```

### Scenario 1: size two components without changing the others

1. Set on the environment `local`: `scheduling.resources.requests` of `cpu: 100m` and `memory: 256Mi`.
2. Deploy `infrahub-enterprise` 1.6.0 with a manifest that sets, with `styrminctl deployments apply`:
   - on `database`: `requests.cpu: "1"`, `requests.memory: 4Gi` and `limits.memory: 4Gi`;
   - on `task-worker`: `limits.cpu: 500m`.
3. Expected:
   - `database` pods have the three values of its override;
   - `task-worker` pods have requests of `100m` and `256Mi` and a CPU limit of `500m`;
   - `server` pods have the environment requests, as without the feature;
   - `styrminctl deployments get` shows each value with its source.

### Scenario 2: chart values stay for keys that no level sets

1. Remove the environment requests of scenario 1.
2. Set only `limits.cpu: "2"` on `task-manager`.
3. Expected: the pod keeps the chart requests (`500m`, `512Mi`) and the chart memory limit of `1Gi`, with a CPU limit of `2`.

### Scenario 3: the known case that the write check cannot detect

1. Set on the environment a memory request of `2Gi`, and keep the override of scenario 2.
2. Expected: the write is accepted, the rollout of `task-manager` fails because its request is above the chart limit of `1Gi`, and the deployment reports the failure ([research](./research.md#workloads-that-the-override-does-not-change-keep-todays-injection)).
3. Remove the override. Expected: the deployment reconciles again.

### Scenario 4: invalid values are refused

Through GraphQL or a manifest, each of these is refused and nothing is saved:

| Write | Expected code |
|---|---|
| `requests.cpu: "2"` with `limits.cpu: "1"` on one component | `RESOURCE_REQUEST_EXCEEDS_LIMIT` |
| an environment update with a CPU request above the CPU limit of a component | `RESOURCE_REQUEST_EXCEEDS_LIMIT`, naming the deployment |
| `memory: "2Gib"`, `memory: "400m"`, `cpu: "0"` or `cpu: "1K"` | `INVALID_RESOURCE_QUANTITY` |
| `extended: {cpu: "1"}` | `INVALID_RESOURCE_QUANTITY` |

### Scenario 5: `apply` fails on unknown keys

1. Apply a manifest with `spec.config.components[0].resources.limts`.
2. Expected: the manifest fails with the full path of the key, the exit code is not zero and the deployment does not change.

### Scenario 6: scale and web save keep the overrides

1. Set `ephemeral_storage` and an `extended` value on one component with a manifest. Use a resource that the cluster accepts, or check only the stored configuration.
2. Run `styrminctl deployments scale` on `task-worker`, then change only a CPU limit of `task-worker` in the edit drawer.
3. Expected: the review lists the changed value and the change can be applied. The stored override of the first component is unchanged.

### Scenario 7: back up `infrahub-enterprise` with a database memory limit

This checks what the research could not verify ([Neo4j memory sizes](./research.md#neo4j-sizes-its-heap-and-page-cache-within-a-container-memory-limit)).

1. Set `requests.memory: 2Gi` and `limits.memory: 2Gi` on `database`, and wait for the rollout.
2. Run `styrminctl backups create <deployment>` and read it with `styrminctl backups get <backup-id>`.
3. Expected: the backup completes, and no container of the `database` pod was stopped for lack of memory (`kubectl get pod -n styrmin-<deployment-id> -l infrahub/service=database -o yaml` shows no `OOMKilled`).

### Scenario 8: recover a `StatefulSet` pod that Kubernetes does not replace

This checks what the research could not verify ([`StatefulSet` pods](./research.md#a-statefulset-pod-that-is-not-ready-is-not-replaced-when-a-value-is-cleared)).

1. Set `requests.memory: 1000Gi` on `task-manager-db`, which no node of the local cluster can provide. Wait until its pod is `Pending`. This component is used because the chart sets no limit on it, so Kubernetes accepts the request. On `cache` or `message-queue`, the chart limit is below the request and Kubernetes would refuse the workload without creating a pod.
2. Remove the override. Expected: the pod stays `Pending` with the old request.
3. Run `styrminctl deployments stop-components <deployment-id> --component task-manager-db`, then `styrminctl deployments start-components <deployment-id> --component task-manager-db`.
4. Expected: the pod is created again without the value and becomes Ready. If it does not, document only the deletion of the pod: `kubectl delete pod -n styrmin-<deployment-id> <pod>`.

## Clean up

```bash
uv run invoke destroy
```
