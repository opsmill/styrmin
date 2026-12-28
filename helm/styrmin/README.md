# Styrmin Helm Chart

Helm chart for deploying Styrmin - a deployment orchestration platform for Kubernetes.

## Prerequisites

- Kubernetes 1.25+ (earlier versions do not check the validation rules of the agent's CRDs; the FluxCD project supports the v2.10 controllers that the agent installs only on 1.35.2 and later)
- Helm 3.8+
- PV provisioner support in the underlying infrastructure (for PostgreSQL persistence)

## Installation

### Add Helm Repository Dependencies

```bash
# Add Prefect Helm repository
helm repo add prefect https://prefecthq.github.io/prefect-helm

# Add Bitnami Helm repository (for PostgreSQL)
helm repo add bitnami https://charts.bitnami.com/bitnami

# Update repositories
helm repo update
```

### Install the Chart

```bash
# Update chart dependencies
helm dependency update ./helm/styrmin

# Install with default values
helm install styrmin ./helm/styrmin -n styrmin --create-namespace

# Install with custom values
helm install styrmin ./helm/styrmin -n styrmin --create-namespace -f my-values.yaml
```

### Minimal Production Configuration

Create a `values-production.yaml` file:

```yaml
# Image configuration
image:
  registry: your-registry.io
  repository: styrmin
  tag: "0.1.0"

imagePullSecrets:
  - name: registry-credentials

# Enable ingress
ingress:
  enabled: true
  className: nginx
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt-prod
  hosts:
    - host: styrmin.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: styrmin-tls
      hosts:
        - styrmin.example.com

# Prefect UI ingress
prefectIngress:
  enabled: true
  className: nginx
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt-prod
  hosts:
    - host: prefect.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: prefect-tls
      hosts:
        - prefect.example.com

# Styrmin configuration
styrmin:
  logLevel: INFO
  driver:
    token: "your-driver-token"
  agentSource:
    repository: "https://github.com/opsmill/styrmin.git"
    branch: "stable"
    token: "your-github-token"

# PostgreSQL configuration
postgresql:
  auth:
    postgresPassword: "secure-admin-password"
    password: "secure-styrmin-password"
    prefectPassword: "secure-prefect-password"
  primary:
    persistence:
      size: 50Gi
```

Install with production values:

```bash
helm install styrmin ./helm/styrmin -n styrmin --create-namespace -f values-production.yaml
```

## Configuration

### Global Parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| `replicaCount` | Number of styrmin-server replicas | `1` |
| `agentReplicaCount` | Number of agent replicas | `1` |
| `nameOverride` | Override chart name | `""` |
| `fullnameOverride` | Override full name | `""` |

### Image Parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| `global.imageRegistry` | Override registry for the styrmin chart **and** the `styrmin-agent` subchart. Wins over the per-chart `image.registry` when non-empty. | `""` |
| `image.registry` | Image registry. Set to `""` to consume a locally-built image. | `registry.opsmill.io/opsmill` |
| `image.repository` | Image repository | `styrmin` |
| `image.tag` | Image tag | `appVersion` |
| `image.pullPolicy` | Image pull policy | `IfNotPresent` |
| `imagePullSecrets` | Image pull secrets | `[]` |

The agent subchart exposes the same `image.registry` / `image.repository` /
`image.tag` / `image.pullPolicy` surface under the `styrmin-agent` key, and
defaults `image.tag` to its own `appVersion` the same way — the release
workflow keeps both charts' `appVersion` in lockstep, so an untouched
install pulls one image version for the server and the agent. Setting
`global.imageRegistry` overrides the registry for both charts at once;
per-chart overrides remain available for asymmetric setups. There is no
equivalent global for the tag: overriding `image.tag` only affects the
parent chart, so set `styrmin-agent.image.tag` alongside it.

### Running against a locally-built image

For local dev (kind, k3d, minikube, vcluster) or air-gapped clusters that
do not have a pull-through cache for `registry.opsmill.io`, build the
image with the chart's exact reference and let `pullPolicy: IfNotPresent`
short-circuit the registry pull — kubelet name-matches the locally-stored
image and never contacts the registry. The repo's `invoke build` and
`docker compose build` already tag the image as
`registry.opsmill.io/opsmill/styrmin:latest`, so pin the tag to `latest`
on both the chart and the agent subchart (each otherwise defaults to its
`appVersion`, which resolves to the released image):

```yaml
# local-image-values.yaml
image:
  tag: latest       # match the locally-built tag
styrmin-agent:
  image:
    tag: latest     # the subchart has its own default
```

```bash
helm install styrmin ./helm/styrmin -f local-image-values.yaml
```

If you build with a different tag, set both `image.tag` and
`styrmin-agent.image.tag` to match. If you build under a different
registry path entirely, override `image.registry` / `image.repository`
on both charts (or use `global.imageRegistry` for the registry portion
only).

The local demo (`dev/local/demo-values.yaml`) and the E2E suite
(`backend/tests/e2e/fixtures/styrmin-values.yaml`) follow this pattern.

### Resource Configuration

| Parameter | Description | Default |
|-----------|-------------|---------|
| `resources.requests.cpu` | CPU request for `styrmin-server` | `100m` |
| `resources.requests.memory` | Memory request for `styrmin-server` | `256Mi` |
| `taskWorkerResources.requests.cpu` | CPU request for `task-worker` | `100m` |
| `taskWorkerResources.requests.memory` | Memory request for `task-worker` | `256Mi` |
| `styrmin-agent.resources.requests.cpu` | CPU request for `styrmin-agent` | `100m` |
| `styrmin-agent.resources.requests.memory` | Memory request for `styrmin-agent` | `512Mi` |

**This chart ships resource requests only — never limits.** A CPU limit
throttles Styrmin's bursty workloads (reconcile loops, Helm renders, Prefect
flow-run subprocesses, driver action interpreters) instead of letting them burst
above their request, and a memory limit turns a transient spike into an OOM
kill — which is how a `task-worker` pod dies mid-flow and leaves a Prefect flow
run orphaned, or an agent pod dies and loses the lease of the operations it
runs. Limits are a cluster-policy decision that depends on node shape and
overcommit tolerance, so they are left to the operator.

If your cluster policy requires them, set them in your own values file:

```yaml
taskWorkerResources:
  requests:
    cpu: 100m
    memory: 256Mi
  limits:
    memory: 2Gi     # opt in deliberately; size for peak, not steady state
```

Sizing guidance is in [`dev/guidelines/helm.md`](../../dev/guidelines/helm.md).

### Styrmin Configuration

| Parameter | Description | Default |
|-----------|-------------|---------|
| `styrmin.logLevel` | Log level (DEBUG, INFO, WARNING, ERROR) | `INFO` |
| `styrmin.maxReplicaCount` | Highest replica count a user can set on a component of a deployment (`STYRMIN_MAX_REPLICA_COUNT`); driver defaults are not limited | `20` |
| `styrmin.url.internalApi` | Internal API URL (auto-generated) | `""` |
| `styrmin.url.internalApiK8s` | Internal API URL for K8s (auto-generated) | `""` |
| `styrmin.kubernetes.defaultResourcePrefix` | Resource prefix | `styrmin` |
| `styrmin.agentSource.repository` | Git repository URL | `https://github.com/opsmill/styrmin.git` |
| `styrmin.agentSource.branch` | Git branch | `develop` |
| `styrmin.agentSource.token` | Git token (use existingSecret) | `""` |
| `styrmin.driver.token` | Driver token (use existingSecret) | `""` |
| `styrmin.driver.showLogos` | Return driver logo URLs from the API, so each viewer's browser requests the logos (see the telemetry and privacy page of the docs) | `true` |
| `styrmin.database.type` | Database type | `postgres` |
| `styrmin.database.name` | Database name | `styrmin` |
| `styrmin.database.host` | Database host (auto-configured) | `""` |
| `styrmin.database.port` | Database port | `5432` |
| `styrmin.database.username` | Database username | `styrmin` |
| `styrmin.database.password` | Database password | `""` |
| `styrmin.database.migrateOnStart` | Apply the pending database revisions when `styrmin-server` starts (`STYRMIN_DB_MIGRATE_ON_START`). When `false`, the server applies none and refuses to start on a database that needs them: run `styrmin db migrate` first. See [Upgrade Styrmin](https://docs.styrmin.app/docs/installation/upgrade#turn-the-automatic-migration-off). | `true` |
| `styrmin.workflow.enable` | Enable Prefect | `true` |
| `styrmin.workflow.address` | Prefect address (auto-configured) | `""` |
| `styrmin.workflow.port` | Prefect port | `4200` |
| `styrmin.workflow.tlsEnabled` | Enable TLS for Prefect | `false` |
| `styrmin.telemetry.enabled` | Send one anonymous report a day to OpsMill. Set to `false` to turn telemetry off. See [Telemetry & privacy](https://docs.styrmin.app/docs/reference/telemetry#server-telemetry). | `true` |
| `styrmin.telemetry.endpoint` | Destination of the daily telemetry report. Leave empty for the OpsMill endpoint. | `""` |

### Probe Configuration

| Parameter | Description | Default |
|-----------|-------------|---------|
| `livenessProbe` | Liveness probe of `styrmin-server` | `/health` every 20 s after 15 s, 3 failures |
| `readinessProbe` | Readiness probe of `styrmin-server` | `/health` every 10 s after 10 s, 3 failures |
| `startupProbe` | Startup probe of `styrmin-server`. The server answers `/health` only after it has applied the pending database revisions, and Kubernetes runs the other two probes only after this one succeeds. Set to `null` to remove it; an empty map `{}` keeps the default. | `/health` every 10 s, 60 failures: 600 s |

### Secrets Configuration

| Parameter | Description | Default |
|-----------|-------------|---------|
| `secrets.existingSecret` | Use existing secret | `""` |
| `secrets.annotations` | Secret annotations | `{}` |
| `styrmin-agent.agent.token.existingSecret` | Secret that holds the token of the `styrmin-agent` user, in the agent's namespace | `styrmin-secrets` |
| `styrmin-agent.agent.token.key` | Key of the token in that Secret | `agent-token` |
| `styrmin-agent.agent.maxConcurrentOperations` | Top-level agent operations the agent runs at once; the operations of child tasks are not counted | `8` |
| `styrmin-agent.agent.actions.maxMemoryMb` | Memory limit of one driver hook, in MiB | `64` |
| `styrmin-agent.agent.actions.maxCpuSeconds` | Interpreter-time limit of one driver hook, in seconds | `30` |
| `styrmin-agent.agent.actions.timeoutSeconds` | Wall-clock limit of one driver hook, in seconds | `3600` |
| `styrmin-agent.agent.networkPolicy.enabled` | Create a NetworkPolicy that lets the agent pod connect only to DNS, the Styrmin API and the Kubernetes API server. Takes effect only when the cluster's network plugin enforces NetworkPolicies | `true` |
| `styrmin-agent.agent.networkPolicy.kubernetesApi.cidrs` | Addresses of the Kubernetes API server. When empty, the chart reads them from the `default/kubernetes` Endpoints at install time | `[]` |
| `styrmin-agent.agent.networkPolicy.kubernetesApi.ports` | Ports of the Kubernetes API server, used when the chart cannot read the Endpoints | `[443, 6443]` |
| `styrmin-agent.agent.networkPolicy.extraEgress` | More egress rules for the agent pod, as NetworkPolicy `spec.egress` entries | `[]` |

### Service Configuration

| Parameter | Description | Default |
|-----------|-------------|---------|
| `service.type` | Service type | `ClusterIP` |
| `service.port` | Service port | `8000` |

### Ingress Configuration

| Parameter | Description | Default |
|-----------|-------------|---------|
| `ingress.enabled` | Enable ingress for styrmin-server | `false` |
| `ingress.className` | Ingress class name | `""` |
| `ingress.annotations` | Ingress annotations | `{}` |
| `ingress.hosts` | Ingress hosts | `[{host: styrmin.local, paths: [{path: /, pathType: Prefix}]}]` |
| `ingress.tls` | Ingress TLS configuration | `[]` |

### Prefect Ingress Configuration

| Parameter | Description | Default |
|-----------|-------------|---------|
| `prefectIngress.enabled` | Enable ingress for Prefect UI | `false` |
| `prefectIngress.className` | Ingress class name | `""` |
| `prefectIngress.annotations` | Ingress annotations | `{}` |
| `prefectIngress.hosts` | Ingress hosts | `[{host: prefect.local, paths: [{path: /, pathType: Prefix}]}]` |
| `prefectIngress.tls` | Ingress TLS configuration | `[]` |

### PostgreSQL Configuration (Bitnami subchart)

| Parameter | Description | Default |
|-----------|-------------|---------|
| `postgresql.enabled` | Enable PostgreSQL subchart | `true` |
| `postgresql.auth.postgresPassword` | Admin password | `""` |
| `postgresql.auth.username` | Styrmin username | `styrmin` |
| `postgresql.auth.password` | Styrmin password | `""` |
| `postgresql.auth.database` | Styrmin database | `styrmin` |
| `postgresql.auth.prefectPassword` | Prefect password | `""` |
| `postgresql.primary.persistence.enabled` | Enable persistence | `true` |
| `postgresql.primary.persistence.size` | PVC size | `10Gi` |

### Prefect Server Configuration (Prefect subchart)

| Parameter | Description | Default |
|-----------|-------------|---------|
| `prefect-server.enabled` | Enable Prefect server | `true` |
| `prefect-server.postgresql.enabled` | Enable Prefect's built-in PostgreSQL | `false` |

## Using External Secrets

For production deployments, it's recommended to use external secrets:

```yaml
secrets:
  existingSecret: "my-styrmin-secrets"
```

The secret should contain these keys:

- `driver-token`: Styrmin driver authentication token
- `agent-source-token`: GitHub token for private repository access
- `db-username`: PostgreSQL username for Styrmin
- `db-password`: PostgreSQL password for Styrmin
- `prefect-db-username`: PostgreSQL username for Prefect
- `prefect-db-password`: PostgreSQL password for Prefect
- `agent-token`: the token of the built-in `styrmin-agent` user, a random value of at
  least 32 characters. Only the API server and the agent read it.

When you set `secrets.existingSecret`, also set
`styrmin-agent.agent.token.existingSecret` to the same name.

## Agent token

The agent authenticates to the API server as the built-in `styrmin-agent` user. Without
`secrets.existingSecret`, the chart creates the `agent-token` key with a random value on
the first install and keeps it on each upgrade. The API server receives it as
`STYRMIN_AGENT_TOKEN`. The agent receives it as a read-only file at
`/var/run/styrmin/agent-token`, never as an environment value.

The agent reads the Secret named by `styrmin-agent.agent.token.existingSecret`, by default
`styrmin-secrets`: the name of the chart's Secret for a release named `styrmin`. For a
release with another name, set it to `<release>-secrets` (or `<release>-styrmin-secrets`
when the release name does not contain `styrmin`).

A Kubernetes Secret can only be mounted in its own namespace. When the agent runs in
another namespace than the server, for example when you install `helm/agent` on its own,
create a Secret in the agent's namespace that holds the same token, and set
`agent.token.existingSecret` and `agent.token.key` of the agent chart to it.

To rotate the token, change the `agent-token` value, then restart the server and the
agent. At startup the server deletes the sessions of the previous token.

## Upgrading

```bash
helm upgrade styrmin ./helm/styrmin -n styrmin -f my-values.yaml
```

The new `styrmin-server` applies the pending database revisions when it starts, before it answers
`/health`, so `helm upgrade` needs no database command. With `--wait`, `--atomic` (Helm 3) or
`--rollback-on-failure` (Helm 4), give `--timeout` a value longer than the startup probe's 600
seconds, for example `--timeout 15m`. [Upgrade Styrmin](https://docs.styrmin.app/docs/installation/upgrade)
describes how to back up the databases and roll back, what the server does with each database state,
how to turn the automatic migration off, and what to do with a database created before v0.1.48.

Helm never updates the CRDs in a chart's `crds/` directory. Before each install and upgrade, a
hook Job of the agent subchart (`styrmin-agent.crdUpgrade.enabled`, `true` by default) applies the
agent's CRDs: FluxCD's, kopf's and the `StyrminDeployment` CRD. When a new CRD no longer lists a
version that the cluster stored objects in, the Job recreates that CRD if it has no objects, and
fails the upgrade if it has some. When you disable the Job, apply the files of `helm/agent/crds/`
yourself before each upgrade, or FluxCD's controllers can fail to start.

## Uninstalling

```bash
helm uninstall styrmin -n styrmin
```

**Note:** PostgreSQL PVCs are not automatically deleted. To fully remove all data:

```bash
kubectl delete pvc -l app.kubernetes.io/instance=styrmin -n styrmin
```

## Architecture

```text
┌──────────────────────────────────────────────────────────────────┐
│                        Kubernetes Cluster                        │
│                                                                  │
│  ┌──────────────┐     ┌──────────────┐                           │
│  │   Ingress    │     │   Ingress    │                           │
│  │  (styrmin)   │     │  (prefect)   │                           │
│  └──────┬───────┘     └──────┬───────┘                           │
│         │                    │                                   │
│  ┌──────▼───────┐     ┌──────▼───────┐     ┌──────────────┐      │
│  │   Styrmin    │────▶│   Prefect    │────▶│  PostgreSQL  │      │
│  │   Server     │     │   Server     │     │  - styrmin   │      │
│  └──────────────┘     └──────────────┘     │  - prefect   │      │
│     ▲       ▲                ▲             └──────────────┘      │
│     │       │                │                     ▲             │
│     │       │         ┌──────┴───────┐             │             │
│     │       └─────────│  Task-worker │─────────────┘             │
│     │                 │ (Prefect     │                           │
│     │                 │  worker)     │                           │
│     │                 └──────────────┘                           │
│  ┌──┴───────────┐                                                │
│  │   Styrmin    │  claims agent operations from the Styrmin      │
│  │   Agent      │  API with the styrmin-agent token; does not    │
│  │              │  connect to Prefect                            │
│  └──────────────┘                                                │
│                                                                  │
└──────────────────────────────────────────────────────────────────┘
```

## Troubleshooting

### Check pod status

```bash
kubectl get pods -n styrmin -l app.kubernetes.io/instance=styrmin
```

### Check logs

```bash
# Styrmin server logs
kubectl logs -n styrmin -l app.kubernetes.io/component=server -f

# Styrmin agent logs
kubectl logs -n styrmin -l app.kubernetes.io/component=agent -f

# Prefect server logs
kubectl logs -n styrmin -l app.kubernetes.io/name=prefect-server -f
```

### Database connectivity

```bash
# Test PostgreSQL connection
kubectl run -it --rm --image=postgres:16-alpine psql-client -n styrmin -- \
  psql -h styrmin-postgresql -U styrmin -d styrmin -c '\dt'
```

## License

Copyright © 2026 OpsMill
