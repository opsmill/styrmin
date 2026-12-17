# ADR-091: The Server Applies Pending Database Revisions at Start

**Status**: Accepted
**Date**: 2026-12-16
**Source**: [issue #641](https://github.com/opsmill/styrmin/issues/641);
[specs/034-startup-migrations/](../../specs/034-startup-migrations/) (spec, plan,
[research](../../specs/034-startup-migrations/research.md) R1 to R10,
[data model](../../specs/034-startup-migrations/data-model.md), contracts
[server start](../../specs/034-startup-migrations/contracts/server-start.md),
[CLI](../../specs/034-startup-migrations/contracts/cli.md) and
[configuration](../../specs/034-startup-migrations/contracts/configuration.md))
**Amends**: [ADR-001](0001-alembic-database-migrations.md). The server no longer builds the schema
with `create_all()` at start: it applies the revisions. A database built by `create_all()` no
longer needs `styrmin db stamp`, which now takes a revision. Test fixtures still use
`create_all()`.
**Related**: user page [Upgrade Styrmin](../../docs/docs/installation/upgrade.md); developer guide
[database-migrations.md](../guides/database-migrations.md).

## Context

When a Styrmin release changed the database schema, the person who upgraded Styrmin had to run
`styrmin db migrate`. The Helm chart never ran it, the server only created the missing tables when
it started (`init_db()`, which ran `SQLModel.metadata.create_all()`), and the user documentation did
not mention the command. An install upgraded with `helm upgrade` alone would run code that reads
columns the database does not have. [PR #631](https://github.com/opsmill/styrmin/pull/631), which
adds the column `backup.description` in revision `a2a102e37495`, is the first change that would hit
this. The spec says this is deduced from the code, and that nobody reproduced it
([spec](../../specs/034-startup-migrations/spec.md), "Problem").

Every install created from the chart on v0.1.48 to v0.2.6 has a database that `create_all()` built,
with no recorded revision. `styrmin db stamp` took no revision and always recorded `head`, the
latest revision of the image that ran it. With an image that contains PR #631, it would record
`a2a102e37495` without applying it.

Fatih Acar proposed two of the decisions below, and they were agreed on 2026-12-16: treat a database
without a recorded revision as v0.2.6 (decision 5), and a setting that turns the migration at
start off (decision 6). The spec lists the details that he has not reviewed yet
([spec](../../specs/034-startup-migrations/spec.md), "Review Status and Open Decisions").

## Decision

### 1. One function, called by the application start and by three commands

`migrate_database()` in [migrate.py](../../backend/styrmin_backend/db/migrate.py) brings the
database to the heads of the script directory. It replaces `init_db()`, which is removed. Four
entrypoints call it (research R1):

- the application start, `app_initialization` in
  [app.py](../../backend/styrmin_backend/server/app.py). docker compose starts the server with
  `fastapi dev`, which never goes through `styrmin server start`;
- `styrmin server start` ([server.py](../../backend/styrmin_backend/cli/server.py)), before
  `uvicorn.run()`. With `--workers N`, uvicorn restarts a process that dies, without end, so a failed
  revision in the application start alone would never stop the command. Run before uvicorn, a
  failure exits the command with code 1. Each uvicorn process then runs the application start,
  which calls the function again and finds nothing to apply;
- `styrmin db migrate` and `styrmin db init` ([db.py](../../backend/styrmin_backend/cli/db.py)), so
  that the command handles a database without a recorded revision as the server start does.

The function creates its own engine with `NullPool` and waits for the database on it. It never
uses the application's cached engine, so `styrmin server start`, which runs it in `asyncio.run()`,
leaves no connection of a closed event loop to uvicorn. The logging set-up moved into one
idempotent function, `configure_logging()` in
[logging.py](../../backend/styrmin_backend/server/logging.py), because the command and the
application start now both configure logging in the same process. For the same reason, the
telemetry line of spec 020 is logged once per process by `log_startup_message()`: `styrmin server
start` logs it before its database step, which waits for the database, so the line appears when
the database is down; the application start that uvicorn then runs in the same process does not
log it again.

### 2. Alembic runs on the caller's connection

`migrations/env.py` uses the connection passed in `config.attributes["connection"]` when there is
one, and keeps its `asyncio.run()` path otherwise, which `styrmin db downgrade`, `status` and `stamp`
use. `migrate_database()` calls Alembic's command API inside `AsyncConnection.run_sync()`, because
`asyncio.run()` fails inside a running event loop (research R2).

### 3. One transaction for the whole start

The lock (decision 4), the reading of the state, the stamp of `859c9d31dc11` and the upgrade run in
one transaction on one connection. The function commits only when every step succeeds; any error
rolls back everything (research R3).

- Alembic opens no transaction of its own when the connection is already in one, so the caller's
  transaction covers every revision.
- On SQLite, Python's `sqlite3` module does not open a transaction before a DDL statement, so a
  failed upgrade left an empty `alembic_version` table behind. The engine of the function uses
  SQLAlchemy's recipe for transactional DDL on aiosqlite (`isolation_level = None` on connect,
  `BEGIN` on begin). The application's own engine does not change.
- A revision must therefore run inside a transaction: no `autocommit_block()` and no
  `CREATE INDEX CONCURRENTLY`. The rule is in the
  [migrations guide](../guides/database-migrations.md#rules-for-revisions).
- The failed revision is the first revision of the upgrade path that Alembic's `on_version_apply`
  callback did not report.

### 4. One process applies the revisions, the others wait

On PostgreSQL, the transaction starts with the lock (research R4):

1. `SELECT pg_try_advisory_xact_lock(<key>)`. When it returns false, the process logs at INFO
   `another server process is applying database revisions; waiting`.
2. `SELECT pg_advisory_xact_lock(<key>)`. PostgreSQL releases the lock at commit or rollback.
3. `SET LOCAL lock_timeout = '10s'`, once the lock is held.

The key is the literal `0x737479722D6D6967`, the ASCII of `styr-mig`. The state is read after the
lock, so a process that waited finds the revisions that the first one applied, and applies nothing.

The lock timeout limits how long a revision waits for a table lock. A revision's `ALTER TABLE` waits
for the transactions of the previous release's pod on that table, and that pod's new queries queue
behind it. With the timeout, the revision fails, everything rolls back, Kubernetes restarts the
container, and the previous release's pod keeps serving. The timeout is set after the advisory lock,
so it does not limit the wait for another server process.

SQLite has no lock between processes. The documentation says that SQLite supports one server
process.

### 5. A database without a recorded revision is taken as v0.2.6, after an index check

The function reads the recorded revisions with `MigrationContext.get_current_heads()`; a missing
`alembic_version` table and an empty one both mean "no recorded revision" (research R5). Without a
recorded revision, it lists the tables:

- none of the tables of `SQLModel.metadata` exists: the database is empty, and every revision is
  applied. Tables of other applications do not count;
- some exist and `backup` has the index `ix_backup_instance_id` on `["instance_id"]`: the function
  records `859c9d31dc11`, then applies the revisions after it;
- some exist and the index is missing: the function raises `DatabaseTooOldError` and changes
  nothing.

`859c9d31dc11` is the latest revision of every release from v0.1.50 to v0.2.6; no revision file
changed between those tags. Revision `9548830f81cd` adds `ix_backup_instance_id` and first ships in
v0.1.48, and `create_all()` builds the same index from `Backup.instance_id`. `create_all()` adds no
index to an existing table, so a database created before v0.1.48 lacks it, even after later
upgrades. [test_v0_2_6_baseline.py](../../backend/tests/unit/db/test_v0_2_6_baseline.py) checks that
both revisions exist, that `9548830f81cd` is an ancestor of `859c9d31dc11`, and that the model still
declares the index.

With a recorded revision, a revision that no script has is "unknown": the function applies nothing,
logs a warning that a rollback of one release is supported and that names the head of the code as
the target of `styrmin db downgrade`, and returns. Otherwise the function
applies the pending revisions with `upgrade heads`.

### 6. A setting turns the migration at start off

`DatabaseSettings.db_migrate_on_start` ([config.py](../../backend/styrmin_backend/config.py)),
environment variable `STYRMIN_DB_MIGRATE_ON_START`, default `true`. The chart value
`styrmin.database.migrateOnStart` writes it to the Styrmin ConfigMap. The chart reads the value with
`dig` and a default of `true`, because a release upgraded with `--reuse-values` from an older chart
has no such value (research R6).

The setting acts on the application start and on `styrmin server start` only. `styrmin db migrate`
and `styrmin db init` always apply the revisions, because they are the commands to run when the
setting is off. When it is off, the function takes the same lock, reads the same state, writes
nothing, and raises `DatabaseBehindError`, whose message names `styrmin db migrate`, for every
state except "up to date" and "unknown revision". The ConfigMap is shared with the task worker,
which does not run the server start, so the key has no effect there.

### 7. Typed errors, and no secret in the log

`DatabaseTooOldError`, `RevisionFailedError` and `DatabaseBehindError` are subclasses of
`DatabaseMigrationError` (Constitution §IV). A failure to record `859c9d31dc11` raises
`StampFailedError`, a subclass of `RevisionFailedError`. They never reach GraphQL, so they are not
`ServiceError` subclasses. Each message is complete on its own, and the message of a failed revision
ends with what to do next. The application start logs the
error and raises it again, so uvicorn exits with code 3; the three commands print it and exit with
code 1. Log lines name revisions and never format the engine URL, which holds the password; the
loguru redaction patcher redacts only `extra` fields, so a test checks the captured log of a failed
start (research R7). The function's engine has `hide_parameters=True`, so the message of a failed
statement does not list the parameters that a data revision binds, such as a value read from a
secret column.

### 8. The chart gives the server start 600 seconds with a startup probe

The server answers `/health` only after the application start completes, because uvicorn opens its
socket after it. The chart uses one `/health` for liveness and readiness, and its liveness probe
restarted the pod after about 75 seconds, which would stop a long migration and start it again
without end. The chart now renders `startupProbe` on the `styrmin-server` container: `/health` on
port `http`, `periodSeconds: 10`, `failureThreshold: 60`, `timeoutSeconds: 5`, so 600 seconds
(research R9). The liveness and readiness probes keep their values. `startupProbe: null` removes the
probe; `startupProbe: {}` does not, because Helm merges an empty map with the default.

### 9. `styrmin db stamp` requires a revision

`styrmin db stamp REVISION`, with `REVISION` positional and required (also accepted as
`--revision`). Without it, Cyclopts prints a usage error and the command exits with code 1. With the
automatic stamp of decision 5, nobody needs the command in the normal path; it stays for a database
whose schema someone brought to a revision by hand (research R8).

## Consequences

- An install upgrades with `helm upgrade` alone, including an install created on v0.1.48 to v0.2.6.
  The local E2E test `test_helm_upgrade_from_v0_2_6_applies_the_revisions` installed chart and
  image v0.2.6, created a record, and upgraded to the working tree with a server start delayed by
  180 seconds. The server recorded `859c9d31dc11`, the pod became ready with `restartCount` 0, and
  the record was still listed
  ([local-validation.md](../../specs/034-startup-migrations/local-validation.md)). No revision
  follows `859c9d31dc11` yet, so that run applied no revision after the stamp.
- A new install builds its schema from the revisions, not from `create_all()`. Any difference
  between the two would reach every new install, so
  [test_migrations_match_models.py](../../backend/tests/unit/db/test_migrations_match_models.py)
  compares the schema that the revisions build with the models, on PostgreSQL and SQLite. At v0.2.6
  it found no difference (research R10), so no model or revision changed.
- A revision must keep the code of the previous release working, because that code keeps serving
  during a rolling update and runs again after a `helm rollback`. The rules are in the
  [migrations guide](../guides/database-migrations.md#rules-for-revisions); code review checks them.
- A failed revision leaves the database as it was. With one replica and the default rolling update,
  the previous release's pod keeps serving while the new pod restarts.
- A start through `styrmin server start` checks the database twice. The second check, in the
  application start, logs that there is nothing to apply.
- `styrmin db stamp` without a revision now fails. The changelog fragment `641.changed.md` states
  it.
- A new task worker can start before the new server has migrated, because its init container waits
  for a `/health` that the previous release's pod answers. Only the daily session clean-up flow
  reads the database directly (spec, edge cases). No code change.
- A database created on v0.1.48 or v0.1.49 is recorded at `859c9d31dc11`, although three revisions
  of v0.1.50 that change data only never ran on it (deduced, not checked). This was already the case
  before.
- `helm rollback` from the first release with this change to v0.2.6 passed in step 11.5 of the
  [local validation](../../specs/034-startup-migrations/local-validation.md): the v0.2.6 server
  became ready with 0 restarts on the newer schema, the recorded revision and the schema stayed the
  same, and a later `helm upgrade` applied nothing.
- Not verified:
  - A migration that itself takes minutes. The E2E test delays the start by 180 seconds before
    `styrmin server start`. In its passing run, recording `859c9d31dc11` took 56 milliseconds by
    the log timestamps, and no revision followed it.
  - The advisory lock behind PgBouncer in transaction pooling mode (deduced from PgBouncer's
    documentation in research R4).

## Alternatives considered

- **Migrate only in the application start.** Rejected: with `--workers N`, a failed revision makes
  uvicorn restart its processes without end.
- **Migrate only in `styrmin server start`.** Rejected: docker compose and any `uvicorn …:app`
  start would skip it.
- **A Helm hook Job or an init container that runs `styrmin db migrate`.** Rejected: docker compose
  would still need the server to migrate, a `pre-upgrade` hook Job runs before the new pods with no
  rollback of the Helm release when it fails halfway, and the PRD asks the server to apply the
  revisions.
- **Alembic in a worker thread with its own engine.** Rejected: a second connection cannot share
  the transaction and the lock.
- **`transaction_per_migration=True`.** Rejected: a failure would leave the database at an
  intermediate revision, and the stamp of `859c9d31dc11` would be committed without the revisions
  after it.
- **A session-level advisory lock.** Rejected: it needs an explicit unlock.
- **A lock row in a table.** Rejected: the table would have to exist before the first revision.
- **Kubernetes leader election.** Rejected: it does not cover `--workers N` in one pod or docker
  compose.
- **Record the head of the code on a database without a recorded revision.** Rejected: it would
  mark PR #631's revision as applied without running it.
- **Compare the whole schema before recording `859c9d31dc11`.** Rejected: `859c9d31dc11` changes data
  only, so a schema comparison cannot prove that a database matches it. One index tells a database
  created before v0.1.48.
- **An optional revision for `styrmin db stamp` that defaults to `head`.** Rejected: anyone who
  follows an old copy of the guide would record PR #631's revision without applying it.
- **`strategy: Recreate` for the server Deployment, or answering `/health` during the migration.**
  Out of scope (spec). With one `/health` for liveness and readiness, the server cannot answer
  liveness during the migration without also declaring itself ready.

## Open points

- Fatih Acar has not reviewed the fixed revision `859c9d31dc11` with the index check, the revision
  check when the setting is off, or the name of the setting (spec, "Review Status and Open
  Decisions").
- Whether the upgrade E2E test should run in CI. It needs a shard of its own, because a second
  Styrmin install cannot share a shard's cluster, and a new shard is a CI change that needs
  approval.
- A release upgraded with `--reuse-values` from a chart without `startupProbe` may render no startup
  probe, because `--reuse-values` does not read the default values of the new chart and the template
  renders the probe only when the value is set. Deduced from the template and `helm upgrade --help`;
  not tested. The [Upgrade Styrmin](../../docs/docs/installation/upgrade.md) page tells the reader to
  pass the values file with `-f`.
- Nobody has checked that the database of OpsMill's public sandboxes has the v0.1.48 index (spec,
  edge cases).
