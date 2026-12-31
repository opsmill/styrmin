---
title: Upgrade Styrmin
sidebar_label: Upgrade
sidebar_position: 5
description: Upgrade a Styrmin install with helm upgrade. The server applies the database changes of the new release when it starts.
---

## Upgrade Styrmin

To upgrade Styrmin, [back up the database](#back-up-the-database), then
run `helm upgrade` with the chart of the new release.
When the new server starts, it applies the database changes of the release
before it serves requests. On an install created on v0.1.48 or later, you
run no other command.

A database that was created before v0.1.48 and has no recorded revision
needs a manual step first: see
[Database created before v0.1.48](#database-created-before-v0148).

### Back up the database

Before each upgrade, back up the database of Styrmin. A Styrmin backup of a
deployment or an environment does not contain it, and you need it to [roll back](#roll-back-an-upgrade). For a release
named `styrmin` that uses the PostgreSQL of the chart:

```shell
kubectl exec -n styrmin styrmin-postgresql-0 -- sh -c \
  'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_dump -U "$POSTGRES_USER" -Fc styrmin' \
  > styrmin.dump
```

If you run your own PostgreSQL server, back up the same database there. When
you upgrade from a release that used Prefect, also back up the database
`prefect`, in the same way.

### Run the upgrade

```shell
helm upgrade styrmin \
  oci://registry.opsmill.io/opsmill/chart/styrmin \
  --version "$STYRMIN_VERSION" \
  -n styrmin \
  -f my-values.yaml \
  --wait --timeout 15m
```

- `$STYRMIN_VERSION` is the release you upgrade to. The chart and the
  container image have the same version number.
- `my-values.yaml` is the values file you installed with. Pass it with `-f`
  rather than `--reuse-values`. With `--reuse-values`, Helm keeps the values
  of the release you installed instead of the default values of the new
  chart (see `--reset-then-reuse-values` in `helm upgrade --help`), so the
  server can miss defaults that the new chart adds, such as the
  [startup probe](#startup-probe-and-helm-timeout).
- `--timeout 15m` is longer than the 600 seconds that the startup probe
  gives the server to start. See
  [Startup probe and Helm timeout](#startup-probe-and-helm-timeout).

### What the server does with the database at start

The database records the revision of its schema. Each database change of a
release is a revision. When it starts, the server reads the recorded
revision and acts on it:

| Your database | Automatic migration on (default) | Automatic migration off |
|---------------|----------------------------------|-------------------------|
| Empty, as on a new install | Builds the schema by applying every revision, then starts | Refuses to start and changes nothing |
| At an older revision | Applies the pending revisions, then starts | Refuses to start and changes nothing |
| At the latest revision | Applies nothing and starts | Applies nothing and starts |
| At a revision that this release does not know, after a `helm rollback` | Applies nothing, logs a warning and starts | Applies nothing, logs a warning and starts |
| Tables and no recorded revision, built by a Styrmin server of v0.1.48 to v0.2.6 | Records revision `859c9d31dc11`, the latest revision of v0.1.50 to v0.2.6, applies the revisions after it, then starts | Refuses to start and changes nothing |
| Tables and no recorded revision, created before v0.1.48 | Refuses to start and changes nothing | Refuses to start and changes nothing |

Servers of v0.2.6 and earlier created the missing tables when they started,
and recorded no revision unless someone ran `styrmin db migrate`. The server
tells a database created on v0.1.48 or later from an older one by the index
`ix_backup_instance_id` on `backup.instance_id`, which v0.1.48 added.

The server applies all the pending revisions of one start in one
transaction. If one of them fails, nothing is applied and the database stays
at the revision it had before.

#### What you see in the server log

On a database that a server of v0.1.48 to v0.2.6 built, the first upgrade
logs these lines, with one `Applied database revision` line for each
revision it applies:

```text
The database has no recorded revision and has the index ix_backup_instance_id of v0.1.48: recording revision 859c9d31dc11 (v0.2.6)
Applied database revision <revision>
The database is at revision <revision>
```

On a database at an older revision, the first line is
`The database is at revision <revision>`, with the revision before the
upgrade.

On a database that is already at the latest revision, the line is:

```text
The database is at revision <revision>, the latest: nothing to apply
```

The chart starts the server with `styrmin server start`. This command
applies the revisions before the web server starts, then the application
start checks the database again. So after an upgrade, the log has both the
lines of the upgrade and a line that says there is nothing to apply.

No log line contains the database URL or the database password.

On a new install, the server container can restart once or twice before it
is ready, while PostgreSQL starts. Earlier releases do
the same.

### When a database change fails

When a revision fails, the server exits with a non-zero code (1 with the
chart's default command), and the log names the revision and the error.
The database stays at the revision it had before this start. Kubernetes
then restarts the server container, which tries again. When the server
cannot record revision `859c9d31dc11` on a database that a server of
v0.1.48 to v0.2.6 built, for example because its database user cannot
create a table, the message starts with
`Recording revision 859c9d31dc11 (v0.2.6) failed`.

The message ends with what to do next:

- Fix the cause of the error, for example a lock that another transaction
  holds, or a database user that cannot create tables. The next restart of
  the server container then applies the revisions. To apply them without
  waiting for it, run `styrmin db migrate`, as in
  [Turn the automatic migration off](#turn-the-automatic-migration-off).
- Or go back to the previous release, as in
  [Roll back an upgrade](#roll-back-an-upgrade).

The chart keeps the default rolling update of the server Deployment. With
one replica, the pod of the previous release keeps serving requests until
the new pod is ready, so a failed database change does not stop Styrmin.

### Several server processes

On PostgreSQL, several server processes can start at the same time, for
example several replicas, or `--workers` in the server's `args`. The
processes take a PostgreSQL lock one after the other, so one process applies
the revisions. The others log
`another server process is applying database revisions; waiting`, then find
nothing to apply and start.

Once a process holds that lock, each revision waits at most 10 seconds for a
lock on a table. A transaction of the previous release's pod can hold such a
lock. After 10 seconds, the revision fails, every revision of this start is
rolled back, and Kubernetes restarts the server container, which tries
again. The previous release's pod keeps serving requests.

SQLite has no lock between processes. On SQLite, run one server process.

### Startup probe and Helm timeout

The server answers `/health` only after it has applied the revisions. The
chart therefore gives the server container a startup probe: it checks
`/health` every 10 seconds, up to 60 times, so the server has 600 seconds to
start. Kubernetes runs the liveness and readiness probes only after the
startup probe succeeds.

To change the budget, set the `startupProbe` value:

```yaml
startupProbe:
  httpGet:
    path: /health
    port: http
  periodSeconds: 10
  timeoutSeconds: 5
  failureThreshold: 120   # 1,200 seconds
```

To remove the startup probe, set `startupProbe: null` in your values file,
or pass `--set startupProbe=null`. An empty map, `startupProbe: {}`, does
not remove it: Helm merges an empty map with the chart's default probe.

When you run `helm upgrade` with `--wait`, or with `--atomic` (Helm 3) or
`--rollback-on-failure` (Helm 4), give `--timeout` a value longer than the
startup probe's budget, for example `--timeout 15m`. Helm's default timeout
is 5 minutes. A shorter timeout can make Helm report a failed upgrade, or
roll it back, while the server is still applying the revisions.

### Turn the automatic migration off

Turn the automatic migration off when the server's database user cannot
create or alter tables, or when you apply the database changes with a
separate job. Set this value:

```yaml
styrmin:
  database:
    migrateOnStart: false
```

The chart passes it to the server as `STYRMIN_DB_MIGRATE_ON_START`. When it
is off, the server applies nothing but still reads the recorded revision. It
starts only when the database is at the latest revision, or at a revision
that this release does not know. Otherwise it exits and changes nothing. Its
message tells you to run `styrmin db migrate`, except for a database created
before v0.1.48, which the last section of this page covers.

`styrmin db migrate` applies the pending revisions whatever the setting says,
and handles every database state the way the server start does. The chart
does not run this command for you. Upgrade in this order:

1. Run `styrmin db migrate` with the image of the release you upgrade to,
   and with a database user that can create and alter tables. The pods of
   the current release keep serving requests, because each revision keeps
   the code of the previous release working.
2. Run `helm upgrade`, as in [Run the upgrade](#run-the-upgrade). The new
   server finds the database at the latest revision and starts.

To run step 1 in the cluster, start a pod that runs the command once, with
the image of the new release. It reads the database host, port and name
from the chart's ConfigMap, `styrmin-config` for a release named `styrmin`,
and the database user from a Secret that you create. `$DB_ADMIN_USER` and
`$DB_ADMIN_PASSWORD` are the user that can create and alter tables:

```shell
kubectl create secret generic styrmin-db-migrate -n styrmin \
  --from-literal=username="$DB_ADMIN_USER" \
  --from-literal=password="$DB_ADMIN_PASSWORD"

kubectl run styrmin-db-migrate -n styrmin --rm -i --restart=Never \
  --image="registry.opsmill.io/opsmill/styrmin:$STYRMIN_VERSION" \
  --overrides='{
    "spec": {
      "containers": [{
        "name": "styrmin-db-migrate",
        "image": "registry.opsmill.io/opsmill/styrmin:'"$STYRMIN_VERSION"'",
        "command": ["styrmin", "db", "migrate"],
        "envFrom": [{"configMapRef": {"name": "styrmin-config"}}],
        "env": [
          {"name": "STYRMIN_DB_USERNAME", "valueFrom": {"secretKeyRef": {"name": "styrmin-db-migrate", "key": "username"}}},
          {"name": "STYRMIN_DB_PASSWORD", "valueFrom": {"secretKeyRef": {"name": "styrmin-db-migrate", "key": "password"}}}
        ]
      }]
    }
  }'

kubectl delete secret styrmin-db-migrate -n styrmin
```

The pod prints `All migrations applied successfully. The database is at
revision <revision>.`, and `--rm` deletes it when the command ends.

### Roll back an upgrade

To go back to the previous release, restore the database that you
[backed up](#back-up-the-database) before the upgrade, then run
`helm rollback`. What Styrmin recorded after the backup is lost.

1. Stop the server:

   ```shell
   kubectl scale -n styrmin --replicas=0 deployment/styrmin-server
   kubectl wait -n styrmin --for=delete pod --timeout=2m \
     -l app.kubernetes.io/component=server
   ```

2. Restore the database. This deletes the current one:

   ```shell
   kubectl exec -i -n styrmin styrmin-postgresql-0 -- sh -c \
     'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_restore -U "$POSTGRES_USER" --clean --create --exit-on-error -d postgres' \
     < styrmin.dump
   ```

3. Go back to the previous release, which also starts the servers again:

   ```shell
   helm rollback styrmin -n styrmin --wait --timeout 15m
   ```

### Upgrade to the release without Prefect

Styrmin no longer installs Prefect. The server runs its workflows itself and
stores them in the Styrmin database, and the agent claims its work from the
Styrmin API. See [Architecture](../concepts-and-architecture/architecture.md).

When you upgrade from a release that installed Prefect, do these steps in
addition to the ones above.

#### Wait until no work runs

Work that runs during this upgrade does not continue on the new release. When
the new server applies the database changes, it fails each task, backup and
restore that has not ended, with the message "Styrmin was upgraded to a release
without Prefect while this work was in progress, so it did not finish. Request
it again."

When you [turn the automatic migration off](#turn-the-automatic-migration-off),
`styrmin db migrate` makes this change. Check that no work runs before you run
that command, and request no work until the new release has started.

To check that no work runs:

1. List the tasks, and check that none has the status `pending` or `running`:

   ```shell
   styrminctl tasks list
   ```

2. For each deployment, check that no backup is `pending` or `in_progress`:

   ```shell
   styrminctl backups list <deployment> --status in_progress
   styrminctl backups list <deployment> --status pending
   ```

3. For each recent backup, check that no restore is `pending` or
   `in_progress`:

   ```shell
   styrminctl backups restore-list <backup-id> --status in_progress
   styrminctl backups restore-list <backup-id> --status pending
   ```

#### Remove the values that no longer have an effect

Delete these values from your values files:

- `prefect-server`, with every value under it;
- `styrmin.workflow`;
- `taskWorkerReplicaCount`, `taskWorkerQuerySeconds` and
  `taskWorkerResources`;
- `styrmin-agent.agent.workPool` and `styrmin-agent.agent.prefectApiUrl`
  (`agent.workPool` and `agent.prefectApiUrl` in the agent chart).

Helm deletes the Prefect server and the `task-worker` Deployment during the
upgrade.

#### Check the agent token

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

#### Migrate your own drivers

Drivers whose `actions.py` uses the earlier action format no longer load.
Migrate them before you load them again. See
[Migrating driver actions](../drivers/migrating-driver-actions.md).

#### Delete the Prefect database

The upgrade leaves the database `prefect` in PostgreSQL. No Styrmin release
without Prefect reads it. It holds the history of the earlier flow runs, and
S3 keys of backup storage locations. Keep it while you may still roll back,
then delete it:

```shell
kubectl exec -n styrmin styrmin-postgresql-0 -- sh -c \
  'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE prefect"'
```

#### Roll back to a release with Prefect

Follow [Roll back an upgrade](#roll-back-an-upgrade), with these differences:

- Restore the database `prefect` too if you deleted it.
- Load again each driver version that you loaded with the new release.

#### Settings of the agent in this release

New values, with their defaults. In the `styrmin` chart they are under
`styrmin-agent.`:

| Value | Default | What it sets |
| --- | --- | --- |
| `agent.token.existingSecret` | `styrmin-secrets` | The Secret, in the agent's namespace, that holds the agent token |
| `agent.token.key` | `agent-token` | The key of the token in that Secret |
| `agent.maxConcurrentOperations` | `8` | The number of agent operations the agent executes at once. An operation that waits for a task that its hook started is not counted. Whatever the value, at most 8 creations and 8 upgrades are in progress at once |
| `agent.actions.maxMemoryMb` | `64` | The memory limit of one driver hook, in MiB |
| `agent.actions.maxCpuSeconds` | `30` | The interpreter-time limit of one driver hook, in seconds |
| `agent.actions.timeoutSeconds` | `3600` | The wall-clock limit of one driver hook, in seconds |
| `agent.networkPolicy.enabled` | `true` | Creates the agent's NetworkPolicy |
| `agent.networkPolicy.styrminApi` | the pods labeled `app.kubernetes.io/name: styrmin` and `app.kubernetes.io/component: server`, port `8000` | The Styrmin API server that the agent may connect to |
| `agent.networkPolicy.kubernetesApi.cidrs` | `[]` | The addresses of the Kubernetes API server |
| `agent.networkPolicy.kubernetesApi.ports` | `[443, 6443]` | The ports of the Kubernetes API server, used when the chart cannot read them |
| `agent.networkPolicy.extraEgress` | `[]` | More egress rules, as NetworkPolicy `spec.egress` entries |

#### The agent's NetworkPolicy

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

### Database created before v0.1.48

The server refuses a database that has Styrmin tables, no recorded revision,
and no index `ix_backup_instance_id` on `backup.instance_id`. Revision
`9548830f81cd` added this index in v0.1.48. Servers of v0.2.6 and earlier
created missing tables at start, but did not add columns or indexes to
existing tables. So a database created before v0.1.48 has the tables of
later releases, but not all of their columns and indexes.

The server changes nothing in such a database. It exits and logs:

```text
The database has no recorded revision and was created before Styrmin v0.1.48. Nothing was changed. Either reinstall Styrmin with an empty database, or bring the schema to revision 859c9d31dc11 by hand and run `styrmin db stamp 859c9d31dc11`. See https://docs.styrmin.app/docs/installation/upgrade#database-created-before-v0148
```

You have two ways forward:

- Reinstall Styrmin with an empty database. The server builds the schema
  from the revisions when it starts. The records of the old database are not
  carried over.
- Bring the schema to revision `859c9d31dc11` by hand. This is the schema
  that Styrmin v0.2.6 builds on an empty database. Add the columns, indexes
  and constraints that your database lacks (see
  [Find what your schema lacks](#find-what-your-schema-lacks)), then record
  the revision:

  ```shell
  styrmin db stamp 859c9d31dc11
  ```

  Run the command with the image of the release you upgrade to, with the
  same `STYRMIN_DB_*` settings as the server. `styrmin db stamp` records the
  revision and does not change the schema. At its next start, the server
  applies the revisions after `859c9d31dc11`.

#### Find what your schema lacks

Compare your schema with the one that v0.2.6 builds on an empty database:

1. Create an empty database on the same PostgreSQL server, for example
   `styrmin_reference`.
2. Run `styrmin db migrate` against it with the image of v0.2.6. To run it
   in the cluster, use the pod of
   [Turn the automatic migration off](#turn-the-automatic-migration-off)
   with `STYRMIN_VERSION=0.2.6`, and add
   `{"name": "STYRMIN_DB_NAME", "value": "styrmin_reference"}` to its `env`
   list. The database is then at revision `859c9d31dc11`.
3. Dump both schemas and compare them. The database of the chart is named
   `styrmin`:

   ```shell
   pg_dump --schema-only -h <host> -U <user> styrmin_reference > reference.sql
   pg_dump --schema-only -h <host> -U <user> styrmin > current.sql
   diff reference.sql current.sql
   ```

The lines that start with `<` are in the reference schema only. Some
differences need no change, because every database that a server of
v0.1.48 to v0.2.6 built has them too, and the server records
`859c9d31dc11` on such a database as it is:

- the order of the columns of a table;
- `DEFAULT CURRENT_TIMESTAMP` in the reference where your schema has
  `DEFAULT now()`;
- the order of the values of an enum type, when both have the same values;
- the names of foreign keys;
- the table `alembic_version`, which `styrmin db stamp` creates;
- the `\restrict` and `\unrestrict` lines, which differ in every dump.

Drop the database `styrmin_reference` when you are done.

### Related pages

- [Install Styrmin on a local vCluster](./vcluster-local.md) and
  [Install Styrmin on DigitalOcean](./digitalocean.md): the install
  commands and values files.
- [Configuration](../reference/configuration.md): the
  `STYRMIN_DB_MIGRATE_ON_START` setting.
- [Beta status](../beta-status.md): the changes to make before you upgrade
  from the alpha.
