# Quickstart: validate the start-up migrations locally

**Feature**: [spec.md](spec.md) | **Contracts**: [server-start.md](contracts/server-start.md), [cli.md](contracts/cli.md), [configuration.md](contracts/configuration.md)

Every scenario runs on the developer's machine before any pull request, as the user asked on 2026-12-16 ("try fully locally in-depth"). Record the command, the output that proves the result, and the time of each run; the pull request's test section uses them.

## Prerequisites

- `uv sync` and `cd frontend && pnpm install` done (AGENTS.md).
- Docker running; `helm`, `kubectl` and `vcluster` on `PATH` (E2E prerequisites, AGENTS.md).
- A throwaway PostgreSQL for the manual scenarios:

```bash
docker run -d --rm --name styrmin641-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=styrmin -p 55432:5432 postgres:16-alpine
export STYRMIN_DB_TYPE=postgres STYRMIN_DB_HOST=localhost STYRMIN_DB_PORT=55432 \
       STYRMIN_DB_NAME=styrmin STYRMIN_DB_USERNAME=postgres STYRMIN_DB_PASSWORD=pw
```

## 1. Automated tests

```bash
uv run invoke format lint
uv run pytest backend/tests/unit/db/test_migrate_database.py backend/tests/unit/db/test_migrations_match_models.py \
  backend/tests/unit/db/test_v0_2_6_baseline.py backend/tests/unit/cli/test_db.py backend/tests/unit/cli/test_server.py \
  backend/tests/unit/test_helm_startup_migrations.py backend/tests/unit/services/telemetry/test_server_startup.py -v
uv run invoke test
```

Expected: every test passes, on PostgreSQL and SQLite where parametrised.

## 2. Fresh install (User Story 1, FR-002)

```bash
uv run styrmin server start --port 8001 &   # empty database
uv run styrmin db status                    # expected: 859c9d31dc11 (head)
```

Expected log: "no recorded revision, empty database", one line per applied revision, "database at 859c9d31dc11". `curl localhost:8001/health` answers. Stop the server.

## 3. Database built by v0.2.6 (User Story 2, FR-003, SC-004) — local proof with PR #631

1. Reset the database. In a separate worktree at `v0.2.6` (`git worktree add ../styrmin-v026 v0.2.6`), start the v0.2.6 server on the same database. It builds the schema with `create_all`. Stop it. `uv run styrmin db status` (new code) shows no revision.
2. In the feature worktree, add PR #631's revision and model change locally only, not committed: `gh pr diff 631` for the files under `backend/styrmin_backend/db/`.
3. `uv run styrmin server start --port 8001`.
4. Expected log: "v0.1.48 index found, recording 859c9d31dc11 (v0.2.6)", then "Applied database revision a2a102e37495", then "The database is at revision a2a102e37495" (wording corrected after the run of 2026-12-16; the server logs its own lines, not Alembic's "Running upgrade"). `styrmin db status` shows `a2a102e37495`. The column `backup.description` exists (`\d backup` in `psql`). The backup list query of the GraphQL API answers without error.
5. Remove the local PR #631 files.

## 4. Database created before v0.1.48 (FR-003, SC-005)

Repeat step 3.1, then `DROP INDEX ix_backup_instance_id;`. Start the new server.

Expected: exit code 1 from `styrmin server start`; the message says the database was created before v0.1.48, gives the two ways forward and the documentation link; `styrmin db status` still shows no revision; the index is still missing and no table changed (`pg_dump --schema-only` before and after are identical).

## 5. A failed revision (User Story 3, FR-004, SC-003)

Add, locally only, a revision after the head that adds a column and then raises. Start the server on a database at the head.

Expected:

- exit code 1;
- the log names the revision and the error;
- `styrmin db status` is unchanged;
- the column does not exist;
- `grep -E 'pw|postgresql\+asyncpg://' <log>` finds nothing.

Repeat with `uvicorn styrmin_backend.server.app:app` and expect exit code 3. Remove the revision.

## 6. Several processes at once (User Story 4, FR-005)

With a local revision after the head that sleeps 5 seconds, start three servers at once on ports 8001-8003. Expected: one log shows "Running upgrade"; the other two log that another process is applying database revisions, then "nothing to apply"; the three answer `/health`.

Lock timeout: in `psql`, `BEGIN; SELECT * FROM backup LIMIT 1;` and keep the transaction open. Start the server with a local revision that alters `backup`. Expected: after about 10 seconds the start fails, the log names the revision and a lock timeout, and nothing changed. `COMMIT` in `psql`, start again: the revision applies. Then `styrmin server start --workers 3` on a database one revision behind: one upgrade in the log. Remove the revision.

## 7. Automatic migration off (User Story 6, FR-011)

`STYRMIN_DB_MIGRATE_ON_START=false`:

- database one revision behind → exit 1, message names `styrmin db migrate`, schema unchanged;
- `styrmin db migrate` → applies the revision (the setting does not apply to the command);
- start again → starts;
- empty database → exit 1, nothing created.

## 8. Unknown revision (User Story 7, FR-008)

`UPDATE alembic_version SET version_num = 'ffffffffffff';` then start, with the setting on and then off. Expected: the warning names `ffffffffffff` and says a rollback of one release is supported; the server answers `/health`; the recorded revision is unchanged.

## 9. `styrmin db stamp` (User Story 9, FR-010)

On a database built by the v0.2.6 server: `uv run styrmin db stamp` fails with a usage error and writes nothing; `uv run styrmin db stamp 859c9d31dc11` then `styrmin db status` shows `859c9d31dc11`.

## 10. docker compose on SQLite

`docker compose up` with a new volume, then again with the volume of a v0.2.6 compose run. Expected: both start; the second records `859c9d31dc11` first.

## 11. `helm upgrade` from v0.2.6 in a local vCluster (User Stories 1, 2, 5; SC-001, SC-002, SC-004)

1. Follow `docs/docs/installation/vcluster-local.md` to install chart and image `0.2.6` from `oci://registry.opsmill.io/opsmill/chart/styrmin`.
2. Create one deployment so that the database has data.
3. Build the local image and load it into the vCluster as the E2E fixtures do (`backend/tests/e2e/conftest.py`).
4. Run a client that calls the GraphQL API every second and records every error (`while true; do curl …; sleep 1; done`).
5. `helm upgrade` to the local chart (`./helm/styrmin`, image tag of the local build).

Expected:

- the new pod logs "recording 859c9d31dc11 (v0.2.6)";
- `kubectl exec … styrmin db status` shows the head;
- the pod has `restartCount` 0;
- the client recorded no error caused by the upgrade;
- the deployment of step 2 is still listed.

Then `helm rollback` to v0.2.6. Expected (spec, edge cases): the v0.2.6 server starts on the database at the head, because it does not read the recorded revision and `create_all` adds nothing; the deployment of step 2 is listed. Then `helm upgrade` again: the new server logs "database at `<head>`, nothing to apply".

Stop the server pod during a slow migration, with a local revision that sleeps 60 seconds and `kubectl delete pod` after 10 seconds. Expected: the recorded revision and the schema are unchanged, and the next pod applies the revision.

## 12. E2E

```bash
# CI test, on the shard's stack
sleep infinity | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision" -v -s --pdb 2>&1 | tee /tmp/e2e-641-ci.log
# Local-only upgrade test, in its own vCluster
sleep infinity | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions" -v -s --pdb 2>&1 | tee /tmp/e2e-641-upgrade.log
```

Record for each test the five items of Constitution §V:

- the node ID;
- the command;
- the ISO 8601 time;
- the vCluster id and kubeconfig path;
- the `PASSED` line.

The upgrade test takes the install of v0.2.6 plus about 4 minutes for the slow start.

## Clean up

```bash
docker rm -f styrmin641-pg
git worktree remove ../styrmin-v026
```
