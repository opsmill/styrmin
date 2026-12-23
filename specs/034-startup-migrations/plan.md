# Implementation Plan: The server applies pending database migrations when it starts

**Branch**: `feat/641-migrate-at-startup` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/034-startup-migrations/spec.md`

## Summary

The server brings the database to the latest Alembic revision before it serves requests, in place of `SQLModel.metadata.create_all`. One function in the database layer, `migrate_database()`, does it in one transaction. The function uses its own database engine. On PostgreSQL its transaction starts with an advisory lock, so one process applies the revisions and the others wait. The function reads the database state and acts on it:

| Database state | What the function does |
| --- | --- |
| Empty | Applies every revision |
| Behind the latest revision | Applies the pending revisions |
| No recorded revision, v0.1.48 index present | Records `859c9d31dc11` (v0.2.6), then applies the pending revisions |
| No recorded revision, v0.1.48 index missing | Refuses |
| Revision unknown to the code | Warns and applies nothing |
| A revision fails | Rolls back everything |

The function runs at four call sites:

- the application start;
- `styrmin server start`, before uvicorn creates its processes;
- `styrmin db migrate`;
- `styrmin db init`.

A setting, `STYRMIN_DB_MIGRATE_ON_START` (on by default, chart value `styrmin.database.migrateOnStart`), turns the writes off at start and keeps the check. The chart gets a startup probe with a 600-second budget. `styrmin db stamp` takes a required revision. A new test compares the schema the revisions build with the models.

Two E2E tests:

- a read-only CI test on the shard's fresh install;
- a local-only test that installs v0.2.6 and runs `helm upgrade` to the new chart with a start delayed by 3 minutes.

A new user documentation page, `docs/docs/installation/upgrade.md`, is the target of the refusal message. Research: [research.md](research.md); critique: [critiques/critique-20261216-153458.md](critiques/critique-20261216-153458.md).

## Technical Context

**Language/Version**: Python 3.14+ (backend, CLI); Helm chart templates (Go templates).

**Primary Dependencies**: Alembic 1.18.4, SQLAlchemy 2.0.48 (async, asyncpg, aiosqlite), SQLModel 0.0.38, uvicorn 0.42.0, Cyclopts (CLI), loguru, Pydantic-settings. No new dependency.

**Storage**: PostgreSQL (chart default) and SQLite (development, docker compose). No schema change and no new revision.

**Testing**: pytest. Unit and integration tests on PostgreSQL 16 (testcontainers, the existing `postgres_url` fixture) and SQLite. Chart rendering tests with `helm template` (existing pattern of `backend/tests/unit/test_helm_*.py`). E2E in the session vCluster.

**Target Platform**: Linux containers on Kubernetes (Helm chart); docker compose for development.

**Project Type**: Web service with a CLI and a Helm chart.

**Performance Goals**: Not a throughput feature. A start with nothing to apply adds one lock, one revision read and at most one index read; it must not delay the start by more than a second on a reachable database. This is deduced, not measured; the quickstart measures it.

**Constraints**:

- A start that migrates for up to 10 minutes must not be restarted by Kubernetes (FR-006).
- A failure leaves the database as it was (FR-004).
- The log never contains the database URL or password.
- `styrmin db downgrade` and `styrmin db status` keep working as today.

**Scale/Scope**:

- Up to 10 server pods (chart autoscaling maximum), each with one or more uvicorn processes, on one PostgreSQL database.
- 35 revision files today.
- About 10 files of product code and chart, 6 test files, 13 documentation files.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Status | How the plan meets it |
| --- | --- | --- |
| I. Declarative state reconciliation | Pass | Not touched. The start is idempotent: a second start on a migrated database applies nothing. |
| II. Driver-based deployment | Pass | Not touched. No change to drivers or the driver model (user preference: no driver architecture change). |
| III. Layered architecture | Pass | `migrate_database()` lives in the database layer (`db/`). The server start and the CLI call it; no service or repository change. |
| IV. Type safety and typed errors | Pass | Typed errors `DatabaseTooOldError`, `RevisionFailedError`, `DatabaseBehindError` under `DatabaseMigrationError`. A typed result for the success path. Type hints everywhere, checked by `ty`. |
| V. Test-first development | Pass | Unit and integration tests for every database state on PostgreSQL and SQLite, the lock, a failure, an unknown revision, the setting off. Chart rendering tests. One new read-only E2E node on the existing `shard_general` stack (CI). One local-only E2E of the user-visible flow: install v0.2.6, `helm upgrade` to the new chart with a slow start (User Stories 2 and 5). Local PASS evidence is recorded for both. Whether the upgrade E2E also runs in CI is open for the reviewer; it needs its own shard. |
| V. GraphQL propagation tests | Not applicable | No GraphQL change. |
| VI. Format and lint before commit | Pass | `uv run invoke format lint` before each commit. |
| VII. Documentation accuracy | Pass | FR-012 lists every page to change (research R13), in the same change, plus an ADR. |
| Governance gate: database schema or migration changes | Crossed, discussed | How revisions are applied changes; no new revision. Discussed and agreed with Fatih Acar (PRD). |
| Governance gate: new dependencies | Not crossed | Alembic is already a dependency. |
| Governance gate: CI/CD workflow changes | Not crossed | The new tests run in the existing jobs and shard. |
| Never: resource limits in the charts | Pass | The chart change adds a probe only. |

No violation to justify. Re-checked after Phase 1 below.

## Project Structure

### Documentation (this feature)

```text
specs/034-startup-migrations/
├── spec.md
├── plan.md              # This file
├── research.md          # Phase 0
├── data-model.md        # Phase 1: database states, results and errors
├── quickstart.md        # Phase 1: local validation, including the helm upgrade from v0.2.6
├── contracts/
│   ├── server-start.md  # What the start does, logs and exits with, per state
│   ├── cli.md           # styrmin db migrate / init / stamp / status, styrmin server start
│   └── configuration.md # STYRMIN_DB_MIGRATE_ON_START, chart values, startup probe
├── checklists/
│   └── requirements.md
└── tasks.md             # Phase 2 (/speckit-tasks)
```

### Source Code (repository root)

```text
backend/styrmin_backend/
├── db/
│   ├── migrate.py               # NEW: migrate_database(), database states, typed errors and result
│   ├── migrations/env.py        # CHANGE: use a connection passed in config.attributes, else asyncio.run as today
│   └── utils.py                 # CHANGE: remove init_db() (no caller left)
├── server/
│   ├── app.py                   # CHANGE: call migrate_database() in place of init_db(); logging set-up through server/logging.py
│   └── logging.py               # CHANGE: one idempotent configure_logging() used by the app start and the CLI
├── cli/
│   ├── db.py                    # CHANGE: migrate and init call migrate_database(); stamp takes a required revision
│   └── server.py                # CHANGE: start calls migrate_database() before uvicorn.run()
└── config.py                    # CHANGE: DatabaseSettings.db_migrate_on_start (STYRMIN_DB_MIGRATE_ON_START)

helm/styrmin/
├── values.yaml                  # CHANGE: startupProbe; styrmin.database.migrateOnStart
├── templates/configmap.yaml     # CHANGE: STYRMIN_DB_MIGRATE_ON_START
├── templates/styrmin-server/deployment.yaml  # CHANGE: render startupProbe
└── README.md                    # CHANGE: values table and upgrade section

backend/tests/
├── unit/db/test_migrate_database.py          # NEW: every state, PostgreSQL and SQLite; lock; failure; unknown; setting off; log secrecy
├── unit/db/test_migrations_match_models.py   # NEW: FR-009
├── unit/db/test_v0_2_6_baseline.py           # NEW: the two pinned revisions exist and are ordered
├── unit/cli/test_db.py                        # CHANGE: stamp with a revision; migrate/init call migrate_database()
├── unit/cli/test_server.py                    # CHANGE: start migrates before uvicorn and exits 1 on a typed error;
│                                              #   subprocess test: one process on PostgreSQL serves after the pre-start migration
├── unit/services/telemetry/test_server_startup.py  # CHANGE: init_db step renamed
├── unit/test_helm_startup_migrations.py       # NEW: startup probe budget, migrateOnStart value in the ConfigMap
└── e2e/test_server_database_migrations.py     # NEW: read-only CI check on the shard's stack;
                                               #   local-only upgrade from v0.2.6 with a slow start (own vCluster)

docs/docs/installation/upgrade.md             # NEW: upgrade page, target of the refusal message
docs/docs/…, dev/…, AGENTS.md, CLAUDE.md, changelog/641.added.md, changelog/641.changed.md  # FR-012, research R13
dev/adr/0091-server-applies-migrations-at-start.md  # NEW ADR
```

**Structure Decision**: The existing backend layout. The new code is one module in `backend/styrmin_backend/db/`, next to the Alembic environment it drives. The CLI and the server start call it. No new package and no change outside the server, the CLI, the chart, the tests and the documentation.

## Design

### `migrate_database()`

Signature: `async def migrate_database(*, apply: bool, script_location: Path = MIGRATIONS_DIR) -> MigrationResult`.

- It reads the database URL from `config.SETTINGS` through `get_database_url()`, as `env.py` does today.
- `apply=False` is the setting turned off.
- `script_location` defaults to the package's `db/migrations`. The CLI's `_get_alembic_config()` uses the same constant. Tests point it at a copy with an extra revision (research R11).

Steps, all on one connection and in one transaction (research R2, R3, R4):

1. Create the function's own async engine with `NullPool`. It never uses the cached engine of `get_async_engine()`, so it is safe to call from `asyncio.run()` before uvicorn starts its own event loop (critique E1). On SQLite, register SQLAlchemy's transactional-DDL listeners (research R3).
2. Open the first connection with the retry policy of `wait_for_database()`. Both functions share one helper that takes an engine.
3. Begin a transaction. On PostgreSQL:
   - call `pg_try_advisory_xact_lock(MIGRATION_LOCK_KEY)`;
   - when it returns false, log at INFO that another server process is applying database revisions and that this one waits, then call `pg_advisory_xact_lock(MIGRATION_LOCK_KEY)`;
   - once the lock is held, run `SET LOCAL lock_timeout = '10s'`, so that a revision cannot stall the old pod's queries behind a table lock for longer than that (critique E3, E6).
4. Read the state ([data-model.md](data-model.md)).
5. Act on the state ([contracts/server-start.md](contracts/server-start.md)). Every Alembic call runs inside `run_sync()` with the connection in `config.attributes["connection"]`. `on_version_apply` records the applied revisions; the stamp step is not counted as applied.
6. Commit and return a `MigrationResult`, or roll back and raise a typed error. A revision's exception, including a lock timeout, becomes `RevisionFailedError(revision, cause)`.
7. Dispose of the engine.

### The server start

`app_initialization()` calls `configure_logging()`, `wait_for_database()`, then `migrate_database(apply=config.SETTINGS.database.db_migrate_on_start)`. On a `DatabaseMigrationError` it logs the message at ERROR and raises it again; uvicorn exits with code 3.

`styrmin server start` calls `configure_logging()` and `migrate_database(...)` inside `asyncio.run()` before `uvicorn.run()`. It never calls `wait_for_database()` or `get_async_engine()`, whose cached engine would keep connections of a closed event loop (critique E1). On a `DatabaseMigrationError` it prints the message and exits with code 1, and uvicorn never starts. Each uvicorn process then runs the application start and finds nothing to do (research R1).

`DatabaseTooOldError`'s message links to `https://docs.styrmin.app/docs/installation/upgrade#database-created-before-v0148` (critique P1). A unit test pins the URL, and the page `docs/docs/installation/upgrade.md` has that section.

### The CLI

- `styrmin db migrate` and `styrmin db init` call `migrate_database(apply=True)`, whatever the setting.
- `styrmin db stamp REVISION` calls `alembic_command.stamp(cfg, REVISION)`.
- `styrmin db status` and `styrmin db downgrade` keep using Alembic's command API with `env.py`'s `asyncio.run()` path.

### The chart

- `values.yaml`:
  - `startupProbe` (`httpGet /health`, `periodSeconds: 10`, `failureThreshold: 60`, `timeoutSeconds: 5`);
  - `styrmin.database.migrateOnStart: true`.
- The server container renders `startupProbe` when the value is set.
- The ConfigMap writes `STYRMIN_DB_MIGRATE_ON_START`.

## Testing Strategy

The tests follow the spec's states, not the internals (PRD "Testing decisions").

| Requirement | Test | Database |
| --- | --- | --- |
| FR-001, FR-002 | `test_migrate_database.py`: empty → head; behind → head; up to date → nothing | PostgreSQL, SQLite |
| FR-003 | v0.2.6 database → `859c9d31dc11` then head; without the index → `DatabaseTooOldError`, schema unchanged, message has the pinned documentation URL; `styrmin db migrate` on both; local-only E2E of the upgrade from v0.2.6 | PostgreSQL, SQLite, vCluster |
| FR-004 | Copy of the script directory with a failing revision → `RevisionFailedError` names it; recorded revision and schema unchanged; captured log has neither URL nor password; app start exits non-zero (uvicorn subprocess test); a revision blocked by another transaction's table lock fails after the lock timeout and leaves the database unchanged | PostgreSQL, SQLite |
| FR-005 | Three processes start at once on a database one revision behind, with a copy of the script directory whose last revision waits 2 seconds; exactly one applies it, at least one logs that it waits for the lock, all three succeed | PostgreSQL |
| FR-006 | `test_helm_startup_migrations.py`: rendered probe budget ≥ 600 s, custom values honoured; E2E read-only check of the deployed probe; local-only upgrade E2E with the chart's `command` value set to `sh -c "sleep 180 && exec styrmin server start"`, `restartCount` 0 | Chart, vCluster |
| Pre-start migration (critique E1) | `styrmin server start` in a subprocess, one process, PostgreSQL one revision behind: migrates, then serves `/health` and a database-backed request | PostgreSQL |
| FR-007 | Rule in the migrations guide; code review | None |
| FR-008 | Unknown revision → warning, nothing applied, revision unchanged, setting on and off | PostgreSQL, SQLite |
| FR-009 | `test_migrations_match_models.py` and its negative self-check | PostgreSQL, SQLite |
| FR-010 | `test_db.py`: `stamp 859c9d31dc11` on a v0.2.6 database records it; `stamp` without a revision fails | SQLite |
| FR-011 | Setting off, for each state of the spec table; `styrmin db migrate` ignores the setting; ConfigMap renders the value | PostgreSQL, SQLite, chart |
| FR-012 | Review of the documentation list (research R13) | None |

E2E (research R12), both with local PASS evidence per Constitution §V:

- `test_server_database_migrations.py::test_server_records_the_latest_revision`: markers `ci`, `api_only`, `shard_general`; reads the shard's stack.
- `test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions`: no `ci` marker. It depends only on the `vcluster` fixture, installs chart and image 0.2.6 from `oci://registry.opsmill.io/opsmill/chart/styrmin`, creates a record through the API, and runs `helm upgrade` to the local chart and image with the slow start above. It asserts four things:
  - the log shows the stamp of `859c9d31dc11`;
  - `styrmin db status` shows the head;
  - the record is still there;
  - `restartCount` is 0.
  If chart 0.2.6 needs prerequisites that the `styrmin_deployment` fixture installs (Garage, FluxCD), the test reuses those steps by extracting them into a helper.

Local proof (quickstart): a database built by the v0.2.6 server, then the new code with PR #631's revision added locally only; and a `helm upgrade` from chart v0.2.6 to the local chart in a local vCluster.

## Quality gates before any pull request

The user asked for these on 2026-12-16; they come before the reviews that the user's global rules require:

1. Run the `deslop` skill on the whole change and apply its fixes.
2. Apply the thermo-nuclear code quality review (`~/.claude/skills/thermo-nuclear-code-quality-review/SKILL.md`) to the change and fix its findings.
3. Run every scenario of [quickstart.md](quickstart.md) locally, in depth, and record the evidence.
4. Then the code review and the security review by agents that did not write the change, as the user's global rules require, before a draft pull request is opened.

## Risks

- **A revision that cannot run in a transaction** (for example `CREATE INDEX CONCURRENTLY`) would fail at start. None exists today (research R3). The migrations guide forbids it, and the code review checks it.
- **A long lock wait.** A process that waits for the lock holds an open transaction. With the startup probe, a wait longer than 10 minutes restarts the waiting pod, which is acceptable.
- **SQLite with several processes.** No lock. Documented as unsupported; the chart allows `database.type: sqlite` but the documentation says one server process.
- **A pod stopped during the migration.** PostgreSQL rolls back the transaction of a closed connection; SQLite rolls back an unfinished transaction from its journal at the next open (both documented behaviour, not run). Checked once in the quickstart.
- **The lock timeout of 10 seconds.** On a busy database, a revision may fail to get its table lock several times; each failure restarts the pod with Kubernetes' back-off, and the old pod keeps serving. The upgrade page says so.
- **Helm timeouts.** `helm upgrade --wait` waits 5 minutes by default; `--atomic` rolls back on timeout. The upgrade page tells people to set `--timeout` above the startup probe budget.
- **The public sandboxes' database.** Assumed to have the v0.1.48 index and to match `859c9d31dc11` (spec, Assumptions). If the assumption is wrong, the server refuses to start and the old pod keeps serving (FR-003, FR-004), so the failure is safe.

## Post-Design Constitution Check

Re-checked after Phase 1 ([data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)) and after the critique: the design adds one database-layer module and changes the call sites only. It adds no GraphQL, service or repository code, no dependency, no CI job and no resource limit. Every requirement has a test, and the user-visible upgrade flow has an E2E test with local PASS evidence (Constitution §V). The documentation list is complete per research R13. Open for the reviewer, not blocking: whether the upgrade E2E should also run in CI. **Gate: pass.**

## Complexity Tracking

No constitution violation to justify.
