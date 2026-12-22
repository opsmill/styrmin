# Database Migrations with Alembic

Styrmin uses [Alembic](https://alembic.sqlalchemy.org/) for versioned database schema management. Migrations are stored in `backend/styrmin_backend/db/migrations/versions/`.

## CLI Commands

All migration commands accept an optional `--config-file` parameter.

| Command | Description |
|---------|-------------|
| `styrmin db init` | Same as `styrmin db migrate`, with "Initializing database..." messages |
| `styrmin db migrate` | Bring the database to the latest revision, as the server start does with `STYRMIN_DB_MIGRATE_ON_START=true`, whatever the setting says (see [How the server applies revisions](#how-the-server-applies-revisions)) |
| `styrmin db downgrade [REVISION]` | Rollback to `REVISION` (default `-1`, one step back; `base` un-applies everything) |
| `styrmin db status` | Show current migration version |
| `styrmin db stamp REVISION` | Record `REVISION` without running migrations. `REVISION` is required (also accepted as `--revision`): a revision id, `head` or `base`. Only for a database whose schema was brought to `REVISION` by hand |

## How the server applies revisions

The server applies the pending revisions when it starts, before it serves requests. One function does it, `migrate_database()` in `backend/styrmin_backend/db/migrate.py`. It replaces `init_db()`, which ran `SQLModel.metadata.create_all()` at start and is removed. Four entrypoints call it:

- the application start, `app_initialization` in `backend/styrmin_backend/server/app.py`, which also runs under `fastapi dev` (docker compose) and `uvicorn styrmin_backend.server.app:app`;
- `styrmin server start` (`backend/styrmin_backend/cli/server.py`), before `uvicorn.run()`;
- `styrmin db migrate` and `styrmin db init`.

`styrmin server start` runs it before uvicorn starts its processes, because with `--workers N` uvicorn restarts a process that dies, without end, so a failed revision would never stop the command. Each uvicorn process then runs the application start, which calls the function again and finds nothing to apply. So the log of a start through `styrmin server start` has the lines of the migration, then `The database is at revision <head>, the latest: nothing to apply`.

The function works in one transaction, on its own engine with `NullPool`, never the application's cached engine:

1. On PostgreSQL, it takes a transaction-level advisory lock (`pg_advisory_xact_lock`). A process that finds the lock taken logs `another server process is applying database revisions; waiting` and waits. Once the lock is held, it sets `lock_timeout` to 10 seconds for the rest of the transaction.
2. It reads the recorded revision and the tables, and decides the state of the database (table below).
3. It records `859c9d31dc11` when needed, then runs `upgrade heads`.
4. It commits only when every step succeeds. Any error rolls back everything, the stamp included.

| State | How it is recognised | Setting on, `styrmin db migrate`, `styrmin db init` | Setting off |
|-------|----------------------|------------------------------------------------------|-------------|
| Empty | No recorded revision and none of Styrmin's tables; tables of other applications do not count | Applies every revision | Refuses (`DatabaseBehindError`) |
| v0.2.6 schema | No recorded revision, Styrmin tables, and the index `ix_backup_instance_id` on `backup.instance_id` | Records `859c9d31dc11`, then applies the later revisions | Refuses (`DatabaseBehindError`) |
| Created before v0.1.48 | No recorded revision, Styrmin tables, and no such index | Refuses (`DatabaseTooOldError`) | Refuses (`DatabaseTooOldError`) |
| Behind | A recorded revision that the code knows, not the head | Applies the pending revisions | Refuses (`DatabaseBehindError`) |
| Up to date | The recorded revisions are the heads | Nothing | Nothing |
| Unknown revision | A recorded revision that no script of the code has, as after a `helm rollback` | Nothing, logs a warning that names the `styrmin db downgrade` target, the head of the code | Nothing, logs the same warning |

A revision that raises becomes `RevisionFailedError`, which names the first revision of the upgrade path that did not apply. A failure to record `859c9d31dc11`, for example for a database user that cannot create a table, becomes `StampFailedError`, a subclass of `RevisionFailedError` whose message starts with `Recording revision 859c9d31dc11 (v0.2.6) failed`. All these errors are subclasses of `DatabaseMigrationError`. Each message is complete on its own: it names the failed revision, where the database was left and what to do next, or says what to do. The engine of the function has `hide_parameters=True`, so the message of a failed statement does not list its parameters, which a data revision can read from a secret column. The error text of the driver and of the database is kept, and it can quote a value: asyncpg's `invalid input for query argument $1: '<value>'` and PostgreSQL's `invalid input syntax for type integer: "<value>"` do. `styrmin server start`, `styrmin db migrate` and `styrmin db init` print the message and exit with code 1. The application start logs the error and raises it again, so uvicorn exits with code 3 when the server was started with `uvicorn` or `fastapi dev`. No log line and no message contains the database URL or password: log lines name revisions only. On an unknown revision, `styrmin db migrate` and `styrmin db init` print `Nothing applied. The database is at revision <revision>.` after the warning, and exit with code 0.

`STYRMIN_DB_MIGRATE_ON_START` (Helm value `styrmin.database.migrateOnStart`, default `true`) is read by the application start and `styrmin server start` only. When it is `false`, the function takes the same lock and reads the same state, writes nothing, and refuses every state except "up to date" and "unknown revision".

On SQLite, the engine of the function emits `BEGIN` itself (SQLAlchemy's recipe for transactional DDL on aiosqlite), so a failed revision also rolls back the tables it created. SQLite has no lock between processes: run one server process on SQLite.

`migrations/env.py` runs the revisions on the connection that the caller passes in `config.attributes["connection"]`, inside the caller's transaction, and passes `config.attributes["on_version_apply"]` to Alembic, which reports each applied revision. Without a connection, it keeps its `asyncio.run()` path, which `styrmin db downgrade`, `styrmin db status` and `styrmin db stamp` use.

The reasons for each choice are in [ADR-091](../adr/0091-server-applies-migrations-at-start.md). The design is in [`specs/034-startup-migrations/`](../../specs/034-startup-migrations/). The person who upgrades Styrmin reads [Upgrade Styrmin](../../docs/docs/installation/upgrade.md).

## Creating a New Migration

When you modify models in `backend/styrmin_backend/db/models.py`:

1. Make your model changes (add columns, modify types, add indexes, etc.)

2. Generate a migration. There is **no `alembic.ini`** in this repo and
   `styrmin db` exposes no autogenerate subcommand, so drive Alembic's
   programmatic API with the same `Config` that
   `backend/styrmin_backend/cli/db.py` builds:

   ```bash
   STYRMIN_DB_TYPE=postgres STYRMIN_DB_NAME=styrmin \
   uv run python -c '
   from alembic import command
   from styrmin_backend.cli.db import _get_alembic_config
   command.revision(_get_alembic_config(), message="describe your change", autogenerate=True)
   '
   ```

   Autogenerate diffs `SQLModel.metadata` against a **live database already at
   head**, so point `STYRMIN_DB_*` at one before running it. An empty diff means
   no drift; a non-empty diff is the list of revisions you still owe.

3. Review the generated file in `backend/styrmin_backend/db/migrations/versions/`

4. Apply locally:

   ```bash
   styrmin db migrate
   ```

5. Commit the migration file with your model changes

## Multi-head resolution

If two parallel branches each landed a migration, the chain ends up with two
heads sharing a parent. Adding a third migration that points at one of them
leaves the other dangling. The server start, `styrmin db init` and `styrmin db
migrate` run `upgrade heads`, so they apply both heads and record both
revisions; they do not fail. A command that targets `head` (singular), such
as `styrmin db stamp head`, fails with `Multiple head revisions are present
for given argument 'head'`. A multi-head chain is still a defect: merge it as
described below.

To check the current state:

```bash
uv run python -c '
from alembic import command
from styrmin_backend.cli.db import _get_alembic_config
command.heads(_get_alembic_config(), verbose=True)
'
```

(Or grep `down_revision` across `backend/styrmin_backend/db/migrations/versions/*.py` to spot two files sharing the same parent — that's the head split.)

`backend/tests/unit/db/test_migration_heads.py` fails when the chain has more than one head, so a split shows up in the unit tests as soon as both revisions are on one branch.

When you need to add a migration on top of a multi-head state, write a **merge migration**: a single file whose `down_revision` is a tuple of both heads. Alembic recognises tuples and emits a `merge_revision` linking them. Example pattern:

```python
revision: str = "<your-rev>"
down_revision: Union[str, Sequence[str], None] = ("<head_a>", "<head_b>")
```

`b8c9d0e1f2a3_deployment_deletion.py` and
`a8b9c0d1e2f3_add_driver_fingerprint_and_container_overrides.py` are worked
examples: each merges two heads while also adding new schema.

Do **not** "resolve" by branching from one head and ignoring the other — the
ignored migration's changes will not be applied on a fresh database.

`styrmin db downgrade` defaults to `-1`, which Alembic cannot resolve across a
merge point (`CommandError: Ambiguous walk`) — a merge revision has more than
one predecessor. Pass the target explicitly instead. Naming either parent
un-applies only the merge and restores both heads:

```bash
styrmin db downgrade <one_parent_revision>
```

`styrmin db downgrade base` un-applies the whole chain regardless of merges.

## Rules for revisions

By default, the server applies the pending revisions when it starts. During a `helm upgrade`, the pod of the previous release keeps serving requests while the new pod applies them. Every revision follows these rules:

- **A revision only adds objects.** It adds tables, columns, indexes or constraints. It does not drop or rename an object that the code of the previous release uses, because that code keeps running during the upgrade and runs again after a `helm rollback`. Drop or rename an object one release after the code stopped using it.
- **A new column that cannot be empty has a server default.** Give it `server_default`, not only a model default. The code of the previous release does not set the column: without a server default, PostgreSQL refuses the rows that this code inserts during the upgrade and after a `helm rollback` (`violates not-null constraint`), and refuses to add the column to a table that has rows (`contains null values`).
- **A revision does not use a value that a revision adds to a PostgreSQL enum type.** PostgreSQL refuses a new enum value until the transaction that added it commits (`unsafe use of new value`). The server applies every pending revision of a start in one transaction, so the revision that adds the value and a revision that uses it run in the same transaction whenever both are pending, for example for a person who skips a release.
- **A revision runs inside a transaction.** The server applies every pending revision in one transaction, so a failed revision leaves the database as it was before the start. Do not use `op.get_context().autocommit_block()`, which runs its statements outside the transaction, or `CREATE INDEX CONCURRENTLY` (`postgresql_concurrently=True`), which PostgreSQL refuses inside a transaction.
- **On PostgreSQL, a revision waits at most 10 seconds for a lock.** Once the server holds the migration lock, it sets `lock_timeout` to 10 seconds. When a revision waits longer for a table, for example because a transaction of the previous release's pod holds a lock on it, the revision fails and every revision of the start rolls back. The server exits, and Kubernetes restarts the server container, which tries again.

A person who skips releases gets the revisions of several releases at one start. These rules keep only the previous release working, so a `helm rollback` of one release is what is supported. The user page tells people to restore the databases they backed up before the upgrade when they [roll back](../../docs/docs/installation/upgrade.md#roll-back-an-upgrade).

`backend/tests/integration/db/test_migrations_match_models.py` checks that the revisions build the schema that the models describe, on PostgreSQL and SQLite. It fails when a model changes without a matching revision.

## Writing portable migrations

Every revision must apply on **both** backends: PostgreSQL (`asyncpg`) is
production, SQLite is the default dev backend. SQLite is the more permissive of
the two, so a revision that only ever ran there can still be broken.

- **Order `create_table` calls by dependency.** PostgreSQL rejects a
  `REFERENCES` clause naming a table that does not exist yet; SQLite accepts it.
  Autogenerate emits the correct order only when the foreign keys form a DAG —
  when they contain a cycle SQLAlchemy's topological sort gives up and falls
  back to alphabetical order, which is almost always wrong.
- **Break foreign-key cycles with a deferred `create_foreign_key`.** Create both
  tables first, omitting one side's foreign key, then add it inside
  `op.batch_alter_table` (PostgreSQL gets `ALTER TABLE ... ADD CONSTRAINT`,
  SQLite rebuilds the table). Always **name** the constraint so `downgrade` can
  drop it without relying on a naming convention — and it must drop it, because
  neither table can be dropped while the cycle is closed.
  `4586e6747b1d_initial_schema.py` is the worked example
  (`applicationinstance` ↔ `deployment`).
  `sa.ForeignKeyConstraint(..., use_alter=True)` does *not* help here:
  `use_alter` is honoured by `metadata.create_all()`, not by `op.create_table`.
- **Create each PostgreSQL enum type exactly once.** `op.create_table` emits
  `CREATE TYPE` for every enum column it sees (with `checkfirst=False`), while
  `op.add_column` emits none — so a revision that adds an enum column to one
  table and creates another table using the same enum will try to create the
  type twice and abort with `DuplicateObjectError`. Create the type explicitly
  up front with `sa.Enum(...).create(op.get_bind(), checkfirst=True)`, then give
  the columns a type that will not redeclare it:
  `postgresql.ENUM(..., create_type=False)` on PostgreSQL, plain `sa.Enum` on
  SQLite (which has no enum types — it renders `VARCHAR` plus a per-table CHECK
  constraint). `c0d1e2f3a4b5_add_role_and_groups.py` is the worked example.
- **Never hardcode an auto-generated constraint name.** PostgreSQL derives
  `<table>_<column>_key` for an unnamed `UniqueConstraint`; SQLite emits a bare
  `UNIQUE (col)` and reflects it with `name=None`, so batch mode cannot target
  it. Inspect the live schema
  (`sa.inspect(bind).get_unique_constraints(...)`), skip when the constraint is
  absent, and pass a `naming_convention` to `op.batch_alter_table` to name the
  unnamed reflected constraint.
  `c9d0e1f2a3b4_deployment_name_scoped_uniqueness.py` is the worked example.
- **Drop enum types explicitly in `downgrade`.** `op.create_table` emits
  `CREATE TYPE` for every PostgreSQL enum column, but `op.drop_table` builds a
  bare `Table` with no columns and therefore never emits the matching
  `DROP TYPE`. A downgrade that forgets this leaves the type behind and the next
  upgrade fails with `DuplicateObjectError: type "..." already exists`. Call
  `sa.Enum(..., name="...").drop(op.get_bind(), checkfirst=True)`, which is a
  no-op on SQLite.
- **Renaming a table does not rename its constraints.** `op.rename_table` emits
  `ALTER TABLE ... RENAME TO`, which leaves every constraint carrying the name
  PostgreSQL derived from the *old* table name — so the renamed table
  permanently disagrees with `create_all()`. Fix it in the same revision with
  `ALTER TABLE ... RENAME CONSTRAINT` (there is no `op.rename_constraint`; use
  `op.execute`). That statement also renames the index backing a PRIMARY KEY or
  UNIQUE constraint, so no separate index rename is needed. SQLite emits both
  anonymously and has nothing to rename.
  `b9c0d1e2f3a4_align_status_constraints_with_models.py` is the worked example.
- **Changing a foreign key's `ON DELETE` means dropping and recreating it**, on
  both backends — neither supports altering the referential action in place. On
  SQLite that is a `op.batch_alter_table` table rebuild, which brings two traps.
  First, batch mode **refuses to create an unnamed constraint** ("Constraint
  must have a name"), so the replacement must be named even where the original
  was anonymous — prefer the name PostgreSQL would generate
  (`<table>_<column>_fkey`) so one canonical name identifies the constraint on
  both backends. Second, that makes the constraint's name differ between a
  database built by the original `create_table` (anonymous) and one that has
  been through this revision's own `downgrade` (named), so a re-upgrade must
  **inspect the live schema** for the reflected name rather than assume either
  — `sa.inspect(bind).get_foreign_keys(table)`, falling back to the
  `naming_convention` name when reflection reports `name=None`.
- **Mirror every `server_default` in the model.** `compare_server_default` is
  on, so a default that exists only in a revision shows up as a permanent
  `modify_default` entry in every future autogenerate diff, and an INSERT that
  bypasses the ORM behaves differently on a migrated database than on a
  `create_all()` one. When a revision sets `server_default=...`, declare the
  same default on the SQLModel field (`sa_column_kwargs={"server_default": ...}`
  or `Column(..., server_default=...)`).
  `CURRENT_TIMESTAMP` versus `now()` is the one benign difference — identical on
  PostgreSQL, and Alembic's comparator already treats them as equal.
- **Give an enum column `nullable=False` explicitly.** A bare
  `Column(SQLModelEnum(X))` is nullable even when the Python annotation is
  non-optional (`phase: PodPhase`), because SQLModel cannot infer nullability
  through an explicit `sa_column`. The revision that created the table will have
  emitted `NOT NULL`, so the two build paths silently disagree.

## Transitioning an Existing Database

Servers of v0.2.6 and earlier built the schema with `create_all()` and recorded no revision. The server start, `styrmin db migrate` and `styrmin db init` handle such a database by themselves (see [How the server applies revisions](#how-the-server-applies-revisions)):

- **The index `ix_backup_instance_id` on `backup.instance_id` exists.** Revision `9548830f81cd` added it in v0.1.48, and `create_all()` builds it from `Backup.instance_id`. The database is taken as built by v0.1.48 to v0.2.6: the function records `859c9d31dc11`, the latest revision of v0.1.50 to v0.2.6, then applies the revisions after it, in the same transaction. It never records the head of its own code, which would mark later revisions as applied without running them.
- **The index is missing.** The database was created before v0.1.48. `create_all()` never adds a column or an index to an existing table, so such a database has the tables of later releases but not all their columns and indexes, and matches no revision. The function raises `DatabaseTooOldError` and changes nothing. Its message gives two ways forward, which [Upgrade Styrmin](../../docs/docs/installation/upgrade.md#database-created-before-v0148) describes: reinstall with an empty database, or bring the schema to `859c9d31dc11` by hand and run `styrmin db stamp 859c9d31dc11`.

`test_v0_2_6_baseline.py` checks that both revisions exist, that `9548830f81cd` is an ancestor of `859c9d31dc11`, and that the `Backup` model still declares the index.

A database created on v0.1.48 or v0.1.49 has the schema of `859c9d31dc11`, but three revisions of v0.1.50 that change data only never ran on it. Recording `859c9d31dc11` means they will not run later either. This is deduced from the revisions, not checked, and was already the case before the server applied revisions at start.

A local SQLite file of the docker compose stack follows the same rules. If the server refuses it as created before v0.1.48, delete it: remove the `styrmin_db` volume, for example with `docker compose down --volumes`, which also removes the volume of the Prefect database.

`styrmin db stamp REVISION` records a revision without running any migration. Use it only for a database whose schema you brought to `REVISION` by hand. It no longer defaults to the latest revision: run without a revision, Cyclopts prints a usage error and the command exits with code 1.

## Configuration

Migrations use the same database configuration as the application via `STYRMIN_DB_*` environment variables. There is no `alembic.ini`: `backend/styrmin_backend/cli/db.py` and `backend/styrmin_backend/db/migrate.py` construct the Alembic `Config` in code and set `script_location` to `MIGRATIONS_DIR`. `migrate_database()` builds its engine from `get_database_url()` and passes its connection to `migrations/env.py`; without a connection, `env.py` calls `get_database_url()` itself. Both read `config.SETTINGS` (loaded by `styrmin db <command> --config-file <path>`, or on first access). Do not add an `alembic.ini` — nothing reads one.

`STYRMIN_DB_MIGRATE_ON_START` turns the migration at server start off; see [How the server applies revisions](#how-the-server-applies-revisions).

## Architecture

- **env.py**: Runs the revisions on the connection passed in `config.attributes["connection"]`, inside the caller's transaction. Without one, it uses `asyncio.run()` and `connection.run_sync()` to bridge the async engine with Alembic's synchronous migration API. It passes `config.attributes["on_version_apply"]` to Alembic when the caller sets it.
- **render_as_batch=True**: Enabled unconditionally to support SQLite's limited `ALTER TABLE` capabilities. Harmless on PostgreSQL.
- **compare_type=True / compare_server_default=True**: Both enabled so autogenerate reports column type and `server_default` drift instead of silently ignoring it. Without them a changed column type or default never shows up in a diff.
- **SQLModel.metadata**: Used as `target_metadata` for autogeneration, ensuring migrations stay in sync with model definitions.

## Testing

Repository tests and other test fixtures still build their databases from the models, not through the migrations, for speed and isolation ([ADR-001](../adr/0001-alembic-database-migrations.md)). They call `create_schema()`, which runs the statements of `create_all()` (see [Prepared databases](../knowledge/backend/testing.md#prepared-databases)). A green test suite is therefore no evidence that a revision is unnecessary.

The tests of the migration at start build each database state from the real revisions, not from `create_all()`, so a state keeps its meaning when later revisions change the models (`backend/tests/integration/db/migration_states.py`). A test that needs a failing or a slow revision adds it to a copy of the script directory; it never adds a revision to the product.

| Test | What it checks |
|------|----------------|
| `backend/tests/integration/db/test_migrate_database.py` | Every database state, with the setting on and off; the rollback of a failed revision, with no database URL or password in the log; three processes that start together; the 10-second lock timeout |
| `backend/tests/integration/db/test_migrations_match_models.py` | The revisions build the schema that the models describe; the comparison reports a missing column and a missing foreign key |
| `backend/tests/unit/db/test_v0_2_6_baseline.py` | The two revisions and the index that the v0.2.6 baseline relies on |
| `backend/tests/integration/db/test_migration_states.py` | The builders of the database states |
| `test_db.py` and `test_server.py` in `backend/tests/unit/cli/` and `backend/tests/integration/cli/` | `styrmin db migrate`, `init` and `stamp`; `styrmin server start` migrates before uvicorn and exits with code 1 on a migration error. The integration files start the commands on a real database |
| `backend/tests/integration/test_helm_startup_migrations.py` | The chart's startup probe (at least 600 seconds), `startupProbe: null`, and `styrmin.database.migrateOnStart` in the ConfigMap |

Run them with:

```bash
uv run pytest backend/tests/unit/db backend/tests/unit/cli backend/tests/unit/server \
  backend/tests/unit/services/telemetry/test_server_startup.py \
  backend/tests/integration/db backend/tests/integration/cli \
  backend/tests/integration/test_helm_startup_migrations.py -v
```

The PostgreSQL variants start a `postgres:16-alpine` container with testcontainers, so Docker must run. The chart tests render the chart with `helm template` and skip when `helm` is not on `PATH`.

Two E2E tests are in `backend/tests/e2e/test_server_database_migrations.py`:

- `test_server_records_the_latest_revision` runs in CI (shard `shard_general`). It reads the stack of the session: `styrmin db status` in the server pod, the server log, and the startup probe of the server Deployment.
- `test_helm_upgrade_from_v0_2_6_applies_the_revisions` runs locally only; it has no `ci` marker. It installs chart and image v0.2.6 in a vCluster of its own, creates a cluster record, then runs `helm upgrade` to the chart and image of the working tree with a server start delayed by 180 seconds. Run it alone, in its own pytest session: it skips when the cluster already has a Styrmin release.

```bash
sleep infinity | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision" -v -s --pdb
sleep infinity | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions" -v -s --pdb
```

On macOS, `sleep infinity` exits at once; use `sleep 365d`.
