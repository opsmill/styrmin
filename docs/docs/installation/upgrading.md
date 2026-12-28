---
title: Upgrade Styrmin
sidebar_position: 5
description: Upgrade a Styrmin installation to the release in which the agent no longer runs Prefect, and roll back if you need to.
---

## Upgrade Styrmin

This page describes how to upgrade an installation of the `styrmin` Helm
chart to the release in which the agent no longer runs Prefect, what changes
in the agent's settings, and how to roll back.

In this release the agent claims its work from the Styrmin API instead of
from a Prefect work pool. It authenticates as the built-in `styrmin-agent`
user with a token. Prefect still runs next to the server, for the server's
own flows on the `task-worker`. See
[Architecture](../concepts-and-architecture/architecture.md).

### Before you upgrade: wait until no work runs

Upgrade only when no task, backup or restore runs. Work that runs during
the upgrade does not continue on the new release:

- When the new server starts for the first time, it fails each task that
  still waits on work of the agent's former work pool, `user-work-pool`.
  The task's message starts with `AGENT_CUTOVER:` and ends with "Request
  the change again." The server then deletes that work pool and its Prefect
  deployments, including those of the driver actions.
- A backup or a restore that runs during the upgrade is not resumed by the
  new agent.

To check that no work runs:

1. Take a backup of the Styrmin database. You need it to roll back.
2. List the tasks, and check that none has the status `pending` or
   `running`:

   ```shell
   styrminctl tasks list
   ```

3. For each deployment, check that no backup is `pending` or
   `in_progress`:

   ```shell
   styrminctl backups list <deployment> --status in_progress
   styrminctl backups list <deployment> --status pending
   ```

4. For each recent backup, check that no restore is `pending` or
   `in_progress`:

   ```shell
   styrminctl backups restore-list <backup-id> --status in_progress
   styrminctl backups restore-list <backup-id> --status pending
   ```

Do not start new work until the upgrade has finished.

### The agent token

The agent sends its token with each request to the Styrmin API. The token
is a random value of at least 32 characters in the key `agent-token` of a
Kubernetes Secret.

- **Default install.** The `styrmin` chart creates the key `agent-token`
  with a random value in its Secret, `<fullname>-secrets` (`styrmin-secrets`
  for a release named `styrmin`), on the first install, and keeps the value
  on each upgrade. The server reads it as `STYRMIN_AGENT_TOKEN`. The agent
  reads it as a read-only file at `/var/run/styrmin/agent-token`, never as
  an environment variable. You set nothing.
- **Release with another name.** The agent reads the Secret named by
  `styrmin-agent.agent.token.existingSecret`, by default `styrmin-secrets`.
  Set it to the name of the chart's Secret: `<release>-secrets`, or
  `<release>-styrmin-secrets` when the release name does not contain
  `styrmin`.
- **Your own Secret.** When you set `secrets.existingSecret`, add the key
  `agent-token` to that Secret, and set
  `styrmin-agent.agent.token.existingSecret` to the same name.
- **Agent chart installed on its own.** A Secret can be mounted only in its
  own namespace. When the agent runs in another namespace than the server,
  create a Secret in the agent's namespace that holds the same token, and
  set `agent.token.existingSecret` and `agent.token.key` of the agent chart:

  ```shell
  kubectl create secret generic styrmin-agent-token \
    -n <agent-namespace> \
    --from-literal=agent-token="$(kubectl get secret styrmin-secrets -n styrmin \
      -o jsonpath='{.data.agent-token}' | base64 -d)"
  ```

  ```yaml
  agent:
    styrminApiUrl: http://styrmin-server.styrmin.svc:8000
    token:
      existingSecret: styrmin-agent-token
      key: agent-token
  ```

At each start, and every hour while it runs, the server makes the configured
token the only valid token of the `styrmin-agent` user and renews its
expiry, so the token does not expire while its value stays the same. To
deactivate the agent, deactivate the `styrmin-agent` user: the server then
refuses its requests. To change the token, change the `agent-token` value,
then restart the server and the agent. The server deletes the sessions of
the previous token when it starts.

An agent of an earlier release sends no token and no protocol version, so
the new server refuses its requests. An agent and a server of different
releases do not operate together: install the agent of the same release as
the server.

### Agent values that changed

Removed values. Delete them from your values files:

- `styrmin-agent.agent.workPool` (`agent.workPool` in the agent chart);
- `styrmin-agent.agent.prefectApiUrl` (`agent.prefectApiUrl` in the agent
  chart).

New values, with their defaults. In the `styrmin` chart they are under
`styrmin-agent.`:

| Value | Default | What it sets |
| --- | --- | --- |
| `agent.token.existingSecret` | `styrmin-secrets` | The Secret, in the agent's namespace, that holds the agent token |
| `agent.token.key` | `agent-token` | The key of the token in that Secret |
| `agent.maxConcurrentOperations` | `8` | The number of top-level agent operations the agent runs at once. The operations of tasks that a driver's hooks start are not counted. It is also the number of driver action interpreters |
| `agent.actions.maxMemoryMb` | `64` | The memory limit of one driver hook, in MiB |
| `agent.actions.maxCpuSeconds` | `30` | The interpreter-time limit of one driver hook, in seconds |
| `agent.actions.timeoutSeconds` | `3600` | The wall-clock limit of one driver hook, in seconds |
| `agent.networkPolicy.enabled` | `true` | Creates the agent's NetworkPolicy |
| `agent.networkPolicy.styrminApi` | the pods labeled `app.kubernetes.io/name: styrmin` and `app.kubernetes.io/component: server`, port `8000` | The Styrmin API server that the agent may connect to |
| `agent.networkPolicy.kubernetesApi.cidrs` | `[]` | The addresses of the Kubernetes API server |
| `agent.networkPolicy.kubernetesApi.ports` | `[443, 6443]` | The ports of the Kubernetes API server, used when the chart cannot read them |
| `agent.networkPolicy.extraEgress` | `[]` | More egress rules, as NetworkPolicy `spec.egress` entries |

### The agent's NetworkPolicy

The agent runs the hooks of driver actions inside its pod. The chart
creates a NetworkPolicy that lets the agent pod open connections only to
DNS, the Styrmin API server and the Kubernetes API server. The policy takes
effect only when the cluster's network plugin enforces NetworkPolicies.

A NetworkPolicy matches the address of the Kubernetes API server itself,
not the address of the `kubernetes` Service:

- When `kubernetesApi.cidrs` is empty, the chart reads the addresses and
  the port of the `default/kubernetes` Endpoints when you install or
  upgrade it.
- When the chart cannot read them, for example when you render it with
  `helm template`, the policy allows the ports in `kubernetesApi.ports` to
  any address.
- When the address of the API server changes, for example on a managed
  cluster, the policy no longer matches it and the agent cannot reach the
  Kubernetes API. Set `kubernetesApi.cidrs` to the addresses, or run
  `helm upgrade` again so that the chart reads the new addresses.

When the server runs in another namespace than the agent, set
`agent.networkPolicy.styrminApi.namespaceSelector` to labels of that
namespace. When it runs outside the cluster, add a rule to `extraEgress`.

### Apply the database migration before you upgrade the chart

This release adds two tables, `agentoperation` and `deploymentreservation`,
and the column `applicationdriverversion.actions_source`. The chart does not
run database migrations. At startup the server creates the tables that are
missing, but it does not add a column to a table that exists.

Run `styrmin db migrate` with the image of the new release **before** you
run `helm upgrade`. Until the migration has run, every request of the new server that reads a
driver version fails, because the `actions_source` column is missing. If
the new server has already started, run the migration as soon as possible:
it creates only the tables, indexes and column that are missing. The
migration only adds tables and a column that can be empty.

The following Job runs the migration with the database settings of the
`styrmin` release. Replace `<version>` with the version you upgrade to. For
a release with another name, replace `styrmin-config` and `styrmin-secrets`
with the names of the release's ConfigMap and Secret (`<fullname>-config`
and `<fullname>-secrets`), or the Secret that you set in
`secrets.existingSecret`:

```shell
kubectl apply -n styrmin -f - <<'EOF'
apiVersion: batch/v1
kind: Job
metadata:
  name: styrmin-db-migrate
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: migrate
          image: registry.opsmill.io/opsmill/styrmin:<version>
          command: ["styrmin", "db", "migrate"]
          envFrom:
            - configMapRef:
                name: styrmin-config
          env:
            - name: STYRMIN_DB_USERNAME
              valueFrom:
                secretKeyRef:
                  name: styrmin-secrets
                  key: db-username
            - name: STYRMIN_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: styrmin-secrets
                  key: db-password
EOF
kubectl wait -n styrmin --for=condition=complete job/styrmin-db-migrate --timeout=5m
kubectl logs -n styrmin job/styrmin-db-migrate
kubectl delete -n styrmin job/styrmin-db-migrate
```

The log ends with `All migrations applied successfully.` If the Job fails,
its log shows the error. Do not upgrade the chart until the migration has
succeeded.

### Upgrade

Upgrade the `styrmin` chart with your values file, as you installed it. The
chart pins its agent subchart to the same version, so the server and the
agent move together:

```shell
helm upgrade styrmin oci://registry.opsmill.io/opsmill/chart/styrmin \
  --version <version> \
  -n styrmin \
  -f <your-values>.yaml \
  --wait
```

When you install the agent chart on its own, upgrade it to the same version
right after the server.

Drivers whose `actions.py` uses the earlier action format no longer load.
Migrate them before you load them again. See
[Migrating driver actions](../drivers/migrating-driver-actions.md).

### Roll back

To return to the previous release:

1. Keep the charts installed. Restore the database backup that you took
   before the upgrade. The tables and the column that this release adds are not in it.
2. Install the previous versions of the charts, for example with
   `helm rollback styrmin <revision>`, or with `helm upgrade` and
   `--version <previous version>` and your previous values file.
3. Load again each driver version whose actions you use. The new release
   deleted the Prefect deployments of the driver actions, and the previous
   release registers them again when it loads a driver.

The database revision of this release, `0bb36c1b33f2`, also has a
downgrade, which removes the `agentoperation` and `deploymentreservation`
tables and the `applicationdriverversion.actions_source` column. Restoring
the backup is the simpler way, because the previous release does not know
this revision.
