---

description: "Tasks for spec 034: the server applies pending database migrations when it starts"
---

# Tasks: The server applies pending database migrations when it starts

**Input**: Design documents from `specs/034-startup-migrations/`:

- [spec.md](spec.md)
- [plan.md](plan.md)
- [research.md](research.md)
- [data-model.md](data-model.md)
- [contracts/](contracts/)
- [quickstart.md](quickstart.md)
- [the critique](critiques/critique-20261216-153458.md)

**Tests**: Requested. Every functional requirement of the spec names the test that verifies it, and Constitution §V requires tests and an E2E test. Write each story's tests first and see them fail before the implementation.

**Organization**: One phase per user story, in the spec's priority order. Each task names its files. `[P]` marks a task that can run in parallel with the other `[P]` tasks of its phase (different files, no dependency on an unfinished task).

## Conventions for every task

- Python style: `dev/guidelines/backend/python.md`. Type hints everywhere; `uv run invoke format lint` passes after each task that changes Python.
- Database tests run on PostgreSQL (the `postgres_url` fixture of `backend/tests/conftest.py`, testcontainers `postgres:16-alpine`) and on SQLite (`sqlite+aiosqlite:///<tmp_path>/…`), parametrised as in `backend/tests/unit/db/test_backup_history_index_migration.py`, unless the task says otherwise.
- Never format or log the database URL. `STYRMIN_DB_URL` holds the password (`helm/styrmin/templates/_helpers.tpl` line 130).
- Words from `CONTEXT.md`: "server", "agent", "deployment", "instance". Do not call the person who upgrades Styrmin an "operator".
- Commits: show the message and the file list to the user and wait for approval before each commit (user's global rule); sign with `git commit -s`.

---

## Phase 1: Setup

**Purpose**: Know the state before any change.

- [X] T001 Record the baseline: run `uv run invoke format lint` and `uv run pytest backend/tests/unit/db backend/tests/unit/cli backend/tests/unit/services/telemetry/test_server_startup.py -q`, and save the summary lines in `specs/034-startup-migrations/local-validation.md` (new file, section "Baseline").
- [X] T002 Check the local tools that the tests need: `docker info`, `helm version`, `vcluster --version`, `kubectl version --client`, and `docker pull postgres:16-alpine`. Record the versions in `specs/034-startup-migrations/local-validation.md`.

---

## Phase 2: Foundational (blocking prerequisites)

**Purpose**: The pieces every story uses: the module's types, the Alembic environment that accepts a connection, the shared database wait, the setting, the logging set-up, and the test helpers that build each database state.

**⚠️ No user story work starts before this phase is complete.**

- [X] T003 Create `backend/styrmin_backend/db/migrate.py` with the types and constants of `data-model.md`, and no behaviour yet:
  - `class DatabaseState(StrEnum)` with `EMPTY`, `V0_2_6`, `BEFORE_V0_1_48`, `UP_TO_DATE`, `BEHIND`, `UNKNOWN_REVISION`;
  - a frozen dataclass `MigrationResult` with `state: DatabaseState`, `recorded_before: tuple[str, ...]`, `applied: tuple[str, ...]` ("the revisions applied, in order, not counting the stamp"), `stamped: str | None`, `recorded_after: tuple[str, ...]`;
  - `class DatabaseMigrationError(Exception)` and its subclasses:
    - `DatabaseTooOldError`;
    - `RevisionFailedError(revision: str)`, which keeps the cause as `__cause__`;
    - `DatabaseBehindError(recorded: str | None, head: str)`;
  - each error's message, as the table of `data-model.md` words it:
    - `DatabaseTooOldError`: the database was created before v0.1.48; nothing was changed; either reinstall with an empty database or bring the schema to `859c9d31dc11` by hand and run `styrmin db stamp 859c9d31dc11`; and `UPGRADE_DOCS_URL`;
    - `RevisionFailedError`: "Revision `<id>` failed: `<error type>: <error message>`; the database was left at `<recorded before>`";
    - `DatabaseBehindError`: the recorded revision (or "no recorded revision"), the head, that automatic migration is off (`STYRMIN_DB_MIGRATE_ON_START=false`), and "run `styrmin db migrate`";
  - the constants:
    - `V0_2_6_REVISION = "859c9d31dc11"`;
    - `V0_1_48_INDEX`: table `backup`, index `ix_backup_instance_id`, columns `["instance_id"]`;
    - `MIGRATION_LOCK_KEY`: a fixed 64-bit integer literal, with a comment that says it identifies Styrmin's migration lock;
    - `MIGRATION_LOCK_TIMEOUT = "10s"`;
    - `MIGRATIONS_DIR`: the package's `db/migrations` directory;
    - `UPGRADE_DOCS_URL = "https://docs.styrmin.app/docs/installation/upgrade#database-created-before-v0148"`.
- [X] T004 Make `_get_alembic_config()` in `backend/styrmin_backend/cli/db.py` take the script location from `MIGRATIONS_DIR` (T003) instead of computing it, so the CLI and `migrate_database()` use one constant.
- [X] T005 Change `backend/styrmin_backend/db/migrations/env.py` (research R2):
  - when `context.config.attributes.get("connection")` is set, configure the context on that connection and run the migrations there, passing `on_version_apply=context.config.attributes.get("on_version_apply")`;
  - otherwise keep today's `asyncio.run(run_async_migrations())` path and the offline path unchanged;
  - keep `render_as_batch=True`, `compare_type=True` and `compare_server_default=True` on both paths.
- [X] T006 [P] Extract the retry loop of `wait_for_database()` in `backend/styrmin_backend/db/utils.py` into a helper that takes an `AsyncEngine` and keeps the same retry policy (`max_retries`, `retry_interval`, the warning per attempt, `ConnectionError` at the end). `wait_for_database()` calls it with `get_async_engine()` (critique E1).
- [X] T007 [P] Add `db_migrate_on_start: bool = Field(default=True, alias="STYRMIN_DB_MIGRATE_ON_START")` to `DatabaseSettings` in `backend/styrmin_backend/config.py`. Add tests in `backend/tests/unit/cli/test_config.py`:
  - the default is `True`;
  - `STYRMIN_DB_MIGRATE_ON_START=false` gives `False`.
- [X] T008 [P] Add an idempotent `configure_logging(level: str) -> None` to `backend/styrmin_backend/server/logging.py`:
  - it removes loguru's default handler only if it is still there;
  - it installs the `redact` patcher;
  - it adds one stderr sink;
  - a second call changes nothing.
  Use it in `app_initialization()` in `backend/styrmin_backend/server/app.py` in place of `logger.remove(0)` / `logger.configure(...)` / `logger.add(...)`. Test the idempotence (two calls, one sink, no `ValueError`) in `backend/tests/unit/server/test_configure_logging.py`; create `backend/tests/unit/server/__init__.py` if the sibling test folders have one.
- [X] T009 Create the test helpers in `backend/tests/unit/db/migration_states.py`, with a fixture module `backend/tests/unit/db/conftest.py` that parametrises them on PostgreSQL and SQLite (research R11):
  - `empty(url)`;
  - `v0_2_6(url)`: apply the revisions up to `859c9d31dc11` with the real script directory, then drop `alembic_version`;
  - `before_v0_1_48(url)`: `v0_2_6` without `ix_backup_instance_id`;
  - `behind(url)`: the revisions up to the head's parent;
  - `unknown_revision(url)`: the head, then `UPDATE alembic_version SET version_num = 'ffffffffffff'`;
  - `script_copy(tmp_path, extra_revision_source)`: copy `MIGRATIONS_DIR` and add one revision after the head; used for a revision that fails, one that sleeps, and one that alters `backup`;
  - `schema_snapshot(url)`: tables, columns, indexes, unique constraints and the `alembic_version` rows, used to assert "nothing changed".
- [X] T010 [P] Create `backend/tests/unit/db/test_v0_2_6_baseline.py`:
  - `V0_2_6_REVISION` and `9548830f81cd` exist in the script directory;
  - `9548830f81cd` is an ancestor of `859c9d31dc11`;
  - the model `Backup` declares an index named `ix_backup_instance_id` on `["instance_id"]` (research R5).

**Checkpoint**: The types, the Alembic environment, the setting and the helpers are ready. `uv run invoke format lint` passes, and the existing tests still pass.

---

## Phase 3: User Story 1 - A new install records its revision, and later upgrades apply new revisions at start (Priority: P1) 🎯 MVP

**Goal**: The server and `styrmin db migrate` / `styrmin db init` bring an empty or behind database to the head, in one transaction, before the server serves requests. `create_all` is no longer used at start (FR-001, FR-002).

**Independent Test**: Start on an empty database and on a database one revision behind; both end at the head and the server answers `/health`.

### Tests for User Story 1

- [X] T011 [P] [US1] In `backend/tests/unit/db/test_migrate_database.py` (new), on PostgreSQL and SQLite, check `migrate_database(apply=True)` (contracts/server-start.md):
  - `EMPTY` → `recorded_after == heads` and `applied` lists every revision;
  - `BEHIND` → applies only the head and records it;
  - `UP_TO_DATE` → `applied == ()` and the schema snapshot is unchanged;
  - each result's `state` and `recorded_before`.
- [X] T012 [P] [US1] In `backend/tests/unit/services/telemetry/test_server_startup.py`, rename the step `init_db` to `migrate_database`, keep the order (telemetry line, `wait_for_database`, `migrate_database`, the rest), and assert that `migrate_database` receives `apply` from `config.SETTINGS.database.db_migrate_on_start`.
- [X] T013 [P] [US1] In `backend/tests/unit/cli/test_server.py`:
  - `styrmin server start` calls `migrate_database` before `uvicorn.run` (mocks);
  - add a subprocess test on PostgreSQL: on a database one revision behind, `styrmin server start --port <free port>` with one process migrates, then answers `/health` and a database-backed GraphQL query (for example the login mutation of the bootstrapped admin). This proves that no connection of the pre-start event loop reaches uvicorn (critique E1). Stop the process at the end.
- [X] T014 [P] [US1] In `backend/tests/unit/cli/test_db.py`, replace the tests that mock `alembic_command.upgrade` for `db init` and `db migrate`: both call `migrate_database(apply=True)` whatever `STYRMIN_DB_MIGRATE_ON_START` says, print the recorded revision on success, and exit 1 with the error message on a `DatabaseMigrationError`.

### Implementation for User Story 1

- [X] T015 [US1] Implement `migrate_database(*, apply: bool, script_location: Path | None = None) -> MigrationResult` in `backend/styrmin_backend/db/migrate.py` for the states `EMPTY`, `BEHIND` and `UP_TO_DATE` (plan, "Design"):
  - the default of `script_location` is read at call time (`script_location or MIGRATIONS_DIR`), so tests can patch the constant in a subprocess;
  - create the function's own `create_async_engine(get_database_url(), poolclass=NullPool)`; never call `get_async_engine()`;
  - on SQLite, register the two listeners of SQLAlchemy's aiosqlite transactional-DDL recipe on `engine.sync_engine`: set `dbapi_connection.isolation_level = None` on connect, and emit `BEGIN` on begin (research R3);
  - wait for the first connection with the helper of T006;
  - run everything inside `async with engine.connect() as conn: async with conn.begin():`, then `await conn.run_sync(...)`;
  - read the recorded heads with `MigrationContext.configure(sync_conn).get_current_heads()`, the script heads with `ScriptDirectory`, and the tables with `sqlalchemy.inspect(sync_conn)`;
  - apply with `alembic.command.upgrade(cfg, "heads")` on a `Config` whose `attributes["connection"]` is the sync connection and `attributes["on_version_apply"]` records `step.up_revision_id`;
  - log at INFO the recorded revision before, each applied revision and the revision after, never the URL;
  - dispose of the engine in a `finally`.
- [X] T016 [US1] In `backend/styrmin_backend/server/app.py`, replace `await init_db()` with `await migrate_database(apply=config.SETTINGS.database.db_migrate_on_start)` after `wait_for_database()`. On `DatabaseMigrationError`, log the message at ERROR and raise again, so that uvicorn exits with code 3. Remove `init_db()` from `backend/styrmin_backend/db/utils.py` and its import; `grep -rn "init_db" backend/` must find nothing else.
- [X] T017 [US1] In `backend/styrmin_backend/cli/server.py`, before `uvicorn.run(...)`:
  - call `configure_logging(config.SETTINGS.log_level)`;
  - then `asyncio.run(migrate_database(apply=config.SETTINGS.database.db_migrate_on_start))`;
  - on `DatabaseMigrationError`, print the message in red with the module's `console` and `raise SystemExit(1) from exc`.
  Do not call `wait_for_database()` or `get_async_engine()` here (contracts/cli.md).
- [X] T018 [US1] In `backend/styrmin_backend/cli/db.py`, make `init` and `migrate` call `asyncio.run(migrate_database(apply=True))`, print the revision recorded after, and print the error and exit 1 on `DatabaseMigrationError` (contracts/cli.md). Keep the "Initializing database…" and "Applying pending migrations…" wording.
- [X] T019 [US1] Create `backend/tests/e2e/test_server_database_migrations.py` with `test_server_records_the_latest_revision`:
  - markers: `@pytest.mark.ci`, `@pytest.mark.api_only(reason=...)` (it only reads cluster state and runs a command in the server pod), `pytestmark = [pytest.mark.shard_general]`;
  - it reuses the session stack and boots nothing;
  - it runs `styrmin db status` in the server pod with `kubectl exec` (pattern of `backend/tests/e2e/test_server_telemetry.py`) and asserts the script head;
  - it asserts that the server log has the line that records the head revision.
- [X] T020 [US1] Run `sleep infinity | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision" -v -s --pdb`. Record the five items of Constitution §V (node ID, command, ISO 8601 time, vCluster id and kubeconfig path, `PASSED` line) in `specs/034-startup-migrations/local-validation.md`.

**Checkpoint**: A fresh install builds its schema from the revisions; an upgrade with pending revisions applies them at start; `styrmin db migrate` and `styrmin db init` use the same function.

---

## Phase 4: User Story 2 - An install created before this release upgrades with `helm upgrade` alone (Priority: P1)

**Goal**: A database without a recorded revision is stamped at `859c9d31dc11` when the v0.1.48 index exists, then upgraded; otherwise it is refused and nothing changes (FR-003, SC-004, SC-005).

**Independent Test**: A v0.2.6 database reaches the head; the same database without `ix_backup_instance_id` is refused with an unchanged schema.

### Tests for User Story 2

- [X] T021 [P] [US2] In `backend/tests/unit/db/test_migrate_database.py`, on PostgreSQL and SQLite:
  - `V0_2_6` → `stamped == "859c9d31dc11"`, `applied` does not contain the stamp, `recorded_after == heads`;
  - `BEFORE_V0_1_48` → `DatabaseTooOldError`, schema snapshot unchanged, the message contains `UPGRADE_DOCS_URL` and `styrmin db stamp 859c9d31dc11`;
  - a database with only non-Styrmin tables is `EMPTY`;
  - an empty `alembic_version` table counts as no recorded revision;
  - a database without a `backup` table but with other Styrmin tables is `BEFORE_V0_1_48`.
- [X] T022 [P] [US2] In `backend/tests/unit/cli/test_db.py`, against a real SQLite file built with the helpers of T009:
  - `styrmin db migrate` on a v0.2.6 database exits 0 and `styrmin db status` shows the head;
  - on a database created before v0.1.48 it exits 1, prints the refusal message, and changes nothing.

### Implementation for User Story 2

- [X] T023 [US2] In `backend/styrmin_backend/db/migrate.py`, implement the "no recorded revision" branch (data-model.md, "Database state at start"):
  - no table of `SQLModel.metadata` → `EMPTY`;
  - some Styrmin tables, and `inspect(sync_conn).get_indexes("backup")` has `ix_backup_instance_id` on `["instance_id"]` → `V0_2_6`; with `apply=True`, call `alembic.command.stamp(cfg, V0_2_6_REVISION)` in the same transaction, log at INFO that no revision was recorded, that the v0.1.48 index was found and that the start records `859c9d31dc11` (v0.2.6), then upgrade;
  - otherwise → raise `DatabaseTooOldError` before any write.
- [X] T024 [US2] Add the local-only E2E `test_helm_upgrade_from_v0_2_6_applies_the_revisions` to `backend/tests/e2e/test_server_database_migrations.py` (research R12):
  - no `ci` marker; it depends on the `vcluster` fixture only, not on `styrmin_deployment`;
  - install chart and image 0.2.6 from `oci://registry.opsmill.io/opsmill/chart/styrmin`, as `docs/docs/installation/vcluster-local.md` does;
  - create one record through the API;
  - build the local image with `docker compose build` and make it available to the vCluster as the `styrmin_deployment` fixture does;
  - `helm upgrade` to `./helm/styrmin`;
  - assert that the server log shows the stamp of `859c9d31dc11`, that `styrmin db status` in the server pod shows the head, and that the record is still listed.
  If chart 0.2.6 needs prerequisites that `styrmin_deployment` installs (Garage, FluxCD), extract those steps from `backend/tests/e2e/conftest.py` into a helper used by both, without changing the fixture's behaviour.
- [X] T025 [US2] Run `sleep infinity | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions" -v -s --pdb` and record the five items of Constitution §V in `specs/034-startup-migrations/local-validation.md`.

**Checkpoint**: Existing installs created on v0.1.48 to v0.2.6 upgrade with `helm upgrade` alone; older ones are refused safely.

---

## Phase 5: User Story 3 - A failed database change leaves the previous version serving (Priority: P2)

**Goal**: A failing revision rolls everything back, names itself in the log, never logs the URL, and stops the start with a non-zero code (FR-004, SC-003).

**Independent Test**: With a revision that raises, the start exits non-zero, the database is unchanged and the log names the revision.

### Tests for User Story 3

- [X] T026 [P] [US3] In `backend/tests/unit/db/test_migrate_database.py`, with `script_copy` and a revision after the head that adds a column to `backup` and then raises, on PostgreSQL and SQLite:
  - `RevisionFailedError.revision` is that revision;
  - the message has the error type and text;
  - the schema snapshot is unchanged;
  - from a v0.2.6 database, no `alembic_version` table or row remains (the stamp is rolled back too, research R3);
  - the loguru output captured during the call contains neither the database URL nor the PostgreSQL password.
- [X] T027 [P] [US3] In `backend/tests/unit/cli/test_server.py`, write a wrapper script in `tmp_path` that patches `styrmin_backend.db.migrate.MIGRATIONS_DIR` to a `script_copy` with a failing revision, then:
  - runs `uvicorn.run(app)` with one process → exit code 3;
  - runs `styrmin server start --workers 2` → exit code 1 within 60 seconds, so the start does not loop.
  SQLite file database.

### Implementation for User Story 3

- [X] T028 [US3] In `backend/styrmin_backend/db/migrate.py`, wrap the upgrade:
  - compute the upgrade path before applying;
  - on an exception, the failed revision is the first revision of the path that `on_version_apply` did not report;
  - roll back (leave the `conn.begin()` block with the exception);
  - raise `RevisionFailedError(revision)` from the original exception, with the message of `data-model.md`;
  - never call `create_all`.
  Check by reading the code that no log call formats the engine, the URL or the settings object.

**Checkpoint**: A failed upgrade leaves the install as it was.

---

## Phase 6: User Story 4 - Server processes that start together apply each revision once (Priority: P2)

**Goal**: On PostgreSQL, a transaction-level advisory lock serialises the starts; a waiting process logs that it waits; a revision does not wait more than 10 seconds for a table lock (FR-005, critique E3 and E6).

**Independent Test**: Three processes started at once on a database one revision behind: one applies the revision, at least one logs the wait, all three succeed.

### Tests for User Story 4

- [X] T029 [P] [US4] In `backend/tests/unit/db/test_migrate_database.py`, PostgreSQL only: start three subprocesses at once. Each runs a script that patches `MIGRATIONS_DIR` to a `script_copy` whose last revision sleeps 2 seconds and calls `migrate_database(apply=True)`, on a database one revision behind. Assert that:
  - exactly one result has a non-empty `applied`;
  - at least one log contains "another server process is applying database revisions";
  - all three exit 0.
- [X] T030 [P] [US4] In the same file, PostgreSQL only: another connection opens a transaction and selects from `backup` (it keeps its lock). Call `migrate_database(apply=True)` with a `script_copy` whose revision alters `backup`. Assert that:
  - it raises `RevisionFailedError` within 30 seconds;
  - the cause is a lock timeout;
  - the schema snapshot is unchanged.
  Commit the other transaction, call again, and assert that the revision applies.

### Implementation for User Story 4

- [X] T031 [US4] In `backend/styrmin_backend/db/migrate.py`, on PostgreSQL only, as the first statements of the transaction (research R4):
  - `SELECT pg_try_advisory_xact_lock(:key)`;
  - when it returns false, log at INFO "another server process is applying database revisions; waiting", then `SELECT pg_advisory_xact_lock(:key)`;
  - then `SET LOCAL lock_timeout = '10s'` (`MIGRATION_LOCK_TIMEOUT`).
  The state is read only after these statements.

**Checkpoint**: Multi-replica and `--workers N` starts are safe on PostgreSQL.

---

## Phase 7: User Story 5 - A long database change finishes without Kubernetes restarting the pod (Priority: P2)

**Goal**: The chart gives the server start 600 seconds through a startup probe (FR-006).

**Independent Test**: The rendered chart has the probe with a budget of at least 600 seconds; a start delayed by 3 minutes during the upgrade E2E is not restarted.

### Tests for User Story 5

- [X] T032 [P] [US5] Create `backend/tests/unit/test_helm_startup_migrations.py`, which renders `helm/styrmin` with `helm template` as `backend/tests/unit/test_helm_telemetry_values.py` does. It asserts that:
  - the `styrmin-server` container has `startupProbe` with `httpGet` `/health` on port `http`, and `periodSeconds × failureThreshold` (plus `initialDelaySeconds` if set) ≥ 600;
  - `livenessProbe` and `readinessProbe` are unchanged;
  - custom `startupProbe` values are rendered as given;
  - `--set startupProbe=null` renders no startup probe;
  - the chart has no `resources.limits` (rule of AGENTS.md).

### Implementation for User Story 5

- [X] T033 [US5] In `helm/styrmin/values.yaml`, add the `startupProbe` block of `contracts/configuration.md`, next to `livenessProbe` and `readinessProbe`, with its comment:
  - `httpGet` `/health` on port `http`;
  - `periodSeconds: 10`, `timeoutSeconds: 5`, `failureThreshold: 60`.
  In `helm/styrmin/templates/styrmin-server/deployment.yaml`, render it with `{{- with .Values.startupProbe }}` next to the two other probes.
- [X] T034 [US5] In `backend/tests/e2e/test_server_database_migrations.py`:
  - extend `test_server_records_the_latest_revision` to read the server Deployment and assert the startup probe and its budget of at least 600 seconds;
  - extend `test_helm_upgrade_from_v0_2_6_applies_the_revisions` to set the chart's `command` value to `["sh", "-c", "sleep 180 && exec styrmin server start"]` on the upgrade, and assert that the server pod becomes Ready with `restartCount` 0 (critique E7).
- [X] T035 [US5] Run both E2E tests again with `--pdb` as in T020 and T025, and update their evidence in `specs/034-startup-migrations/local-validation.md`.

**Checkpoint**: A slow start is not killed; the chart guards the budget in CI.

---

## Phase 8: User Story 6 - The person who applies migrations separately turns the automatic migration off (Priority: P2)

**Goal**: With `STYRMIN_DB_MIGRATE_ON_START=false`, the server writes nothing and starts only on an up-to-date database or an unknown revision (FR-011).

**Independent Test**: Setting off and a database one revision behind: the start exits non-zero, the message names `styrmin db migrate`, the schema is unchanged.

### Tests for User Story 6

- [X] T036 [P] [US6] In `backend/tests/unit/db/test_migrate_database.py`, with `apply=False`, on PostgreSQL and SQLite, the transitions of `data-model.md`:
  - `UP_TO_DATE` → result, nothing written;
  - `EMPTY`, `V0_2_6` and `BEHIND` → `DatabaseBehindError` whose message names `styrmin db migrate` and `STYRMIN_DB_MIGRATE_ON_START=false`, with `recorded` (`None` for `EMPTY` and `V0_2_6`) and `head`;
  - `BEFORE_V0_1_48` → `DatabaseTooOldError`;
  - the schema snapshot is unchanged in every case.
- [X] T037 [P] [US6] In `backend/tests/unit/test_helm_startup_migrations.py`, assert that the Styrmin ConfigMap has `STYRMIN_DB_MIGRATE_ON_START: "true"` by default and `"false"` with `--set styrmin.database.migrateOnStart=false`.

### Implementation for User Story 6

- [X] T038 [US6] In `backend/styrmin_backend/db/migrate.py`, implement `apply=False`: take the same lock, read the same state, never call `stamp` or `upgrade`, and raise as the transitions table of `data-model.md` says.
- [X] T039 [US6] In `helm/styrmin/values.yaml`, add `styrmin.database.migrateOnStart: true` with a `# --` comment like its neighbours. In `helm/styrmin/templates/configmap.yaml`, add `STYRMIN_DB_MIGRATE_ON_START: {{ .Values.styrmin.database.migrateOnStart | quote }}` next to `STYRMIN_DB_TYPE`. Implemented with a `styrmin.database.migrateOnStart` helper in `templates/_helpers.tpl` that reads the value with `dig` and a default of `true` (rule of `dev/guidelines/helm.md`): the literal line renders an empty value after `helm upgrade --reuse-values` from an older chart, which the server's settings reject.

**Checkpoint**: Teams that migrate separately get a check, not a write.

---

## Phase 9: User Story 7 - `helm rollback` to the previous release works without a database step (Priority: P3)

**Goal**: A recorded revision unknown to the code starts the server with a warning and changes nothing (FR-008).

**Independent Test**: A database at `ffffffffffff`: the server starts, the warning is logged, the recorded revision is unchanged.

### Tests for User Story 7

- [X] T040 [P] [US7] In `backend/tests/unit/db/test_migrate_database.py`, on PostgreSQL and SQLite, with `apply=True` and with `apply=False`, `unknown_revision`:
  - the result state is `UNKNOWN_REVISION` and `applied == ()`;
  - the captured log has one WARNING that names `ffffffffffff` and says that a rollback of one release is supported;
  - the schema snapshot is unchanged.
  In `backend/tests/unit/cli/test_db.py`: `styrmin db migrate` on that database exits 0 and prints the warning.

### Implementation for User Story 7

- [X] T041 [US7] In `backend/styrmin_backend/db/migrate.py`, detect a recorded revision that `ScriptDirectory.get_revision()` cannot resolve. Log the warning of `contracts/server-start.md` and return before any stamp or upgrade, whatever `apply` says.

**Checkpoint**: A rollback of one release between two releases with this change needs no database step.

---

## Phase 10: User Story 8 - Revision authors get a schema check and a written rule (Priority: P3)

**Goal**: A test fails when the revisions and the models build different schemas (FR-009); the migrations guide states the rule of FR-007.

**Independent Test**: The comparison reports no difference today; a column added to a copy of the metadata is reported.

### Tests for User Story 8

- [X] T042 [P] [US8] Create `backend/tests/unit/db/test_migrations_match_models.py`, on PostgreSQL and SQLite:
  - apply every revision to an empty database with Alembic's command API, run `alembic.autogenerate.compare_metadata()` with `compare_type=True` and `compare_server_default=True` against `SQLModel.metadata`, and assert an empty list;
  - a second test copies the metadata (`MetaData.to_metadata` or `Table.to_metadata` per table), adds a nullable column to `backup` in the copy, and asserts that the comparison reports it;
  - a comment records that SQLAlchemy cannot sort `applicationinstance` and `deployment`, which reference each other, so the comparison skips the foreign keys between them (research R10). Corrected during the implementation: the comparison does not skip them; a third test proves that a missing foreign key between the two tables is reported.
  Research R10 found 0 differences on both databases on 2026-12-16; if the test finds one, fix the model or report it before going on (spec FR-009).

### Implementation for User Story 8

- [X] T043 [US8] In `dev/guides/database-migrations.md`, add a section "Rules for revisions" with three rules:
  - a revision only adds objects; a drop or rename comes one release after the code stopped using the object (FR-007);
  - a revision must run inside a transaction: no `autocommit_block()` and no `CREATE INDEX CONCURRENTLY`, because the server applies every pending revision in one transaction (research R3);
  - on PostgreSQL a revision waits at most 10 seconds for a table lock, then the start fails and retries (research R4).
  Name `backend/tests/unit/db/test_migrations_match_models.py` as the check that the revisions match the models.

**Checkpoint**: Fresh installs cannot drift from the models without a red test.

---

## Phase 11: User Story 9 - The person who repairs a database by hand records an explicit revision (Priority: P3)

**Goal**: `styrmin db stamp REVISION` with a required revision (FR-010, research R8).

**Independent Test**: `styrmin db stamp 859c9d31dc11` on a v0.2.6 database records it; `styrmin db stamp` alone fails and writes nothing.

### Tests for User Story 9

- [X] T044 [P] [US9] In `backend/tests/unit/cli/test_db.py`, replace `test_db_stamp_calls_alembic_stamp`. Against a real SQLite v0.2.6 database (T009):
  - `db_app(["stamp", "859c9d31dc11"])` records `859c9d31dc11`;
  - `db_app(["stamp"])` exits non-zero with a usage error and leaves no `alembic_version` row;
  - the help text says the command records the given revision without running migrations, and that the server does it by itself for a database built before this release.

### Implementation for User Story 9

- [X] T045 [US9] In `backend/styrmin_backend/cli/db.py`, change `stamp(config_file)` to `stamp(revision: str, config_file: Path | None = None)` with `revision` positional and required. Call `alembic_command.stamp(alembic_cfg, revision)`, print "Database stamped at `<revision>`.", and update the docstring (contracts/cli.md).

**Checkpoint**: The documented repair path can no longer record a revision that was not applied.

---

## Phase 12: Polish, documentation, and the quality gates before any pull request

**Purpose**: Documentation in the same change (Constitution §VII, FR-012), then the quality gates that the user asked for on 2026-12-16, then the reviews of the user's global rules. Nothing is pushed and no pull request is opened without the user's explicit request.

### Documentation (FR-012, research R13)

- [X] T046 [P] Create `docs/docs/installation/upgrade.md` ("Upgrade Styrmin", `sidebar_position` after the install pages). It says:
  - `helm upgrade` alone applies the database changes;
  - what the server does with each database state, in plain terms;
  - the setting `STYRMIN_DB_MIGRATE_ON_START` / `styrmin.database.migrateOnStart`, and `styrmin db migrate` when it is off;
  - the startup probe and its 600-second budget, and the `--timeout` above 600 seconds to give `helm upgrade --wait` or `--atomic`;
  - that on PostgreSQL a revision waits at most 10 seconds for a table lock, then the pod retries;
  - that SQLite supports one server process;
  - that `helm rollback` from the first release with this change to v0.2.6 works without a database step;
  - a section headed "Database created before v0.1.48" (its anchor must be `database-created-before-v0148`, checked in T055), with the two ways forward: reinstall with an empty database, or bring the schema to `859c9d31dc11` by hand and run `styrmin db stamp 859c9d31dc11`.
- [X] T047 [P] Update the user documentation that installs or configures the database:
  - `docs/docs/installation/quickstart.md`, `docs/docs/installation/vcluster-local.md`, `docs/docs/installation/digitalocean.md` and `docs/docs/installation/gke.md`: link to the upgrade page where they upgrade;
  - `docs/docs/reference/configuration.md`: add `STYRMIN_DB_MIGRATE_ON_START` (type, default, effect);
  - `docs/docs/beta-status.md`: replace the hidden TODO of lines 131-136 with the fact that the server applies the migrations at start.
- [X] T048 [P] Update `helm/styrmin/README.md`:
  - add `styrmin.database.migrateOnStart` and `startupProbe` to the values table (near lines 224-229);
  - in the upgrade section (near line 312), say that the server applies the database changes and link to the upgrade page.
- [X] T049 [P] Rewrite the parts of `dev/guides/database-migrations.md` that T043 does not cover:
  - the server applies the pending revisions at start;
  - "Transitioning an Existing Database" now describes the automatic stamp of `859c9d31dc11` and the v0.1.48 refusal;
  - `styrmin db stamp REVISION` is for a database repaired by hand only;
  - how to run the new tests.
- [X] T050 [P] Create `dev/adr/0091-server-applies-migrations-at-start.md`, with the decisions of research R1 to R9: where the migration runs, one transaction, the advisory lock and the lock timeout, the v0.2.6 baseline and the index check, the setting, the startup probe, and `stamp` with a required revision. Add a note to `dev/adr/0001-alembic-database-migrations.md` that points to ADR-0091 for how the server applies revisions.
- [X] T051 [P] Update the statements about `create_all` at start:
  - `dev/knowledge/backend/overview.md` line 240;
  - `dev/guides/driver-iteration.md` lines 200 and 236;
  - `AGENTS.md` ("Ship an Alembic revision…" paragraph);
  - `CLAUDE.md` (the "Active Technologies" lines that say `create_all` builds fresh databases at start).
  Test fixtures still use `create_all` (ADR-001); say so where the text mentions tests.
- [X] T052 [P] Create the towncrier fragments:
  - `uv run towncrier create -c "…" 641.added.md`: the server applies pending database migrations at start, with `STYRMIN_DB_MIGRATE_ON_START` and the startup probe;
  - `uv run towncrier create -c "…" 641.changed.md`: `styrmin db stamp` now requires a revision.
  Follow `dev/guidelines/changelog.md`.

### Checks

- [X] T053 Check that no dependency was added: `git diff develop -- pyproject.toml uv.lock '*/pyproject.toml'` is empty. If it is not, run the Trivy dependency scan of the user's global rules before the reviews.
- [X] T054 Run `uv run invoke format lint`, `uv run invoke validate-graphql`, `uv run invoke test` and `cd frontend && pnpm test`; all pass. Record the summary lines in `specs/034-startup-migrations/local-validation.md`.
- [X] T055 Build the documentation (`cd docs && pnpm install && pnpm build`). Check that it builds without broken links and that the built upgrade page has the anchor `database-created-before-v0148`. Record the result.

### Quality gates requested by the user (2026-12-16), before any draft pull request

- [X] T056 Run the `deslop` skill on the whole change (`git diff develop...HEAD` plus uncommitted changes), apply its fixes, then run T054 again.
- [X] T057 Read `~/.claude/skills/thermo-nuclear-code-quality-review/SKILL.md` and apply its maintainability review to the whole change. Fix its findings, record those kept with a reason in `specs/034-startup-migrations/local-validation.md`, then run T054 again.
- [X] T058 Run every scenario of `specs/034-startup-migrations/quickstart.md` locally, in depth, steps 1 to 12. That includes:
  - the local proof with PR #631's revision added locally only (step 3);
  - the lock timeout (step 6);
  - `helm upgrade` from v0.2.6 with a client that calls the API every second (step 11);
  - `helm rollback` to v0.2.6 and the pod stopped during a migration (step 11).
  For each step, record in `specs/034-startup-migrations/local-validation.md` the command, the output that proves the result, and the ISO 8601 time. Any unexpected result is a defect: fix it, then run the affected steps and T054 again. Done on 2026-12-16/17 (local-validation.md, "Quickstart (T058)"). Step 11.4: one refused connection per rollout on the in-cluster client; it also happens on v0.2.6 alone, so the user decided on 2026-12-17 to handle it in a separate issue.
- [X] T059 Check `specs/034-startup-migrations/local-validation.md`:
  - it holds the Constitution §V evidence for both E2E tests, as they stand after T056 to T058; run them again if the code changed after their last run;
  - it holds a result for every quickstart step. Done: both E2E tests re-run after the last code change (local-validation.md, "Code review fixes").

### Reviews and pull request preparation (user's global rules)

- [X] T060 Start a subagent that did not write the change. It runs the `code-review` skill on the whole change at level `high`, and checks that it reviewed this checkout. Fix CRITICAL findings, fix or justify IMPORTANT ones, list MINOR ones, and record each in `specs/034-startup-migrations/local-validation.md` (section "Code review"). Then run T054 again. Done on 2026-12-17: 0 CRITICAL, 12 IMPORTANT, 16 MINOR; 11 IMPORTANT fixed, 1 kept (Fatih Acar's review, in the PR description); local-validation.md, "Code review fixes".
- [X] T061 Start another subagent that did not write the change. It runs the `security-review` skill on the branch's commits, after checking that `origin/HEAD` points at `develop`. Fix High, fix or justify Medium, list Low, and record each in `specs/034-startup-migrations/local-validation.md` (section "Security review"). Then run T054 again. Done on 2026-12-17 on `653c41fe...bc2645d5`: 0 High, 0 Medium, 0 Low.
- [X] T062 Draft the commit message(s) and the pull request description with the `writing-pr-desc` skill, in the /no-fluff style:
  - a summary of at most 3 lines;
  - how it was tested, from `local-validation.md`;
  - what is not done: the upgrade E2E runs locally only, and the questions for Fatih Acar from `spec.md`;
  - the "Code review" and "Security review" sections.
  Check the description with `~/.agents/skills/no-fluff/scripts/check.sh`. Show the user the messages, the file list and the sections, and wait for the explicit approval before any commit, push or pull request. Done on 2026-12-17: the PR description was drafted, checked with check.sh and shown to the user; nothing is pushed.

---

## Dependencies & Execution Order

### Phase dependencies

- **Phase 1 (Setup)**: none.
- **Phase 2 (Foundational)**: after Phase 1. Blocks every story.
  - T003 comes before T004 and T009.
  - T005 comes before every test that applies revisions through a passed connection.
  - T006, T007, T008 and T010 are independent of each other.
- **Phase 3 (US1)**: after Phase 2. It creates `migrate_database()`, which every later story extends, so it comes first.
- **Phase 4 (US2)**: after US1 (same function, new branch).
  - The E2E of T024 needs US1's start path.
  - Its slow start comes in US5 (T034), because a delayed start needs the startup probe.
- **Phases 5 to 8 (US3, US4, US5, US6)**: after US1. Each is independent of the others, except:
  - US4's lock-timeout test (T030) uses US3's error wrapping (T028);
  - US5's E2E extension (T034) needs US2's E2E (T024).
- **Phases 9 to 11 (US7, US8, US9)**: after US1.
  - US8's test (T042) needs only Phase 2.
  - US9 needs only T004 and T009.
- **Phase 12**: after every story.
  - Documentation tasks T046 to T052 can start as soon as the behaviour they describe is implemented.
  - T053 to T062 run in order, at the end.

### Inside each story

Tests first, seen failing; then the implementation; then the E2E run and its evidence where the story has one.

## Parallel Opportunities

- Phase 2: T006, T007, T008 and T010 in parallel, after T003.
- US1: T011, T012, T013 and T014 in parallel (four test files). Then T015 before T016, T017 and T018, which can run in parallel (three files).
- After US1, these can be worked on side by side, because their implementation steps touch different parts of `migrate.py` or other files:
  - US3 (T026 to T028);
  - US6's chart part (T037, T039);
  - US5's chart part (T032, T033);
  - US8 (T042, T043);
  - US9 (T044, T045).
- Phase 12: T046 to T052 in parallel (separate files).

Example for US1:

```text
T011 test_migrate_database.py   ┐
T012 test_server_startup.py     ├─ in parallel, all failing first
T013 test_server.py             │
T014 test_db.py                 ┘
T015 migrate.py  →  T016 app.py | T017 cli/server.py | T018 cli/db.py  →  T019, T020 E2E
```

## Implementation Strategy

### First increment (MVP): User Stories 1 and 2

Both are P1, and the merge order needs both before PR #631: new installs record their revision (US1) and existing installs upgrade alone (US2). Stop after Phase 4. Check them with the unit tests, the CI E2E test and the local upgrade E2E.

### Then

1. US3 and US4: a safe failure and a safe start of several processes. Without them the first increment is not safe for multi-replica installs.
2. US5 and US6: the chart's startup probe and the setting.
3. US7, US8 and US9: rollback, the schema check, and `stamp`.
4. Phase 12: documentation, then the quality gates and the reviews, in order.

Everything ships in one pull request (the PRD's "one change merged before PR #631"); the increments above are the order of work, not separate pull requests.

## Notes

- 62 tasks. Story labels are only on story phases.
- Each requirement has a test:
  - FR-001 and FR-002: T011;
  - FR-003: T021, T022, T024;
  - FR-004: T026, T027;
  - FR-005: T029, plus the lock timeout in T030;
  - FR-006: T032, T034;
  - FR-007: T043 and code review;
  - FR-008: T040;
  - FR-009: T042;
  - FR-010: T044;
  - FR-011: T036, T037;
  - FR-012: T046 to T052 and T055.
- The questions for Fatih Acar (spec, "Review Status and Open Decisions") do not block the tasks; they go in the pull request description (T062).
