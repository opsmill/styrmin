# Research: The server applies pending database migrations when it starts

**Feature**: [spec.md](spec.md) | **Date**: 2026-12-16

Each decision lists its evidence. "Run" means the check was run on 2026-12-16 on commit `653c41fe` (v0.2.6) with the scripts kept in the session scratchpad; "read" means the source was read; "deduced" means it was neither run nor read directly.

Library versions in `uv.lock`, read from the virtual environment: Alembic 1.18.4, SQLAlchemy 2.0.48, SQLModel 0.0.38, uvicorn 0.42.0.

## R1. Where the migration runs

**Decision**: One function in the database layer, `migrate_database()` in `backend/styrmin_backend/db/migrate.py`, called from four places:

1. The application start (`app_initialization` in `server/app.py`), in place of `init_db()`.
2. `styrmin server start`, before `uvicorn.run()`.
3. `styrmin db migrate`.
4. `styrmin db init`.

**Rationale**:

- The application start must run it, because docker compose starts the server with `fastapi dev backend/styrmin_backend/server/app.py` (`docker-compose.yml` line 53, read), which never goes through `styrmin server start`.
- `styrmin server start` must also run it before uvicorn creates its processes. With `--workers N` (N > 1), uvicorn's process supervisor restarts a process that dies, without end (`uvicorn/supervisors/multiprocess.py`, `keep_subprocess_alive`, read), and the supervisor exits with code 3 only when it runs one process (`uvicorn/main.py` lines 613-614, read). With the migration only in the application start, a failed revision with `--workers 2` would loop forever instead of exiting with a non-zero code (FR-004). Run before uvicorn, a failure exits the command with code 1 before any process starts. Each process then runs the function again and finds nothing to apply.
- With one process (the chart's default: `args: []`, `helm/styrmin/values.yaml` line 15, read), an exception in the application start makes uvicorn log "Application startup failed. Exiting." and exit with code 3 (`uvicorn/lifespan/on.py` lines 58-60 and `uvicorn/main.py` line 614, read).
- `styrmin db migrate` must behave like the start on a database without a recorded revision (FR-003), so it calls the same function. `styrmin db init` runs the same `upgrade head` today (`cli/db.py`, read) and would fail on a database built by `create_all`, so it calls the same function too.

**Alternatives considered**:

- Only in the application start. Rejected: a failure loops forever with `--workers N`.
- Only in `styrmin server start`. Rejected: docker compose and any `uvicorn …:app` start would skip it.
- A Helm hook Job or an init container that runs `styrmin db migrate`. Rejected: the docker compose start would still need the server to migrate, a `pre-upgrade` hook Job runs before the new pods with no rollback of the Helm release when it fails halfway, and the PRD asks the server itself to apply the revisions.

**Consequence found by the critique (E1)**: `wait_for_database()` uses the cached engine of `get_async_engine()`, which keeps its connections in a pool (`db/utils.py` lines 50-57 and 73, read). Called inside `asyncio.run()` before `uvicorn.run()`, it would leave asyncpg connections of a closed event loop in that pool, and uvicorn, which runs the application in the same process when it runs one process, would reuse them (deduced from asyncpg's design, not reproduced). So `migrate_database()` creates its own `NullPool` engine and waits for its first connection itself, through a helper shared with `wait_for_database()` that takes the engine. `styrmin server start` never touches the cached engine.

**Consequence found while reading**: the application start configures loguru with `logger.remove(0)` (`server/app.py` line 48, read). With one process, uvicorn runs the application start in the same process as `styrmin server start`. If the command configures logging first, `logger.remove(0)` raises `ValueError` because handler 0 is already removed (deduced from loguru's API). The logging set-up moves into one idempotent function in `server/logging.py`, used by both.

## R2. How the server calls Alembic from its event loop

**Decision**: `migration/env.py` uses a connection passed in `config.attributes["connection"]` when there is one (Alembic's documented "sharing a connection" pattern), and keeps today's `asyncio.run()` path otherwise, so `styrmin db downgrade` and `styrmin db status` keep working unchanged. `migrate_database()` opens an async connection, starts a transaction, and calls Alembic's command API inside `AsyncConnection.run_sync()`.

**Rationale**: `env.py` calls `asyncio.run()` today (line 56, read), which fails inside a running event loop. `run_sync()` runs the synchronous Alembic code on the same connection in SQLAlchemy's greenlet. Run: `command.stamp()` and `command.upgrade()` both worked inside `run_sync()` on PostgreSQL 16 and SQLite (`tx_experiment.py`).

**Alternatives considered**: running Alembic in a worker thread with its own engine (`asyncio.to_thread`). Rejected: a second connection cannot share the transaction and the lock of R3.

## R3. One transaction for the whole start, and what a failure leaves

**Decision**: `migrate_database()` runs, in one transaction on one connection: the lock (R4), the reading of the database state, the stamp of `859c9d31dc11` when needed, and the upgrade. It commits only when every step succeeds; any error rolls everything back.

**Rationale**:

- When the connection is already in a transaction, Alembic's `begin_transaction()` returns a context that does nothing (`alembic/runtime/migration.py` lines 416-417, `_in_external_transaction`, read), so the caller's transaction covers every revision.
- Run on PostgreSQL 16: a database built by `create_all`, then in one transaction `stamp 859c9d31dc11` and `upgrade head` with a test revision that adds a column and raises. After the rollback, no `alembic_version` table exists and the column does not exist: the database is exactly as before the start (FR-004).
- Run on SQLite with the default driver behaviour: after the same failure, the column is gone and no revision is recorded, but an empty `alembic_version` table remains. Python's `sqlite3` module does not open a transaction before DDL statements, so the `CREATE TABLE alembic_version` was committed immediately.
- Run on SQLite with SQLAlchemy's documented recipe for transactional DDL on aiosqlite (set `isolation_level = None` on connect, emit `BEGIN` on begin): after the same failure, nothing remains, as on PostgreSQL.
- Run on SQLite with the same recipe: every revision from an empty file to `859c9d31dc11` applies in one transaction, including the revisions that rebuild tables in batch mode.
- No revision uses `autocommit_block()` or `CREATE INDEX CONCURRENTLY` (grep in `migrations/versions/`, run), so every existing revision can run inside one transaction.

**Consequences**:

- The engine that `migrate_database()` creates for SQLite registers the two event listeners of the recipe. The application's own engine does not change.
- The migrations guide gets a rule: a revision must run inside a transaction; `autocommit_block()` is not allowed, because the server applies every pending revision in one transaction.
- Which revision failed is found with Alembic's `on_version_apply` callback (run: the callback fired for the stamp step `859c9d31dc11` before the failure). The failed revision is the first revision of the upgrade path that the callback did not report.

**Alternatives considered**: `transaction_per_migration=True`. Rejected: a failure would leave the database at an intermediate revision, which FR-004 forbids, and the stamp of FR-003 would be committed without the revisions after it.

## R4. One process applies the revisions; the others wait

**Decision**: On PostgreSQL, the transaction of R3 starts with the lock, in three statements:

1. `SELECT pg_try_advisory_xact_lock(<constant 64-bit key>)`. When it returns false, log at INFO that another server process is applying database revisions and that this one waits.
2. `SELECT pg_advisory_xact_lock(<key>)`. The lock is released at commit or rollback.
3. `SET LOCAL lock_timeout = '10s'`, once the lock is held.

The state is read after the lock is taken, so a process that waited finds the revisions applied by the first one and applies nothing. On SQLite there is no lock; the documentation says that SQLite supports one server process.

The log line of step 1 shows why a start is slow, and lets the FR-005 test prove that a process waited, instead of passing with processes that never overlapped (critique E6).

The lock timeout of step 3 limits how long a revision waits for a table lock. A revision's `ALTER TABLE` waits for the old pod's transactions on that table, and the old pod's new queries queue behind it, so an old-pod transaction left open would stall them (PostgreSQL lock queue, documentation, not reproduced). With the timeout, the revision fails, everything rolls back, the pod restarts and retries, and the old pod keeps serving (critique E3). It is set after the advisory lock, so a process that waits for the advisory lock is not limited by it.

**Rationale**: A transaction-level advisory lock needs no unlock call and cannot leak if the process dies (PostgreSQL releases it with the session). It also works behind PgBouncer in transaction pooling mode, where a session-level lock would not (PgBouncer documentation, deduced). In PostgreSQL's default `READ COMMITTED` isolation, each statement sees the data committed before it starts, so the statements after the lock see the latest recorded revision (PostgreSQL documentation, deduced; to be proved by the FR-005 test with three processes).

**Alternatives considered**:

- `pg_advisory_lock` (session level). Rejected: it needs an explicit unlock.
- A lock row in a table. Rejected: the table would have to exist before the first revision.
- Kubernetes leader election. Rejected: it does not cover `--workers N` in one pod or docker compose.

## R5. Reading the database state

**Decision**: After the lock, inside the transaction:

1. Read the recorded revisions with Alembic's `MigrationContext.get_current_heads()`. A missing `alembic_version` table or an empty one both mean "no recorded revision".
2. With a recorded revision:
   - unknown to the code's script directory → "unknown revision" (FR-008);
   - equal to the heads → "up to date";
   - otherwise → "behind".
3. Without a recorded revision, list the tables with `sqlalchemy.inspect()`:
   - no table of Styrmin's metadata → "empty";
   - some → "built by `create_all`". Then look for the index `ix_backup_instance_id` on `backup` (columns `["instance_id"]`): present → "v0.2.6 schema", missing (or no `backup` table) → "created before v0.1.48".

**Rationale**:

- Tables that are not Styrmin's (for example in a database shared with another application) do not make an empty Styrmin database look non-empty.
- The index name is the one `create_all` gives from the model (`Backup.instance_id`, `index=True`, `db/models.py` line 684, read) and the one revision `9548830f81cd` creates (read). Release tags were checked: v0.1.47 has no `9548830f81cd`, v0.1.48 has it, v0.1.50 is the first with `859c9d31dc11`, and no revision file changed between v0.1.50 and v0.2.6 (run).

**Constants**: `V0_2_6_REVISION = "859c9d31dc11"` and the index `("backup", "ix_backup_instance_id")`. A unit test checks that both revisions exist in the script directory and that `9548830f81cd` is an ancestor of `859c9d31dc11`, so a later edit of the history cannot silently break FR-003.

## R6. The setting that turns the automatic migration off

**Decision**:

- Setting: `DatabaseSettings.db_migrate_on_start: bool = True`, environment variable `STYRMIN_DB_MIGRATE_ON_START`. It follows the `STYRMIN_DB_` prefix of `DatabaseSettings` (`config.py` line 171, read) and mirrors Prefect's `PREFECT_SERVER_DATABASE_MIGRATE_ON_START`.
- Chart value: `styrmin.database.migrateOnStart: true`, written to the ConfigMap as `STYRMIN_DB_MIGRATE_ON_START`, next to the other `STYRMIN_DB_*` keys (`helm/styrmin/templates/configmap.yaml` lines 29-32, read).
- The setting acts on the server start only: on the application start and on `styrmin server start`. `styrmin db migrate` and `styrmin db init` always apply the revisions, because they are the commands that the person runs when the setting is off.
- When it is off, the function takes the same lock, reads the same state, writes nothing, and refuses to start for every state except "up to date" and "unknown revision" (spec table).

**Rationale**: The ConfigMap is shared with the task worker (`envFrom` in both Deployments, read). The task worker does not run the server start, so the extra key has no effect there.

## R7. Logging and errors

**Decision**:

- Typed errors in `db/migrate.py`, subclasses of one `DatabaseMigrationError`:
  - `DatabaseTooOldError` (no recorded revision, v0.1.48 index missing);
  - `RevisionFailedError` (carries the failed revision id and the original exception);
  - `DatabaseBehindError` (setting off and the database is not at the latest revision; carries the recorded revision, or none).
- Each error's message says what to do:
  - `DatabaseTooOldError`: the two ways forward and the documentation link;
  - `DatabaseBehindError`: `styrmin db migrate`.
- The application start logs the error and raises it again, so uvicorn exits with code 3.
- `styrmin server start`, `styrmin db migrate` and `styrmin db init` print the message and exit with code 1.
- Log lines name revisions, never the database URL. The function never formats `engine.url`; `STYRMIN_DB_URL` holds the password (`helm/styrmin/templates/_helpers.tpl` line 130, read). The loguru redaction patcher only redacts `extra` fields (`server/logging.py` line 35, read), so it does not protect message text; a test checks that neither the URL nor the password appears in the captured log of a failed start.
- Log lines at INFO:
  - the recorded revision before the start;
  - each applied revision;
  - the revision recorded at the end.
- The warning of FR-008 names the unknown revision and says that a rollback of one release is supported.

**Rationale**: Constitution §IV asks for typed errors. These errors never reach GraphQL, so they are not `ServiceError` subclasses.

## R8. `styrmin db stamp` takes a revision

**Decision**: `styrmin db stamp REVISION`, with `REVISION` a required positional argument. Without it, the command fails with Cyclopts' usage error.

**Rationale**: Today the command takes no revision and records `head` (`cli/db.py` lines 148-170, read). The migrations guide tells people to run it on a database built by `create_all` (read). Keeping `head` as the default would let anyone who follows an old copy of the guide record PR #631's revision without applying it, which is the problem FR-010 removes. With FR-003, nobody needs the command in the normal path. No script, chart or test outside `backend/tests/unit/cli/test_db.py` calls it (grep, run). The changelog fragment states the change.

**Alternatives considered**: an optional revision that defaults to `head`. Rejected for the reason above.

## R9. Startup probe

**Decision**: A `startupProbe` value in `helm/styrmin/values.yaml`, rendered on the server container:

| Field | Value |
| --- | --- |
| `httpGet` | `/health` on port `http` |
| `periodSeconds` | 10 |
| `failureThreshold` | 60 |
| `timeoutSeconds` | 5 |

It gives the start 600 seconds. The liveness and readiness probes do not change. Kubernetes does not run them until the startup probe succeeds (Kubernetes documentation on startup probes, deduced).

**Rationale**:

- The server does not answer `/health` during the start, because uvicorn opens its socket only after the application start completes (PRD, uvicorn 0.42.0 `server.py` lines 104-151).
- Today the liveness probe (`initialDelaySeconds: 15`, `periodSeconds: 20`, `failureThreshold: 3`) restarts the pod after about 75 seconds (`values.yaml` lines 147-156, read).

## R10. Schema comparison test (FR-009)

**Decision**: `backend/tests/unit/db/test_migrations_match_models.py`, on PostgreSQL (the `postgres_url` fixture of `backend/tests/conftest.py`, testcontainers) and SQLite. It applies every revision to an empty database, runs `alembic.autogenerate.compare_metadata()` with `compare_type=True` and `compare_server_default=True` (the options of `env.py`), and asserts an empty list. A second test adds a column to a copy of the metadata and asserts that the comparison reports it, so the first test cannot pass by comparing nothing.

**Evidence**: Run on 2026-12-16: 0 differences on SQLite and 0 on PostgreSQL 16 (`compare_schema.py`). SQLAlchemy warns that it cannot sort the `applicationinstance` and `deployment` tables, which reference each other. The warning is only about the order of the tables: the comparison still reports a missing foreign key between them, on both databases (corrected during the implementation on 2026-12-16; `test_migrations_match_models.py` has a test that proves it). An earlier version of this paragraph said the comparison skipped those foreign keys; that was wrong.

**Consequence**: no difference to fix, so no model or revision changes, and the change adds no revision, as the PRD expects.

## R11. Test fixtures

**Decision**: Test fixtures keep building their databases with `create_all` (ADR-001). The tests of this feature build their databases explicitly:

- "empty": a new SQLite file or a new PostgreSQL database;
- "v0.2.6 database": apply the revisions up to `859c9d31dc11`, then drop `alembic_version`;
- "created before v0.1.48": the v0.2.6 database without `ix_backup_instance_id`;
- "behind": apply the revisions up to the revision before the head;
- "unknown revision": write an unknown id into `alembic_version`.

**Rationale**: Built from the revisions and not from today's models, the "v0.2.6 database" stays a v0.2.6 database after PR #631 changes the models. R10 shows that the revisions and `create_all` build the same schema at v0.2.6. The local proof (quickstart) also uses a database that the v0.2.6 code built with `create_all`.

Tests that need a revision that fails or that waits use a copy of the script directory with one extra revision, as `tx_experiment.py` did. They do not add a revision to the product.

## R12. E2E coverage

**Decision**:

- New test node in `backend/tests/e2e/test_server_database_migrations.py`, markers `ci`, `api_only` and `shard_general`. It reads the stack that the shard already deploys and boots nothing. It checks three things:
  - `styrmin db status`, run in the server pod with `kubectl exec`, shows the head revision;
  - the server Deployment has the startup probe with a budget of at least 600 seconds;
  - the server log has the line that records the revision.
  The model is `test_server_telemetry.py`, which reads the server pod's log and runs a command in it (read).
- A local-only test in the same file, without the `ci` marker, of the user-visible flow: the upgrade from v0.2.6 (User Story 2) with a slow start (User Story 5, FR-006). Three E2E files already have no `ci` marker (`test_deploy_generic_app.py`, `test_deploy_semaphore.py`, `test_infrahub_local_driver_actions.py`, grep, run). The test:
  - depends only on the `vcluster` fixture (`backend/tests/conftest.py` line 142, read), not on `styrmin_deployment`, so it boots no second Styrmin stack in the same cluster;
  - installs chart and image 0.2.6 from `oci://registry.opsmill.io/opsmill/chart/styrmin` (as `docs/docs/installation/vcluster-local.md` does), and creates one record through the API;
  - builds the local image (`docker compose build`, as the `styrmin_deployment` fixture does) and runs `helm upgrade` to `./helm/styrmin` with the chart's `command` value set to `sh -c "sleep 180 && exec styrmin server start"`;
  - asserts four things: the log shows the stamp of `859c9d31dc11`, `styrmin db status` shows the head, the record is still there, and the server pod has `restartCount` 0.
- Why this test is in the first version: Constitution §V requires an E2E of the user-visible flow of a new feature and allows a reviewer to waive it only for bug fixes and small changes. Before a second release with this change exists, the upgrade from v0.2.6 is the only upgrade that can run (critique X1).
- Why it is local-only: in CI it would need its own shard, because a second Styrmin install cannot share a shard's cluster (cluster-scoped objects such as the agent's CRDs), and a new shard is a CI change that needs approval. Whether to add it to CI is open for the reviewer.

**Alternatives considered for FR-006**:

- A copy of the rendered server Deployment with a fake slow `/health`, in its own namespace. Rejected after the critique (E7): it tests the probe values but not the real server, and it is one more local-only test, while the upgrade E2E can delay the real start.
- Patching the shared server Deployment to start slowly. Rejected: it restarts the server under every other test of the shard.
- A CI test. Rejected for now: see "why it is local-only".

## R13. Documentation to update (FR-012)

Found by grep (run):

- `docs/docs/installation/upgrade.md`, new: "Upgrade Styrmin". It covers four things:
  - `helm upgrade` alone applies the database changes;
  - the setting of FR-011;
  - the startup probe and the `--timeout` to give `helm upgrade --wait` or `--atomic`;
  - the section "Database created before v0.1.48" (anchor `#database-created-before-v0148`), which the refusal message links to at `https://docs.styrmin.app/docs/installation/upgrade#database-created-before-v0148`. Existing error messages link to the site the same way, for example `https://docs.styrmin.app/docs/drivers/migrating-env-vars` (`backend/tests/unit/agent/test_render_value_template_env_vars.py` line 54, read). The site URL is `https://docs.styrmin.app` (`docs/docusaurus.config.ts` line 14, read).
- `docs/docs/beta-status.md` (the hidden TODO, lines 131-136);
- `docs/docs/installation/quickstart.md`, `docs/docs/installation/vcluster-local.md`, `docs/docs/installation/digitalocean.md`, `docs/docs/installation/gke.md` where they upgrade or configure the database;
- `docs/docs/reference/configuration.md` (database settings);
- `helm/styrmin/README.md`:
  - the values table, lines 224-229;
  - the upgrade section, line 312;
  it is written by hand, not generated;
- `dev/guides/database-migrations.md`;
- `dev/adr/0001-alembic-database-migrations.md` (a note that points to the new ADR);
- `dev/knowledge/backend/overview.md` line 240;
- `dev/guides/driver-iteration.md` lines 200 and 236;
- `AGENTS.md`;
- `CLAUDE.md`;
- a new ADR, `dev/adr/0091-server-applies-migrations-at-start.md`;
- a towncrier fragment `changelog/641.added.md`.

`CONTEXT.md` does not change: no new domain concept. `dev/knowledge/architecture.md` does not mention `create_all` or migrations (grep, run), so it does not change.
