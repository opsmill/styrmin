# Local validation: spec 034

This file records the commands, outputs and times of the local runs for this feature.

Times are ISO 8601 UTC. In quoted output, the worktree path is shortened to `<repo>`.

## Baseline

Task T001. State before any change for spec 034:

- commit `fb31da23bb69ab159f5b14a34997b5d1af12370e`, branch `feat/641-migrate-at-startup`;
- `git status --short` was empty before and after each run below;
- uv 0.12.15, Python 3.14.7, macOS (Darwin 25.6.0, arm64).

### Format and lint, first run: failed on frontend code generation

- Command: `uv run invoke format lint`
- Time: 2026-12-16T15:45:43Z to 2026-12-16T15:45:55Z
- Exit code: 1
- The format, ruff, ty, rumdl, yamllint and GraphQL validation steps passed, with the same output as the second run below.
- The step "Validating generated types are up to date" failed: the SDK check passed, then `pnpm codegen` failed because `frontend/node_modules` did not exist in this worktree. `AGENTS.md` lists `cd frontend && pnpm install` as a setup step after cloning.

Output of the failed step:

```text
Encountered a bad command exit code!

Command: 'cd frontend && pnpm codegen'

Exit code: 1

Stdout:


> frontend@0.0.0 codegen <repo>/frontend
> graphql-codegen --config codegen.ts

 ELIFECYCLE  Command failed.
 WARN   Local package.json exists, but node_modules missing, did you mean to install?

Stderr:

sh: graphql-codegen: command not found
```

### Frontend package install

This is the setup step from `AGENTS.md`. It changes no tracked file.

- Command: `cd frontend && pnpm install --frozen-lockfile` (pnpm 10.34.5)
- Time: 2026-12-16T15:46:19Z to 2026-12-16T15:46:21Z
- Exit code: 0
- Last line: `Done in 2.5s using pnpm v10.34.5`
- `git status --short` after the install: empty.

### Format and lint, second run: passed

- Command: `uv run invoke format lint`
- Time: 2026-12-16T15:46:55Z to 2026-12-16T15:47:06Z
- Exit code: 0

Summary lines, in step order (the ty progress bar is left out):

```text
1138 files left unchanged
All checks passed!
 - Formatting markdown files with rumdl
Success: No issues found in 67 files (22ms)
 - Check code with ruff
All checks passed!
 - Check code with ty
All checks passed!
 - Check markdown files with rumdl
Success: No issues found in 67 files (9ms)
 - Check YAML files with yamllint
./driver/examples/infrahub-mcp/driver.styrmin.yml
  57:3      warning  comment not indented like content  (comments-indentation)
./.specify/workflows/speckit/workflow.yml
  1:1       warning  missing document start "---"  (document-start)
./.specify/presets/reconcile-opsmill/preset.yml
  1:1       warning  missing document start "---"  (document-start)
./.specify/presets/critique-opsmill/preset.yml
  1:1       warning  missing document start "---"  (document-start)
│ ▶ Validating GraphQL operations against schema...                            │
284/284 .graphql files passed validation.
│ ▶ Validating generated types are up to date...                               │
```

yamllint reports 4 warnings and no errors. The generated-types step prints nothing when it passes.

### Unit tests

Command for both runs:

```bash
uv run pytest backend/tests/unit/db backend/tests/unit/cli backend/tests/unit/services/telemetry/test_server_startup.py -q
```

The PostgreSQL tests use the `postgres:16-alpine` image through testcontainers (`backend/tests/conftest.py` line 229).

- First run: 2026-12-16T15:46:19Z to 2026-12-16T15:46:46Z, exit code 0, `84 passed in 18.31s`.
  - It ran at the same time as the frontend package install and the `docker pull postgres:16-alpine` of T002 (2026-12-16T15:46:37Z to 2026-12-16T15:46:42Z), which replaced the local image with a newer one.
  - Which image version this run used is not known.
- Second run, with nothing else running: 2026-12-16T15:47:12Z to 2026-12-16T15:47:34Z, exit code 0, `84 passed in 17.10s`. This run used the image pulled in T002.

Baseline: 84 passed, 0 failed, 0 skipped.

## Local tools

Task T002.

- `docker info` at 2026-12-16T15:46:32Z, exit code 0:
  - client 29.9.2, server 29.9.2, context `desktop-linux`;
  - Docker Desktop, kernel 7.0.14-linuxkit, aarch64;
  - 18 CPUs, 40.08 GiB memory, storage driver overlayfs.
- `helm version` at 2026-12-16T15:46:32Z, exit code 0:
  `version.BuildInfo{Version:"v4.3.0", GitCommit:"bec5b06ed841fe5269972d864d5177944fd5970f", GitTreeState:"clean", GoVersion:"go1.27.1", KubeClientVersion:"v1.37"}`
- `vcluster --version` at 2026-12-16T15:46:32Z, exit code 0: `vcluster version 0.37.1`
- `kubectl version --client` at 2026-12-16T15:46:33Z, exit code 0: `Client Version: v1.36.1`, `Kustomize Version: v5.8.1`
- `docker pull postgres:16-alpine` from 2026-12-16T15:46:37Z to 2026-12-16T15:46:42Z, exit code 0:
  - `Digest: sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585`
  - `Status: Downloaded newer image for postgres:16-alpine`
  - `docker image inspect` reports the image was created at 2026-12-16T02:25:10Z, with `PG_VERSION=16.16`.

## E2E

### Latest runs, after T056 and T057 (T059)

T056 and T057 changed product code that both tests run: `backend/styrmin_backend/db/migrate.py`, `backend/styrmin_backend/server/logging.py` and `backend/styrmin_backend/cli/db.py`, last modified at 2026-12-16T18:56:25Z, after the T035 runs below. Both tests ran again, each in its own pytest session, on the uncommitted working tree over `fb31da23`. These are the latest runs. The subsections that follow them describe the T035 runs and the earlier runs.

Files during these runs:

- The test file, `backend/tests/e2e/helpers/local_styrmin.py` and `backend/tests/e2e/conftest.py` have the same SHA-256 as during the T035 runs: `718d27e8…`, `18036de5…`, `3ef8ec8a…`.
- Product files, SHA-256: `db/migrate.py` `cb2eafaff356d2e72a8c67d0f806d6652ec3181fb6b359d8e13c38c4e5ce9a42`, `server/logging.py` `bdeed0215e385f7ef87030e45219c58adf056101d56e18a4aaf216ea1583df27`, `cli/db.py` `46608eb09d30d1ff41bd0e4d1e59e1b5bfc0cc5fe1b1f1320bbefbf20488af0b`.
- No file of the change changed during the runs. A SHA-256 of `git diff fb31da23` plus the untracked files, leaving out this file and `tasks.md`, was `e8e9bcfdea53545cee54feca3fbcdf1915af222f3664f8b09f0308c4fc8f4888` at 2026-12-16T20:14:36Z and again at 2026-12-16T20:32:47Z.
- At 2026-12-16T20:32:47Z, the image `registry.opsmill.io/opsmill/styrmin:latest`, which each session builds with `docker compose build`, holds the same SHA-256 for these three product files.

Both sessions ran at the same time as parts of quickstart step 11, which used its own vCluster (`styrmin641-qs`): the CI test during the install of v0.2.6 (11.1), the upgrade test during 11.6.

Constitution §V evidence, `test_server_records_the_latest_revision`:

- (a) Node ID: `backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[api-chromium]`. The `[ui-chromium]` variant is skipped by the `api_only` marker.
- (b) Command, from the repository root (`<scratchpad>` is the session scratchpad directory):

  ```bash
  sleep 365d | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision" -v -s --pdb 2>&1 | tee <scratchpad>/e2e/e2e-641-ci.log
  ```

- (c) Time: the session started at 2026-12-16T20:14:39Z. pytest printed `PASSED` at 2026-12-16T20:16:49Z, the time at which the next line of the log, the teardown of the vCluster, started (`21:16:49` in the local time of the vCluster CLI, UTC+1). The session took 131.52 s.
- (d) Cluster: vCluster `pytest-ac04d74d-46f3-449b-8688-328b7dc40f21`, created and deleted by the session fixture. Kubeconfig: `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-160/vcluster0/kubeconfig`.
- (e) Output, without the fixture output that `-s` prints between the node ID and `PASSED`:

  ```text
  backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[api-chromium]
  PASSED
  backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[ui-chromium] SKIPPED
  ============= 1 passed, 1 skipped, 2 warnings in 131.52s (0:02:11) =============
  ```

Constitution §V evidence, `test_helm_upgrade_from_v0_2_6_applies_the_revisions`:

- (a) Node ID: `backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions`. The test is not parametrised.
- (b) Command, from the repository root:

  ```bash
  sleep 365d | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions" -v -s --pdb 2>&1 | tee <scratchpad>/e2e/e2e-641-upgrade.log
  ```

- (c) Time: the session started at 2026-12-16T20:24:27Z. pytest printed `PASSED` at 2026-12-16T20:29:58Z, the time at which the teardown of the vCluster started on the same line (`21:29:58` local time, UTC+1). The session took 333.11 s. `helm install` of chart 0.2.6 is `LAST DEPLOYED` `21:25:03` local time, and `helm upgrade` to `./helm/styrmin` is `LAST DEPLOYED` `21:26:26` local time.
- (d) Cluster: vCluster `pytest-6dcc35c9-8232-4022-bf81-ec3d629b5a31`, created and deleted by the session fixture. Kubeconfig: `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-161/vcluster0/kubeconfig`.
- (e) Output, without the `helm` and `docker compose build` output between the node ID and `PASSED`, and without the vCluster teardown line that follows `PASSED` on the same line:

  ```text
  backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions
  PASSED
  ================== 1 passed, 3 warnings in 333.11s (0:05:33) ===================
  ```

After each session printed its summary, the `sleep 365d` process of its command was stopped with `kill` (pytest had already exited).

### `test_server_records_the_latest_revision`

Tasks T019, T020, and the first bullet of T034 with this test's part of T035: one run covers the database revision, the server log and the startup probe.

The test reads the session stack and changes nothing:

- `styrmin db status`, run in the server pod with `kubectl exec`, shows `Rev: <head> (head)` for each head of the script directory;
- the server log has an INFO line with `The database is at revision <head>`;
- the `styrmin-server` container of the server Deployment has a startup probe on `/health`, port `http`, and `initialDelaySeconds + periodSeconds × failureThreshold` is at least 600 seconds.

Constitution §V evidence of the passing run of T035. The test file changed after the T020 run: T024 added the upgrade test, and two steps of this test moved into helpers that both tests use (`_script_heads`, `_assert_database_at_heads`). The `styrmin_deployment` fixture now calls `build_local_styrmin()` and `local_image_tag_args()` of `backend/tests/e2e/helpers/local_styrmin.py`, which hold the same commands as before.

- (a) Node ID: `backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[api-chromium]`. The `[ui-chromium]` variant is skipped by the `api_only` marker.
- (b) Command:

  ```bash
  sleep 365d | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision" -v -s --pdb 2>&1 | tee t035-ci.log
  ```

  This is the command of T020 with `sleep 365d` in place of `sleep infinity`. The `sleep` of macOS rejects `infinity`: it prints `usage: sleep number[unit] [...]` and exits with 1, so pdb reads an end of file at once and the session deletes the cluster.
- (c) Time: the session started at 2026-12-16T18:07:58Z. pytest printed `PASSED` at 2026-12-16T18:10:09Z, the time at which the next line of the log, the teardown of the vCluster, started (`19:10:09` in the local time of the vCluster CLI, UTC+1). The session took 132.66 s.
- (d) Cluster: vCluster `pytest-08bd1639-48ad-4bd6-9e08-17af001fd167`, created and deleted by the session fixture. Kubeconfig: `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-150/vcluster0/kubeconfig`. On macOS, pytest's temporary directory is under `/var/folders`, not `/tmp`.
- (e) Output. With `-s`, the session fixtures print between the node ID and `PASSED`; that output is left out here:

  ```text
  backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[api-chromium]
  PASSED
  backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[ui-chromium] SKIPPED
  ============= 1 passed, 1 skipped, 2 warnings in 132.66s (0:02:12) =============
  ```

Other facts of the run:

- The session built `registry.opsmill.io/opsmill/styrmin:latest` with `docker compose build` from the working tree, and installed `./helm/styrmin` with the E2E values.
- SHA-256 before the run and after it:
  - test file: `718d27e8b56c76dc0540ca13836972f15360328e908b08ccf60d5f2942087a7d`;
  - `backend/tests/e2e/helpers/local_styrmin.py`: `18036de57cea85f8288a2c40d11b614fb3309ff8482d87004d1446f1b03463da`;
  - `backend/tests/e2e/conftest.py`: `3ef8ec8a64d5ab2a2723a966b30a5578b6bf7423c36ccb7a5b324436453efc91`.

The T020 run passed earlier on the first version of the file (SHA-256 `f39ce4a0f3983aae10dab2aa7c8357909d5650e9d4f3ccadb4378f18d6347e49`): session started at 2026-12-16T17:46:51Z, `PASSED` at 2026-12-16T17:49:04Z, vCluster `pytest-91de37d2-2e74-4f57-8c47-01ca883326a1`, kubeconfig `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-147/vcluster0/kubeconfig`, `1 passed, 1 skipped, 2 warnings in 134.67s (0:02:14)`.

#### The server container restarts while the stack starts

The first full run, at 2026-12-16T17:42Z (vCluster `pytest-b6d919a2-de9b-4265-a052-7f7d559b224f`), failed. That version of the test required a line that ends with `The database is at revision 859c9d31dc11`, the line of the container that applied the revisions. The server pod had restarted its container twice, and the log of the running container had only `The database is at revision 859c9d31dc11, the latest: nothing to apply`, twice: once from the step of `styrmin server start`, once from the application start. The test now accepts both lines.

During the T020 run, a script read the server pod every 2 seconds and saved the log of each previous container:

| Container | Started | Ended | Exit code | What its log shows |
| --- | --- | --- | --- | --- |
| 1 | 17:48:10Z | 17:48:21Z | 1 | 10 tries to reach PostgreSQL were refused; the step of `styrmin server start` raised `ConnectionError: Database not available after 10 retries` |
| 2 | 17:48:23Z | 17:48:37Z | 3 | PostgreSQL answered at the 7th try; "The database has no recorded revision and no Styrmin table", then "Applied database revision …" for each revision; then the application start raised `RuntimeError: Failed to reach API at http://prefect-server:4200/api/`, and uvicorn exited |
| 3 | 17:48:49Z | running | | The database was at the head: nothing to apply |

So the server that applied the revisions was not the one that served the tests. Not verified: whether the server of `fb31da23` restarted in the same way. Its database wait had the same budget, 10 tries 1 second apart (`wait_for_database` in `backend/styrmin_backend/db/utils.py` at `fb31da23`).

An earlier start, at 2026-12-16T17:41:26Z, was stopped during the vCluster creation, because the test file changed after pytest had collected it. Its vCluster, `pytest-6b2dcb79-9d14-46a5-9fda-b19a4a56ef16`, was deleted with `vcluster delete --driver=docker`.

### `test_helm_upgrade_from_v0_2_6_applies_the_revisions`

Tasks T024, T025, the second bullet of T034, and this test's part of T035. The test has no `ci` marker, so the CI job does not select it. It depends on the `vcluster` fixture and on `admin_credentials`, not on `styrmin_deployment`. In order, it:

1. skips if the cluster of the session already has a release of the Styrmin chart (`helm list --all-namespaces --deployed --failed --pending`);
2. runs `helm install` of `oci://registry.opsmill.io/opsmill/chart/styrmin` version `0.2.6`, with the E2E values and `image.tag` and `styrmin-agent.image.tag` set to `0.2.6`, so the cluster pulls the released image from `registry.opsmill.io`;
3. logs in as the admin through a port-forward to the server, and creates the cluster record `created-by-v0-2-6` with the SDK (`createCluster`; the GraphQL schema of v0.2.6 and of the working tree are the same: `git diff v0.2.6 -- schema.graphql python_sdk` is empty);
4. builds the image and the chart dependencies of the working tree with `build_local_styrmin()`, the same commands as the `styrmin_deployment` fixture;
5. runs `helm upgrade` to `./helm/styrmin` with the E2E values, which select the local image `latest`, and `--set-json command=["sh","-c","sleep 180 && exec styrmin server start"]`;
6. waits until the v0.2.6 server pod is deleted, then asserts on the one server pod left:
   - its container command is the delayed start;
   - its `styrmin-server` container is ready and its `restartCount` is 0;
   - its log has an INFO line with `recording revision 859c9d31dc11 (v0.2.6)`;
   - `styrmin db status` in the pod shows `Rev: <head> (head)` for each head;
   - the cluster record of step 3 is listed, with the same id and name.

Chart 0.2.6 needed no prerequisite that the `styrmin_deployment` fixture installs: the test installs no Garage, and the install and the upgrade passed. The E2E values set `velero.backupsEnabled: false`, so Velero needs no storage location at install. The FluxCD controllers are part of the chart's agent (`docs/docs/installation/vcluster-local.md`, step 6).

Constitution §V evidence of the passing run of T035:

- (a) Node ID: `backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions`. The test is not parametrised.
- (b) Command:

  ```bash
  sleep 365d | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions" -v -s --pdb 2>&1 | tee t035-upgrade.log
  ```

  This is the command of T025 with `sleep 365d` in place of `sleep infinity`, for the reason given for the other test.
- (c) Time: the session started at 2026-12-16T18:10:57Z. pytest printed `PASSED` at 2026-12-16T18:16:19Z, the time at which the teardown of the vCluster started on the same line (`19:16:19` local time, UTC+1). The session took 324.08 s.
- (d) Cluster: vCluster `pytest-e7afdf35-8431-4f8c-aa9f-a07e1c7815a6`, created and deleted by the session fixture. Kubeconfig: `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-151/vcluster0/kubeconfig`.
- (e) Output. With `-s`, the `helm` and `docker compose build` output prints between the node ID and `PASSED`; that output is left out here, and so is the vCluster teardown line that follows `PASSED` on the same line:

  ```text
  backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions
  PASSED
  ================== 1 passed, 3 warnings in 324.08s (0:05:24) ===================
  ```

The SHA-256 of the three files during this run are those of the run of the other test above.

What happened during the run. A script read the server pods every 5 seconds and saved the log and the object of the upgraded pod once it was ready. Times are UTC:

| Time | Event |
| --- | --- |
| 18:11:30 | `helm install` of chart 0.2.6 started (`LAST DEPLOYED` of revision 1) |
| 18:11:47 to 18:12:26 | The v0.2.6 server pod `styrmin-server-765bb4995f-clg9n` restarted its container twice while the stack started, as on a fresh install of the working tree (section above). This is the pod of the first install, not of the upgrade. |
| 18:12:48 | `helm upgrade` to `./helm/styrmin` started (`LAST DEPLOYED` of revision 2) |
| 18:13:05 | The container of the new pod `styrmin-server-78c98cf794-pnj8l` (image `registry.opsmill.io/opsmill/styrmin:latest`) started its `sleep 180` |
| 18:16:07.516 | The new server recorded `859c9d31dc11` |
| 18:16:15 | The new pod became Ready, 190 seconds after its container started, with `restartCount` 0. Kubernetes started deleting the v0.2.6 pod: its `deletionTimestamp` was 18:16:45, the end of its 30-second grace period. |
| 18:16:19 | pytest printed `PASSED` |

The lines about revisions in the log of the new pod, as saved:

```text
2026-12-16 18:16:07.516 | INFO     | styrmin_backend.db.migrate:_migrate:201 - The database has no recorded revision and has the index ix_backup_instance_id of v0.1.48: recording revision 859c9d31dc11 (v0.2.6)
2026-12-16 18:16:07.572 | INFO     | styrmin_backend.db.migrate:migrate_database:156 - The database is at revision 859c9d31dc11
2026-12-16 18:16:11.523 | INFO     | styrmin_backend.db.migrate:_read_state:252 - The database is at revision 859c9d31dc11, the latest: nothing to apply
```

The first two lines come from the step of `styrmin server start`, the third from the application start. No line says "Applied database revision", because `859c9d31dc11` is the head of the working tree: no revision follows it today.

#### Earlier runs of the upgrade test

- Run 1, started at 2026-12-16T17:58:34Z, failed at step 1: `helm list` exited with `Error: unknown flag: --all`. Helm 4.3.0 has no `--all` flag. The test now passes `--deployed --failed --pending`. Not verified: that Helm 3 accepts these flags; only Helm 4.3.0 is installed here. The session was stopped at the pdb prompt, and its vCluster, `pytest-327a64e2-7d47-4192-a5f3-0c3af617ce7d`, was deleted with `vcluster delete --driver=docker`.
- Run 2, the T025 run, passed. The test already had the T034 extension and the same SHA-256 as the T035 run. Session started at 2026-12-16T18:00:05Z, `PASSED` at 2026-12-16T18:05:59Z, vCluster `pytest-de51290f-5d8f-4725-96b7-ac59bb1ac531`, kubeconfig `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-149/vcluster0/kubeconfig`, `1 passed, 3 warnings in 356.15s (0:05:56)`. The new server pod started its container at 18:02:45Z and became Ready between 18:05:53Z and 18:05:58Z, with `restartCount` 0.

#### Both tests in one session: the upgrade test skips

To check step 1, the whole file ran in one session (`sleep 365d | uv run pytest backend/tests/e2e/test_server_database_migrations.py -v -s --pdb -rs`), started at 2026-12-16T18:16:52Z, vCluster `pytest-609611db-80f5-4d85-b2e7-87c7cc1c087b`. pytest ran the CI test first, so `styrmin_deployment` installed Styrmin, and the upgrade test skipped:

```text
SKIPPED [1] backend/tests/e2e/test_server_database_migrations.py:243: The vCluster of this session already has the Styrmin release ['styrmin/styrmin (styrmin-0.2.6)'], installed by another test. This test installs v0.2.6 in a cluster without Styrmin: run it alone, in its own pytest session.
============= 1 passed, 2 skipped, 2 warnings in 118.85s (0:01:58) =============
```

The release in the message is the one of the working tree: its chart has version 0.2.6 too.

### Collection, format and lint

- `uv run pytest backend/tests/e2e/test_server_database_migrations.py --collect-only -q`: `3 tests collected`, the two variants of the CI test and the upgrade test; the shard-marker check passed.
- The selection of the CI job, `-m "ci and shard_general" -k "api-chromium"`, selects only `test_server_records_the_latest_revision[api-chromium]`: `1/3 tests collected (2 deselected)`.
- `uv run invoke format lint`, at 2026-12-16T18:07Z, before the T035 runs: exit code 0, `1150 files left unchanged`.
- After the T035 runs, nothing was left running: `vcluster list --driver=docker` listed no vCluster, and no `pytest` or `sleep 365d` process was left.

## Checks

Tasks T053 to T055. All commands ran from the repository root of the worktree, on the uncommitted working tree over `fb31da23`. A SHA-256 of `git diff` plus the untracked files, taken before T054 and again after T055 (before this section was written), was the same (`c1506b2cdf16b414c2cd553b768136f76e01ceaa`): the checks changed no file.

### T053: no dependency added

- `git fetch origin develop` at 2026-12-16T18:34:14Z. `origin/develop` is `653c41fea173f40453f9c2daf09713f643762ee5` (also the value of `git ls-remote origin refs/heads/develop`), the parent of `fb31da23`.
- The local branch `develop` is `bfa0245a4b89da1cff25211eee6cae17fe67a8a9`, 1013 commits behind `origin/develop` and 0 ahead.

Command, at 2026-12-16T18:34:26Z, with `<base>` set to each of `develop`, `origin/develop` and `fb31da23`:

```bash
git diff <base> -- pyproject.toml uv.lock '*/pyproject.toml' frontend/package.json frontend/pnpm-lock.yaml docs/package.json docs/pnpm-lock.yaml
```

| Base | Lines of output |
| --- | --- |
| `origin/develop` | 0 |
| `fb31da23` | 0 |
| `develop` (local) | 973 |

The 973 lines against the local `develop` come from the 1013 commits of `origin/develop` that the local branch does not have: the output of `git diff develop origin/develop` with the same paths is byte for byte the same (`cmp` reports no difference). They change `pyproject.toml`, `uv.lock`, and the `pyproject.toml` files of `backend`, `cli`, `python_sdk` and `driver/examples/simple-app/src`.

No changed or untracked file of the change, compared with `origin/develop`, is a dependency manifest or lock file (`pyproject.toml`, `uv.lock`, `requirements*.txt`, `package.json`, `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `go.mod`, `go.sum`, `Chart.yaml`, `Chart.lock`).

Result: the change adds no dependency. The Trivy scan does not apply.

### T054: format, lint, GraphQL validation and tests

#### Format and lint

- Command: `uv run invoke format lint`
- Time: 2026-12-16T18:34:49Z to 2026-12-16T18:35:03Z
- Exit code: 0

```text
1150 files left unchanged
All checks passed!
Success: No issues found in 70 files (31ms)
 - Check code with ruff
All checks passed!
 - Check code with ty
All checks passed!
 - Check markdown files with rumdl
Success: No issues found in 70 files (13ms)
284/284 .graphql files passed validation.
```

yamllint reports the same 4 warnings as in the baseline, and no errors. The generated-types step prints nothing when it passes.

#### GraphQL validation

- Command: `uv run invoke validate-graphql`
- Time: 2026-12-16T18:35:08Z to 2026-12-16T18:35:10Z
- Exit code: 0
- Summary line: `284/284 .graphql files passed validation.`

#### Backend tests

`uv run invoke test` runs `pytest tests --ignore=tests/e2e` in `backend/` (`tasks/__init__.py`, task `test`): the unit, functional and integration tests, and no E2E test.

- Command: `uv run invoke test`
- Time: 2026-12-16T18:35:14Z to 2026-12-16T18:43:42Z
- Exit code: 1
- Summary line: `====== 1 failed, 6305 passed, 3 skipped, 41 warnings in 484.62s (0:08:04) ======`
- The only failure:

  ```text
  FAILED tests/unit/services/telemetry/test_sender.py::test_send_report_returns_false_when_the_connection_is_refused - assert 7.793107917008456 < 2
  ```

The frontend tests ran at the same time, from 2026-12-16T18:35:15Z to 2026-12-16T18:35:38Z.

Which 3 tests were skipped is not known: the run did not use `-rs`. None of them is in the new or changed test files. This command, at 2026-12-16T18:45:57Z to 2026-12-16T18:48:04Z, gave `175 passed in 121.76s (0:02:01)`, with no `SKIPPED` line:

```bash
cd backend && uv run pytest tests/unit/db tests/unit/server tests/unit/test_helm_startup_migrations.py tests/unit/cli/test_config.py tests/unit/cli/test_db.py tests/unit/cli/test_server.py tests/unit/services/telemetry/test_server_startup.py -q -rs -p no:cacheprovider
```

#### The telemetry test fails on the base commit too

The change does not touch the test or the code it tests: `git diff --stat fb31da23 -- backend/tests/unit/services/telemetry/test_sender.py backend/styrmin_backend/services/telemetry/` is empty. The test asserts that `send_report` gives up on a refused connection in less than 2 seconds (`FAILURE_TIME_LIMIT_SECONDS = 2`).

Proof on a clean checkout of `fb31da23`:

1. `git worktree add <scratchpad>/base-wt fb31da23`, then `uv sync` in it (2026-12-16T18:43:58Z, exit code 0). `git status --short` there was empty. Python imported `styrmin_backend` from `<scratchpad>/base-wt/backend/styrmin_backend`, with the environment `<scratchpad>/base-wt/.venv`.
2. In `<scratchpad>/base-wt/backend`, three runs, one after the other, with nothing else running:

   ```bash
   uv run pytest "tests/unit/services/telemetry/test_sender.py::test_send_report_returns_false_when_the_connection_is_refused" -q -p no:cacheprovider
   ```

   | Time | Result |
   | --- | --- |
   | 2026-12-16T18:44:03Z | `assert 7.792772791988682 < 2`, `1 failed in 7.93s` |
   | 2026-12-16T18:44:24Z | `assert 7.803160542011028 < 2`, `1 failed in 7.93s` |
   | 2026-12-16T18:44:35Z | `assert 7.796854166983394 < 2`, `1 failed in 7.92s` |

3. The same command in this worktree, alone, at 2026-12-16T18:44:51Z: `assert 7.831989957980113 < 2`, `1 failed in 7.95s`.
4. `git worktree remove <scratchpad>/base-wt`: exit code 0.

On this Mac the refused connection takes about 7.8 seconds on both commits, in every run, with or without other load: the failure does not come from this change. Not investigated: why the refused connection takes 7.8 seconds here.

#### Frontend tests

- Command: `cd frontend && pnpm test` (`vitest run`, pnpm 10.34.5, Node v26.5.0)
- Time: 2026-12-16T18:35:15Z to 2026-12-16T18:35:38Z
- Exit code: 0
- Summary lines:

  ```text
   Test Files  109 passed (109)
        Tests  1305 passed (1305)
  ```

### T055: documentation build

- `cd docs && pnpm install`, 2026-12-16T18:45:15Z to 2026-12-16T18:45:18Z, exit code 0, `Done in 3.7s using pnpm v10.34.5`. `docs/node_modules` did not exist before. pnpm warned `Ignored build scripts: core-js-pure@3.49.0, core-js@3.49.0.`; the build below passed without them.
- `cd docs && pnpm build` (`docusaurus build`, `@docusaurus/core` 3.9.2), 2026-12-16T18:45:24Z to 2026-12-16T18:45:40Z, exit code 0:

  ```text
  [webpackbar] ✔ Server: Compiled successfully in 8.83s
  [webpackbar] ✔ Client: Compiled successfully in 11.91s
  [SUCCESS] Generated static files in "build".
  ```

- Broken links: `docs/docusaurus.config.ts` sets `onBrokenLinks: 'throw'`, so a broken link fails the build. The log has no line about broken links, broken anchors or broken Markdown links. Its only warnings are the Docusaurus update notice, the Browserslist notice that `caniuse-lite` is 9 months old, and the Node `ExperimentalWarning` about `localStorage`.
- Anchor: `grep -o 'id="database-created-before-v0148"' docs/build/docs/installation/upgrade/index.html` prints the anchor once. The same page links to it 3 times (`href="#database-created-before-v0148"`).
- `docs/build/`, `docs/node_modules/` and `docs/.docusaurus/` are ignored by `docs/.gitignore` (`git check-ignore -v`), and `git status --short` lists the same 50 entries as before the checks.

## Quality gates

Tasks T056 and T057, run on 2026-12-16 on the uncommitted working tree over `fb31da23` (`git diff fb31da23` plus the untracked files). No commit was made. No E2E file changed; product code that the E2E tests run changed (`db/migrate.py`, `server/logging.py`, `cli/db.py`), so the E2E tests need to run again (T059). No log line or error message text of the server start changed.

### T056: `deslop`

Changes made:

- `RevisionFailedError` no longer sets `self.__cause__` in its constructor: its only `raise` uses `from error`, which sets it. It no longer keeps `recorded_before` as an attribute: nothing reads it, and `data-model.md` lists only `revision` and `__cause__`.
- `migration_states.ADD_PROBE_COLUMN_SOURCE` replaces three copies of the same revision source (two in `test_migrate_database.py`, one in `test_migration_states.py`). `FAILING_REVISION_SOURCE` is built from it.
- The docstring of `_upgrade_path()` says that it makes the same call to the public `iterate_revisions()` as Alembic's private `_upgrade_revs()`.

### T057: thermo-nuclear maintainability review

No file passes 1000 lines: the largest file of the change is `backend/tests/unit/db/test_migrate_database.py`, 539 lines.

Fixed:

1. `_known()` in `db/migrate.py` called `ScriptDirectory.get_revision()` and inspected `CommandError.__cause__` to tell a missing revision from other errors. Replaced by a set of the revisions of the script directory (`walk_revisions()`, public API). The function, and the imports of `ResolutionError` and `CommandError`, are gone.
2. `configure_logging()` in `server/logging.py` kept module state (`_stderr_handler_id`), the id `0` of loguru's default handler, and `contextlib.suppress(ValueError)`; its test reset the private state. Replaced by one call, `logger.configure(handlers=[{"sink": sys.stderr, "level": level}], patcher=redact)`. Loguru sets the patcher before it adds the sink (`loguru/_logger.py`, `configure`, loguru 0.7.3, read). A second call still leaves one sink, so the function stays idempotent (plan, ADR-0091). Difference from the wording of T008: the function now removes every loguru sink, not only the default handler. No product code adds another sink: `grep -rn "logger.add(\|logger.configure(" backend/styrmin_backend python_sdk/src` finds only this call.
3. `cli/db.py`: `init` and `migrate` each wrapped `_migrate()` in their own `try`/`except`, and `_migrate()` took a message with a `{revision}` placeholder filled by `str.format`. Now `_migrate(success, failure)` handles the error and prints the outcome, and each command calls it in one line. `_print()` replaces six `console.print(..., markup=False, soft_wrap=True)` calls. One message changed: `styrmin db init` prints `Database initialized successfully. The database is at revision <revision>.` instead of `Database initialized successfully at revision <revision>.`, the same form as `styrmin db migrate`. No contract, document or test quotes the old line (grep).
4. `_upgrade()` read the connection back from `alembic_config.attributes`; it now receives the upgrade path from `_migrate()`.
5. `backend/tests/unit/test_helm_startup_migrations.py` had `test_rendered_chart_has_no_resource_limits` and a `_limits()` walker that repeated the canonical guard `backend/tests/unit/test_helm_resource_limits.py`, which `AGENTS.md` names and which scans `helm/styrmin/values.yaml` and every template. Deleted. The last bullet of T032 is covered by that guard.

Kept, with the reason:

6. The autouse fixture of `test_migrations_match_models.py` that removes the SQLite entry of `functions.now._compiler_dispatcher`. SQLAlchemy has no public API to remove one dialect's custom compiler: `sqlalchemy.ext.compiler.deregister()` removes the compilers of every dialect and cannot be undone (SQLAlchemy 2.0.48, read). Running the comparison in a subprocess would add a script, an environment and the import time of each case to undo one entry. `monkeypatch` puts the entry back after each test. If SQLAlchemy renames the attribute, the fixture does nothing and the SQLite case fails; it cannot pass by mistake. The fixture is needed in the full run, not only because of `cli/test_server.py`: `tests/functional/test_user_action_registration.py` and `tests/functional/test_workflow_execution.py` import `prefect.testing.utilities` too.
7. `_upgrade_path()` repeats the call of Alembic's private `_upgrade_revs()` through the public `iterate_revisions()`. Alembic calls `on_version_apply` only after a revision, never before it, so the failed revision can only be found as the first revision of the path that was not reported. If Alembic changed the order, the message would name the wrong revision; `test_migrate_database_rolls_back_everything_when_a_revision_fails` and `test_migrate_database_stops_a_revision_that_waits_for_a_table_lock` assert the name.
8. `RevisionFailedError(revision, cause, recorded_before)`: the three values are the parts of the message that `data-model.md` specifies. The constructor builds the message, as the two other errors do.
9. With `styrmin server start`, the state is logged twice (before uvicorn, then by the application start) and once more per process with `--workers N`. Research R1 makes each process read the state again under the lock, which lets several pods and processes start safely. Skipping the second read would need a flag passed from the command to the application start, a mode added for one log line. The second line is true when it is written: "the latest: nothing to apply", or the warning again for an unknown revision.
10. `backend/tests/unit/db/migration_states.py` (266 lines): each builder is used by a test, and the module holds what three test modules share: the states, `schema_snapshot()` and `script_copy()`. `test_migration_states.py` checks that each builder gives its state.
11. The subprocess helpers of `cli/test_server.py`, `cli/test_db.py` and `db/test_migrate_database.py`. They share only the filter of `os.environ` without `STYRMIN_`, and each changes it on purpose: `COLUMNS=80` to print as `kubectl exec` does; `PREFECT_*` removed and `PREFECT_HOME` set for a server; nothing more for the lock test. Their process handling differs: three processes released together; one process until it exits, with a timeout and `killpg`; one server until `/health` answers. A shared helper would need a parameter for each difference.
12. `markup=False, soft_wrap=True` stays in `cli/server.py`: one call. A shared output module for it would add a module without removing a line.
13. `migrate_database(script_location=...)` is used only by tests. `data-model.md` documents it as the parameter whose default is `MIGRATIONS_DIR`.
14. An Alembic `Config` is built in three places (`_get_alembic_config()` in `cli/db.py`, `_migrate()` in `db/migrate.py`, `_alembic_config()` in the test helpers), three lines each. The database layer cannot import the CLI, and the existing CLI tests patch `_get_alembic_config` by name.
15. Follow-up, not done: `_kubectl()` in `backend/tests/e2e/test_server_database_migrations.py` is a copy of `_kubectl()` in `backend/tests/e2e/test_server_telemetry.py`, and the `chart` fixture of `test_helm_startup_migrations.py` repeats the one of `test_helm_telemetry_values.py`. Moving them to a shared helper changes tests outside this change; the E2E one would also need an E2E run, which this task does not include.

### Tests after T056 and T057

Tests that the two tasks changed, or whose product code changed, at 2026-12-16T19:09:08Z to 2026-12-16T19:09:51Z:

```bash
cd backend && uv run pytest tests/unit/server/test_configure_logging.py "tests/unit/db/test_migrate_database.py::test_migrate_database_applies_the_revisions_after_the_one_it_records" "tests/unit/db/test_migrate_database.py::test_migrate_database_stops_a_revision_that_waits_for_a_table_lock" "tests/unit/db/test_migrate_database.py::test_migrate_database_rolls_back_everything_when_a_revision_fails" "tests/unit/db/test_migrate_database.py::test_migrate_database_changes_nothing_on_a_database_at_an_unknown_revision" "tests/unit/db/test_migration_states.py::test_script_copy_applies_its_extra_revision_after_the_head" tests/unit/test_helm_startup_migrations.py "tests/unit/cli/test_server.py::test_server_start_exits_when_a_revision_fails" tests/unit/cli/test_db.py -v -p no:cacheprovider
```

Every node reported `PASSED`; summary line: `57 passed in 39.18s`.

T054 again:

| Command | Time (UTC) | Exit code | Summary |
| --- | --- | --- | --- |
| `uv run invoke format lint` | 2026-12-16T19:00:11Z to 19:00:25Z | 0 | `1150 files left unchanged`; ruff and ty `All checks passed!`; rumdl `Success: No issues found in 70 files`; `284/284 .graphql files passed validation.` |
| `uv run invoke validate-graphql` | 2026-12-16T19:00:25Z to 19:00:27Z | 0 | `284/284 .graphql files passed validation.` |
| `uv run invoke test` | 2026-12-16T19:00:35Z to 19:08:59Z | 1 | `1 failed, 6304 passed, 3 skipped, 41 warnings in 477.58s (0:07:57)` |
| `cd frontend && pnpm test` | 2026-12-16T19:00:35Z to 19:00:57Z | 0 | `Test Files  109 passed (109)`, `Tests  1305 passed (1305)` |

The only backend failure is the one that also fails on the base commit: `tests/unit/services/telemetry/test_sender.py::test_send_report_returns_false_when_the_connection_is_refused - assert 7.7924222080037 < 2` (see "The telemetry test fails on the base commit too"). 6304 passed instead of 6305 because T057 deleted `test_rendered_chart_has_no_resource_limits` (finding 5).

## Quickstart (T058)

Task T058, steps 1 to 12 of [quickstart.md](quickstart.md). Steps 1 to 10 ran from 19:11Z; steps 11 and 12 (vCluster) ran later, from 20:13Z, after T056 and T057, and have their own set-up in their sections. All runs took place on 2026-12-16, on the uncommitted working tree over `fb31da23`. In this section, `<scratchpad>` is the session scratchpad directory. No file of the working tree changed: a SHA-256 of `git diff fb31da23` plus the untracked files other than this file was `742b2835e0637215068fe7960273850341a2064c` at 19:11:35Z and again at 19:26:32Z.

### Set-up and differences from the quickstart

- PostgreSQL: `docker run -d --rm --name styrmin641-qs-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=styrmin -p 55432:5432 postgres:16-alpine` at 19:16:34Z (PostgreSQL 16.16), with the environment variables of the quickstart's Prerequisites.
- Each server process also had `STYRMIN_TELEMETRY_ENABLED=false`, `STYRMIN_ADMIN_PASSWORD` and `PREFECT_API_URL=http://127.0.0.1:4299/api`.
- Prefect: a local Prefect API, `prefect server start --host 127.0.0.1 --port 4299`, Prefect 3.8.6 from the environment of `<repo>`, with `PREFECT_HOME` in the scratchpad, `PREFECT_SERVER_ANALYTICS_ENABLED=false` and `PREFECT_UI_ENABLED=false`. It ran from 19:16:47Z to 19:26:45Z. Every server of steps 2 to 9 used it.
- Port 8001 was taken by another program on this Mac (`mcp-grafa`, PID 708). The servers used ports 8021 to 8023 instead (8022 for the v0.2.6 server), each with `--host 127.0.0.1`.
- `psql` and `pg_dump` are not installed on the Mac. They ran in the container (`docker exec styrmin641-qs-pg …`).
- pg_dump 16.16 writes a random key on its `\restrict` and `\unrestrict` lines, so two dumps of the same schema differ on these two lines. The comparisons below leave these lines out (`grep -vE '^\\(un)?restrict '`). The first comparison of step 4 showed that these lines were the only difference.
- Each server ran with `<worktree>/.venv/bin/styrmin`, from a directory without `styrmin.toml`. The worktrees:
  - `<repo>`: steps 1, 2, 4, 7, 8 and 9 (step 8 needs no file change);
  - `<scratchpad>/qs-wt`, a git worktree of `HEAD` with `git diff fb31da23` applied and the untracked files copied: steps 3, 5 and 6, with the throwaway revisions or the files of PR #631. Its `git diff` was the same as the one of `<repo>`, and each untracked file was the same (`cmp`);
  - `<scratchpad>/v026-wt`, a git worktree of the tag `v0.2.6` (`653c41fe`): the v0.2.6 server of steps 3, 4 and 9, and the v0.2.6 compose run of step 10.
- Database built by v0.2.6: the real v0.2.6 server, `styrmin server start` from `<scratchpad>/v026-wt`, on the reset database until `/health` answered, then stopped with SIGTERM.
- Log times: loguru prints the local time (UTC+1) in the logs of processes on the Mac, and UTC in the logs of the compose containers. Times outside quoted logs are UTC.

### Step 1: automated tests

| Command | Time (UTC) | Exit code | Summary |
| --- | --- | --- | --- |
| `uv run invoke format lint` | 19:11:52Z to 19:12:06Z | 0 | `1150 files left unchanged`; ruff and ty `All checks passed!`; rumdl `No issues found in 70 files`; `284/284 .graphql files passed validation.` |
| The `pytest` command of step 1, with `-p no:cacheprovider` | 19:12:12Z to 19:14:06Z | 0 | `110 passed in 108.94s (0:01:48)` |
| `uv run invoke test` | 19:14:14Z to 19:23:09Z | 1 | `1 failed, 6304 passed, 3 skipped, 41 warnings in 512.62s (0:08:32)` |

- The 110 tests include 28 cases with a `postgresql` parameter and 25 with a `sqlite` parameter.
- The only failure is `FAILED tests/unit/services/telemetry/test_sender.py::test_send_report_returns_false_when_the_connection_is_refused - assert 7.794788625004003 < 2`. This test fails on the base commit too (see "The telemetry test fails on the base commit too").
- `uv run invoke test` ran at the same time as steps 2 to 8.

Result: PASS for every test of the change. Against the literal "Expected" (every test passes), there is one failure: the known failure of the base commit.

### Step 2: fresh install

The database had 0 tables. `styrmin db status` before the start printed no `Rev:` line. Commands:

```bash
styrmin server start --host 127.0.0.1 --port 8021 &
styrmin db status
curl -s http://127.0.0.1:8021/health
```

The server started at 19:17:03Z, and `/health` answered `{"status":"healthy"}` at 19:17:10Z. The log has 34 lines `Applied database revision …`, one per revision file (34 files in `versions/`), from `4586e6747b1d` to `859c9d31dc11`. Lines of the log (local time):

```text
20:17:04.012 | INFO     | styrmin_backend.db.migrate:_read_state_without_recorded_revision:265 - The database has no recorded revision and no Styrmin table
20:17:04.142 | INFO     | styrmin_backend.db.migrate:record:289 - Applied database revision 4586e6747b1d
…
20:17:04.356 | INFO     | styrmin_backend.db.migrate:record:289 - Applied database revision 859c9d31dc11
20:17:04.362 | INFO     | styrmin_backend.db.migrate:migrate_database:150 - The database is at revision 859c9d31dc11
20:17:06.718 | INFO     | styrmin_backend.db.migrate:_read_state:249 - The database is at revision 859c9d31dc11, the latest: nothing to apply
```

- `styrmin db status` at 19:17:14Z: `Rev: 859c9d31dc11 (head)`.
- The server stopped on SIGTERM at 19:17:21Z. The log has no `ERROR` or `Traceback` line, and contains neither the admin password nor `postgresql+asyncpg://`.

Result: PASS.

### Step 3: database built by v0.2.6, then the revision of PR #631

3.1, database built by v0.2.6:

- The database was reset (`DROP SCHEMA public CASCADE; CREATE SCHEMA public;`). The v0.2.6 server started at 19:17:27Z, and `/health` answered at 19:17:47Z.
- To exercise the data copy of the revision of PR #631, SQL added one row to each of `cluster`, `environment`, `deployment`, `applicationinstance` and `backup`, at 19:18:06Z. The backup is `55555555-5555-5555-5555-555555555555`, name `qs-backup-custom`, status `COMPLETED`.
- The v0.2.6 API listed it at 19:18:19Z: `backups: 1`, `55555555-5555-5555-5555-555555555555 name=qs-backup-custom status=completed`. The SDK script logs in as the admin and calls `list_backups(deployment_id=33333333-3333-3333-3333-333333333333)`. The v0.2.6 server was then stopped.
- With the new code, at 19:18:24Z: `styrmin db status` printed no `Rev:` line, the table `alembic_version` does not exist (`to_regclass` is empty), and `backup` has the index `ix_backup_instance_id` and no `description` column.

3.2, PR #631: `gh pr diff 631` (head `b66995c4`), keeping only the parts for `backend/styrmin_backend/db/migrations/versions/a2a102e37495_backup_description_and_deployment_scoped_name.py` and `backend/styrmin_backend/db/models.py`. `git apply` in `<scratchpad>/qs-wt` applied them with no change, at 19:18:29Z.

3.3 and 3.4: `styrmin server start --host 127.0.0.1 --port 8021` from `<scratchpad>/qs-wt` started at 19:18:34Z, and `/health` answered at 19:18:51Z. Log (local time):

```text
2026-12-16 20:18:38.382 | INFO     | styrmin_backend.db.migrate:_migrate:195 - The database has no recorded revision and has the index ix_backup_instance_id of v0.1.48: recording revision 859c9d31dc11 (v0.2.6)
2026-12-16 20:18:38.458 | INFO     | a2a102e37495_backup_description_and_deployment_scoped_name_py:_store_velero_names_and_restore_kept_values:189 - Stored velero_backup_name on 1 backup(s) created with a custom name
2026-12-16 20:18:38.464 | INFO     | styrmin_backend.db.migrate:record:289 - Applied database revision a2a102e37495
2026-12-16 20:18:38.470 | INFO     | styrmin_backend.db.migrate:migrate_database:150 - The database is at revision a2a102e37495
2026-12-16 20:18:47.699 | INFO     | styrmin_backend.db.migrate:_read_state:249 - The database is at revision a2a102e37495, the latest: nothing to apply
```

- `styrmin db status` at 19:18:58Z: `Rev: a2a102e37495 (head)`.
- `\d backup` shows `description | text`, `deployment_id | uuid | not null`, the index `"ix_backup_deployment_id_name" UNIQUE, btree (deployment_id, name)` and the foreign key `backup_deployment_id_fkey`.
- The backup row has `deployment_id` `33333333-3333-3333-3333-333333333333` and `metadata` `{"velero_backup_name": "qs-backup-custom"}`.
- The backup list through the GraphQL API (same script), at 19:18:59Z: `logged in as admin`, `backups: 1`, the same backup.
- PostgreSQL logged the statements of one more call, with `log_statement = 'all'` turned on at 19:19:11Z and turned off after it. The query of that call reads the new columns: `SELECT backup.id, backup.created_on, backup.updated_on, backup.name, backup.description, backup.status, … backup.instance_id, backup.deployment_id, …`.

3.5: `git apply -R` at 19:19:19Z. The `git diff` of `<scratchpad>/qs-wt` was again the same as the one of `<repo>`, and the bytecode file of the revision was deleted.

Difference from the wording of the quickstart: it expects "Running upgrade 859c9d31dc11 -> a2a102e37495", the line of Alembic's own logger. The server does not show Alembic's logger. Its line for the revision is `Applied database revision a2a102e37495`. The other expected lines are there, in other words.

Result: PASS.

### Step 4: database created before v0.1.48

- v0.2.6 database as in 3.1, with no added rows: the v0.2.6 server ran from 19:19:28Z to 19:19:40Z. Then `DROP INDEX ix_backup_instance_id;` at 19:19:40Z, then a schema dump and a data dump.
- `styrmin server start --host 127.0.0.1 --port 8021` ran from 19:19:42Z to 19:19:43Z, exit code 1:

```text
Starting Styrmin server on 127.0.0.1:8021
2026-12-16 20:19:43.483 | INFO     | styrmin_backend.db.utils:wait_for_engine:86 - Database is ready
The database has no recorded revision and was created before Styrmin v0.1.48. Nothing was changed. Either reinstall Styrmin with an empty database, or bring the schema to revision 859c9d31dc11 by hand and run `styrmin db stamp 859c9d31dc11`. See https://docs.styrmin.app/docs/installation/upgrade#database-created-before-v0148
```

- After it, at 19:19:49Z: `styrmin db status` printed no `Rev:` line, `alembic_version` does not exist, `ix_backup_instance_id` does not exist (count 0), and the schema dump and the data dump are the same as before, apart from the `\restrict` key.
- `uvicorn styrmin_backend.server.app:app --host 127.0.0.1 --port 8021`, from 19:19:50Z to 19:19:53Z: exit code 3, the same message in an `ERROR` line of `styrmin_backend.server.app:app_initialization:56`. The schema was the same at 19:20:01Z.

Result: PASS.

### Step 5: a revision that fails

- Database at the head: reset, then `styrmin db migrate` from `<repo>` at 19:20:10Z: `All migrations applied successfully. The database is at revision 859c9d31dc11.`
- Added in `<scratchpad>/qs-wt` only, at 19:20:11Z: revision `0f5a11ed0005` after `859c9d31dc11`. Its `upgrade()` adds `backup.qs_step5_probe`, then raises `RuntimeError("quickstart step 5 revision fails on purpose")`.
- `styrmin server start --host 127.0.0.1 --port 8021` ran from 19:20:12Z to 19:20:13Z, exit code 1:

```text
2026-12-16 20:20:13.475 | INFO     | styrmin_backend.db.migrate:_read_state:254 - The database is at revision 859c9d31dc11
Revision 0f5a11ed0005 failed: RuntimeError: quickstart step 5 revision fails on purpose; the database was left at 859c9d31dc11.
```

- After it, at 19:20:19Z: `styrmin db status` shows `Rev: 859c9d31dc11`, the column `qs_step5_probe` does not exist (count 0), and the schema is the same as before. `grep -E 'pw|postgresql\+asyncpg://'` on the log found nothing (exit code 1).
- `uvicorn styrmin_backend.server.app:app`, from 19:20:20Z to 19:20:23Z: exit code 3, `ERROR … Revision 0f5a11ed0005 failed: RuntimeError: quickstart step 5 revision fails on purpose; the database was left at 859c9d31dc11.`, then `uvicorn.error - Application startup failed. Exiting.` The same `grep` found nothing. The recorded revision, the column and the schema were unchanged.
- The revision was deleted from `<scratchpad>/qs-wt`.

Result: PASS.

### Step 6: several processes, lock timeout, workers

Three servers at once. Revision `05ee0e5e0006` after `859c9d31dc11` sleeps 5 seconds, then adds `cluster.qs_step6_probe`; it was in `<scratchpad>/qs-wt` only. The database was at `859c9d31dc11`. Three `styrmin server start` on ports 8021, 8022 and 8023 started at 19:20:31Z, and all three answered `/health` at 19:20:47Z. Lines of `db.migrate` (local time):

```text
=== 8021
20:20:31.879 | INFO     | …:_take_migration_lock:225 - another server process is applying database revisions; waiting
20:20:36.941 | INFO     | …:_read_state:249 - The database is at revision 05ee0e5e0006, the latest: nothing to apply
20:20:39.145 | INFO     | …:_take_migration_lock:225 - another server process is applying database revisions; waiting
20:20:39.189 | INFO     | …:_read_state:249 - The database is at revision 05ee0e5e0006, the latest: nothing to apply
=== 8022
(the same four lines, at 20:20:31.879, 20:20:36.960, 20:20:39.145 and 20:20:39.221)
=== 8023
20:20:31.896 | INFO     | …:_read_state:254 - The database is at revision 859c9d31dc11
20:20:36.917 | INFO     | …:record:289 - Applied database revision 05ee0e5e0006
20:20:36.927 | INFO     | …:migrate_database:150 - The database is at revision 05ee0e5e0006
20:20:39.162 | INFO     | …:_read_state:249 - The database is at revision 05ee0e5e0006, the latest: nothing to apply
```

`Applied database revision 05ee0e5e0006` appears once in the three logs. `styrmin db status` shows `Rev: 05ee0e5e0006 (head)`, the column exists, and no log has an `ERROR` or `Traceback` line.

Lock timeout. Revision `0c0c0c0c0007` after `05ee0e5e0006` adds `backup.qs_lock_probe`. From 19:21:00Z, a `psql` session that ran `BEGIN; SELECT count(*) AS rows_read FROM backup;` stayed `idle in transaction`, with an `AccessShareLock` on `backup`. `styrmin server start` ran from 19:21:07Z to 19:21:17Z, exit code 1, about 10 seconds after the state line:

```text
2026-12-16 20:21:07.757 | INFO     | styrmin_backend.db.migrate:_read_state:254 - The database is at revision 05ee0e5e0006
Revision 0c0c0c0c0007 failed: DBAPIError: (sqlalchemy.dialects.postgresql.asyncpg.Error) <class 'asyncpg.exceptions.LockNotAvailableError'>: canceling statement due to lock timeout
[SQL: ALTER TABLE backup ADD COLUMN qs_lock_probe TEXT]
(Background on this error at: https://sqlalche.me/e/20/dbapi); the database was left at 05ee0e5e0006.
```

- After it: `Rev: 05ee0e5e0006`, no `qs_lock_probe` column, and the schema is the same.
- `COMMIT` in the `psql` session at 19:21:26Z. The next start, at 19:21:27Z, logged `Applied database revision 0c0c0c0c0007` at 20:21:28.738 local time and answered `/health` at 19:21:38Z. After it: `Rev: 0c0c0c0c0007 (head)`, and the column exists.

Three workers. `styrmin db downgrade` brought the database back to `05ee0e5e0006` at 19:21:46Z. `styrmin server start --host 127.0.0.1 --port 8021 --workers 3` started at 19:21:47Z and answered `/health` at 19:21:57Z:

```text
20:21:48.291 | INFO     | …:record:289 - Applied database revision 0c0c0c0c0007
20:21:48.296 | INFO     | …:migrate_database:150 - The database is at revision 0c0c0c0c0007
INFO:     Started parent process [10814]
20:21:51.319 | INFO     | …:_take_migration_lock:225 - another server process is applying database revisions; waiting
20:21:51.319 | INFO     | …:_take_migration_lock:225 - another server process is applying database revisions; waiting
20:21:51.340 | INFO     | …:_read_state:249 - The database is at revision 0c0c0c0c0007, the latest: nothing to apply
(the same line at 20:21:51.366 and 20:21:51.397)
```

The log has one `Applied database revision` line. The parent process and its 4 child processes stopped on SIGTERM at 19:22:13Z. Both revisions were deleted, and the `git diff` of `<scratchpad>/qs-wt` was again the same as the one of `<repo>`.

Observation: during the application start, a process logs "another server process is applying database revisions; waiting" even when the process that holds the lock only reads the state and applies nothing (8021 and 8022 at 20:20:39.145, two workers at 20:21:51.319). The wait lasted about 50 ms each time.

Result: PASS.

### Step 7: automatic migration off

All starts and commands of this step ran with `STYRMIN_DB_MIGRATE_ON_START=false` and the code of `<repo>`.

Database one revision behind: reset, `styrmin db migrate`, then `styrmin db downgrade`, which gave `Rev: eac41bb71a65` at 19:22:23Z. `styrmin server start` ran from 19:22:24Z to 19:22:25Z, exit code 1:

```text
The database is at revision eac41bb71a65, and this version of Styrmin needs revision 859c9d31dc11. Automatic migration is off (STYRMIN_DB_MIGRATE_ON_START=false): run `styrmin db migrate`, then start the server again.
```

- After it: `Rev: eac41bb71a65`, and the schema is the same.
- `uvicorn …:app`, from 19:22:25Z to 19:22:28Z: exit code 3, the same message in an `ERROR` line, and the schema is the same.
- `styrmin db migrate`, with the setting still false, at 19:22:34Z, exit code 0: `Applied database revision 859c9d31dc11`, then `All migrations applied successfully. The database is at revision 859c9d31dc11.` After it: `Rev: 859c9d31dc11 (head)`.
- The next start, at 19:22:35Z, answered `/health` at 19:22:48Z and logged `The database is at revision 859c9d31dc11, the latest: nothing to apply` twice. It was stopped at 19:22:49Z.

Empty database, with 0 relations and 0 types in the schema `public`. `styrmin server start` ran from 19:22:55Z to 19:22:56Z, exit code 1:

```text
The database has no recorded revision, and this version of Styrmin needs revision 859c9d31dc11. Automatic migration is off (STYRMIN_DB_MIGRATE_ON_START=false): run `styrmin db migrate`, then start the server again.
```

After it: 0 relations and 0 types. `uvicorn …:app`, from 19:22:56Z to 19:22:59Z: exit code 3, the same message, and 0 relations after it.

Result: PASS.

### Step 8: unknown revision

The database was reset, `styrmin db migrate` brought it to the head, then `UPDATE alembic_version SET version_num = 'ffffffffffff';` (`UPDATE 1`).

| Setting | Start | `/health` answered | Stopped |
| --- | --- | --- | --- |
| On (`true`) | 19:23:07Z | 19:23:11Z | 19:23:12Z |
| Off (`false`) | 19:23:12Z | 19:23:18Z | 19:23:18Z |

Each log has this line twice, once from the step before uvicorn and once from the application start:

```text
20:23:07.983 | WARNING  | styrmin_backend.db.migrate:_read_state:242 - The database is at revision ffffffffffff, unknown to this version of Styrmin; a rollback of one release is supported; nothing applied
```

After each start, `select version_num from alembic_version` returned `ffffffffffff`, and the schema was the same.

Result: PASS.

### Step 9: `styrmin db stamp`

The database was reset, and the v0.2.6 server ran on it from 19:23:36Z to 19:23:41Z. After it, `alembic_version` did not exist. `styrmin db stamp`, at 19:23:41Z, exit code 1:

```text
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ Command "db stamp" parameter "--revision" requires an argument.              │
╰──────────────────────────────────────────────────────────────────────────────╯
```

- After it: `alembic_version` does not exist, and the schema is the same.
- `styrmin db stamp 859c9d31dc11`, at 19:23:46Z, exit code 0: `Stamping database at 859c9d31dc11...`, then `Database stamped at 859c9d31dc11.` After it, `styrmin db status` shows `Rev: 859c9d31dc11 (head)`. The only change to the schema is the table `alembic_version` and its primary key.
- `styrmin db stamp --help` starts with `Usage: styrmin db stamp REVISION [ARGS]` and `Record REVISION as the database's revision, without running migrations.`, and marks `REVISION` as `[required]`.

Result: PASS.

### Step 10: docker compose on SQLite

- Compose project `styrmin641qs`, Docker Compose v5.6.1. Only the service `server` and its dependencies `task-manager` and `task-manager-db` started (`docker compose -p styrmin641qs up -d --no-build server`), so the services `agent-operator` and `task-worker` did not start.
- `docker-compose.yml` and `docker/` are the same in `v0.2.6` and in the working tree (`git diff --stat v0.2.6` is empty).
- The service `server` mounts `./backend` on `/source/backend`, so it runs the code of the directory that compose runs from.

Runs:

- `docker compose -p styrmin641qs build server` from `<repo>`, from 19:24:08Z to 19:24:21Z, exit code 0: `registry.opsmill.io/opsmill/styrmin:latest Built`.
- New volume, from `<repo>`: up at 19:24:26Z, container healthy at 19:24:59Z. The log (UTC) has `19:24:52.229 | INFO | …:_read_state_without_recorded_revision:265 - The database has no recorded revision and no Styrmin table`, 34 lines `Applied database revision`, and `19:24:52.977 | INFO | …:migrate_database:150 - The database is at revision 859c9d31dc11`. `styrmin db status` in the container: `Current revision(s) for sqlite+aiosqlite:////source/data/styrmin.db:`, `Rev: 859c9d31dc11 (head)`. Then `down -v`.
- v0.2.6 run, from `<scratchpad>/v026-wt` with `STYRMIN_IMAGE_VER=0.2.6`, so with the image `registry.opsmill.io/opsmill/styrmin:0.2.6` and the mount `<scratchpad>/v026-wt/backend`: up at 19:25:13Z, healthy at 19:25:46Z. Its SQLite file has 29 tables, no `alembic_version`, and the index `ix_backup_instance_id`. Then `down`, which kept the volume `styrmin641qs_styrmin_db` (19:25:53Z).
- Same volume, from `<repo>`, with the image `latest` and the mount `<repo>/backend`: up at 19:25:58Z, healthy at 19:26:25Z. `styrmin db status` in the container: `Rev: 859c9d31dc11 (head)`. Then `down -v` at 19:26:32Z. Log (UTC):

```text
19:26:23.487 | INFO     | styrmin_backend.db.migrate:_migrate:195 - The database has no recorded revision and has the index ix_backup_instance_id of v0.1.48: recording revision 859c9d31dc11 (v0.2.6)
19:26:23.543 | INFO     | styrmin_backend.db.migrate:migrate_database:150 - The database is at revision 859c9d31dc11
```

Result: PASS.

### Clean-up after steps 1 to 10

- The Prefect API stopped on SIGTERM at 19:26:45Z (exit code 143).
- `docker rm -f styrmin641-qs-pg`, then `git worktree remove --force` of `<scratchpad>/qs-wt` and `<scratchpad>/v026-wt`, at 19:26:52Z.
- After it, at 19:26:52Z:
  - `docker ps -a` lists no container whose name contains `styrmin641`, and no `styrmin641qs` volume or network is left;
  - `git worktree list` lists neither worktree;
  - no process listens on ports 4299, 4200, 8000, 8021 to 8023 or 55432.

### Step 11: `helm upgrade` from v0.2.6 in a local vCluster

Steps 11 and 12 ran on the uncommitted working tree over `fb31da23`, after T056 and T057. The SHA-256 of the change was the same at the start and at the end of these runs (see "Latest runs, after T056 and T057 (T059)" in the E2E section). In this section, `<scratchpad>` is the session scratchpad directory.

#### Set-up and differences from the quickstart

- vCluster `styrmin641-qs`, created for this step with `vcluster create styrmin641-qs --driver=docker --connect=false`, from 20:13:42Z to 20:14:11Z (vCluster 0.37.1, Kubernetes v1.36.0, one node). Kubeconfig: `<scratchpad>/qs11/kubeconfig`, written by `vcluster connect styrmin641-qs --print --driver=docker`. Every `kubectl` and `helm` command of this step used it.
- Chart values: the values and options of the upgrade E2E test (`_helm_styrmin()` in `backend/tests/e2e/test_server_database_migrations.py`): `-n styrmin -f backend/tests/e2e/fixtures/styrmin-values.yaml --wait --timeout 10m`. The quickstart points to `docs/docs/installation/vcluster-local.md`. Its values, Traefik and Garage were not used: the E2E values need neither.
- Local image: `STYRMIN_IMAGE_VER=qs641-head docker compose build`, then `helm dependency update helm/agent` and `helm dependency update helm/styrmin`, from 20:18:03Z to 20:18:15Z, exit code 0 for each. These are the commands of `build_local_styrmin()`. The release selected the image with `--set image.tag=qs641-head --set styrmin-agent.image.tag=qs641-head`, the arguments of `local_image_tag_args()`.
  - The tag is `qs641-head`, not `latest`, because other work on this Mac also builds `latest`.
  - The build used the cache for every layer. In the image, `db/migrate.py`, `server/logging.py`, `cli/db.py`, `server/app.py` and `cli/server.py` have the same SHA-256 as in the working tree (`sha256sum` in `docker run`).
- Loading the image into the vCluster needed no command. The node of the vCluster pulled `qs641-head` and `qs641-slow`, which exist in no registry. Its containerd has a mirror at `https://127.0.0.1:8443` (`/etc/containerd/certs.d/_default/hosts.toml`), and the node container mounts the host's `/var/run/docker/containerd/containerd.sock` (`docker inspect`). That the mirror serves the images of the local Docker store is inferred from these two facts, not read in vCluster's code.
- Data: a cluster record, as in the upgrade E2E test, instead of the deployment of the quickstart. A deployment needs a loaded driver and the images of its application, and takes minutes to deploy.
- Client: a pod `qs11-client` in the namespace `styrmin`, with the image `curlimages/curl:8.17.0` (`sha256:935d9100e9ba842cdb060de42472c7ca90cfe9a7c96e4dacb55e79e560b3ff40`). It runs in the cluster, so that the stop of a server pod does not break it, as it would break a `kubectl port-forward`.
  - It logs in once as the admin, then sends `query ListClusters { clusters { id name } }` to `http://styrmin-server.styrmin.svc.cluster.local:8000/graphql` once a second, with a timeout of 5 seconds.
  - It prints one line per call: the end time of the call in UTC (curl's `%time{}`), the call number, `OK` or `FAIL`, curl's exit code, the HTTP status, the duration, and whether the answer lists the record.
  - A call is `OK` when curl exits with 0, the status is 200, and the answer has no `errors` and lists the record.
- Pod recorder: a script read the server pods every second and printed their state when it changed: name, image tag, IP, ready, restart count, deletion time.
- Database reads: `psql` as `postgres` in the pod `styrmin-postgresql-0`. The schema fingerprint is the number and an MD5 of the columns and of the indexes, and the number of tables. Sub-steps 11.1 to 11.5 read it from `information_schema.columns` and `pg_indexes`, sub-step 11.6 from `pg_catalog` (see 11.6).

#### 11.1: install of chart and image 0.2.6

- Command: `helm install styrmin oci://registry.opsmill.io/opsmill/chart/styrmin --version 0.2.6 -n styrmin -f backend/tests/e2e/fixtures/styrmin-values.yaml --create-namespace --set image.tag=0.2.6 --set styrmin-agent.image.tag=0.2.6 --wait --timeout 10m`, from 20:14:47Z to 20:16:06Z, exit code 0, release revision 1. The chart digest is `sha256:b9cd56abcb8cec2537e4f7b5ef7a7d9d3d06fa01754bb1fecf048d471afef0d7`.
- The server pod `styrmin-server-765bb4995f-f5zwl`, image `registry.opsmill.io/opsmill/styrmin:0.2.6`, restarted its container twice during the install. The E2E runs show the same with v0.2.6 (see "The server container restarts while the stack starts").
- Database at 20:17:26Z: 29 tables, no table `alembic_version`, the index `ix_backup_instance_id`, `columns=267`, `indexes=62`.

Result: PASS.

#### 11.2: data

`createCluster(name: "created-by-v0-2-6")` through the GraphQL API of v0.2.6, from a one-off pod with the client's image, logged in as the admin. Answer, at 20:17:01Z:

```text
{"data": {"createCluster": {"id": "a3503c06-9a94-4036-86d3-a0978ec85f1b", "name": "created-by-v0-2-6"}}}
```

Result: PASS, with a cluster record instead of a deployment.

#### 11.3: the client

The client started at 20:17:12Z and ran until the vCluster was deleted. Its first lines:

```text
START logged in, token length 43
2026-12-16T20:17:12.621403Z n=1 OK curl_rc=0 http=200 time=0.005522 gql=listed body={"data": {"clusters": [{"id": "a3503c06-9a94-4036-86d3-a0978ec85f1b", "name": "created-by-v0-2-6"}]}}
```

It made 936 calls, the last at 20:32:58Z: 929 `OK`, each listing the record, and 7 `FAIL`. The longest call took 0.035 s. The failed calls are in "Calls that failed during the rollouts" below.

#### 11.4: `helm upgrade` to the working tree

Command: `helm upgrade styrmin ./helm/styrmin -n styrmin -f backend/tests/e2e/fixtures/styrmin-values.yaml --set image.tag=qs641-head --set styrmin-agent.image.tag=qs641-head --wait --timeout 10m`, from 20:18:29Z to 20:19:01Z, exit code 0, release revision 2.

| Time (UTC) | Event |
| --- | --- |
| 20:18:29 | `helm upgrade` started |
| 20:18:49 | The container of the new pod `styrmin-server-7b4b67f9cf-pcdtm` (`qs641-head`) started |
| 20:18:51.558 | The new server recorded `859c9d31dc11` |
| 20:19:00.478 | The recorder saw the new pod Ready, with 0 restarts |
| 20:19:00 | Kubernetes started deleting the v0.2.6 pod (`deletionTimestamp` 20:19:30, the end of its 30-second grace period) |
| 20:19:00.862 | Client call 108 failed |
| 20:19:01.622 | The recorder saw the v0.2.6 pod stopped (phase `Succeeded`) |

The lines about revisions in the log of the new pod:

```text
2026-12-16 20:18:51.558 | INFO     | styrmin_backend.db.migrate:_migrate:195 - The database has no recorded revision and has the index ix_backup_instance_id of v0.1.48: recording revision 859c9d31dc11 (v0.2.6)
2026-12-16 20:18:51.614 | INFO     | styrmin_backend.db.migrate:migrate_database:150 - The database is at revision 859c9d31dc11
2026-12-16 20:18:55.934 | INFO     | styrmin_backend.db.migrate:_read_state:249 - The database is at revision 859c9d31dc11, the latest: nothing to apply
```

- The log has no `ERROR` or `Traceback` line.
- `kubectl exec styrmin-server-7b4b67f9cf-pcdtm -c styrmin-server -- styrmin db status`, at 20:19:37Z: `Rev: 859c9d31dc11 (head)`.
- The `styrmin-server` container has `restartCount` 0 and is ready.
- Database: `alembic_version` holds `859c9d31dc11`. The only change to the schema is the table `alembic_version`, its column `version_num` and its primary key `alembic_version_pkc`: 30 tables, 268 columns, 63 indexes.
- The record is listed: the call before the failed one was answered by v0.2.6, the call after it by the new server, and both list it.

  ```text
  2026-12-16T20:18:59.856187Z n=107 OK curl_rc=0 http=200 time=0.005469 gql=listed body={"data": {"clusters": [{"id": "a3503c06-9a94-4036-86d3-a0978ec85f1b", "name": "created-by-v0-2-6"}]}}
  2026-12-16T20:19:00.861508Z n=108 FAIL curl_rc=7 http=000 time=0.000841 gql=other body=
  2026-12-16T20:19:01.881466Z n=109 OK curl_rc=0 http=200 time=0.015705 gql=listed body={"data": {"clusters": [{"id": "a3503c06-9a94-4036-86d3-a0978ec85f1b", "name": "created-by-v0-2-6"}]}}
  ```

  curl's exit code 7 means that it could not connect to the server.

Result:

- PASS for the log line, `styrmin db status`, the restart count and the record.
- FAIL for the client: 1 call failed during the rollout. See "Calls that failed during the rollouts".

#### 11.5: `helm rollback` to v0.2.6, then `helm upgrade` again

Rollback: `helm rollback styrmin 1 -n styrmin --wait --timeout 10m`, from 20:19:52Z to 20:20:02Z, exit code 0, release revision 3 (`Rollback to 1`).

- The container of the new pod `styrmin-server-765bb4995f-m68st` (`0.2.6`) started at 20:19:54Z. The recorder saw it Ready at 20:20:02.475Z, with 0 restarts.
- Its log has `2026-12-16 20:20:00.288 | INFO     | styrmin_backend.db.utils:wait_for_database:80 - Database is ready`, no line about revisions (v0.2.6 does not read them), and no `ERROR` or `Traceback` line.
- At 20:20:34Z, `alembic_version` holds `859c9d31dc11`, and the schema fingerprint is the same as after 11.4.
- No client call failed. The stopping pod logged `Application shutdown complete` at 20:20:01.695Z. The v0.2.6 server lists the record:

  ```text
  2026-12-16T20:20:02.550711Z n=169 OK curl_rc=0 http=200 time=0.014089 gql=listed body={"data": {"clusters": [{"id": "a3503c06-9a94-4036-86d3-a0978ec85f1b", "name": "created-by-v0-2-6"}]}}
  ```

Result: PASS.

Upgrade again: the command of 11.4, from 20:20:48Z to 20:21:10Z, exit code 0, release revision 4.

- The container of the new pod `styrmin-server-7b4b67f9cf-xp72j` started at 20:20:59Z. The recorder saw it Ready at 20:21:10.935Z, with 0 restarts.
- Lines about revisions in its log:

  ```text
  2026-12-16 20:21:01.741 | INFO     | styrmin_backend.db.migrate:_read_state:249 - The database is at revision 859c9d31dc11, the latest: nothing to apply
  2026-12-16 20:21:05.873 | INFO     | styrmin_backend.db.migrate:_read_state:249 - The database is at revision 859c9d31dc11, the latest: nothing to apply
  ```

- `styrmin db status` in the pod: `Rev: 859c9d31dc11 (head)`. The schema fingerprint is the same as after 11.4.
- One client call failed, 0.43 s after the stopping v0.2.6 pod logged that it had shut down:

  ```text
  2026-12-16 20:21:10.865 | INFO     | styrmin_backend.server.app:shutdown:78 - Application shutdown complete
  2026-12-16T20:21:11.296978Z n=237 FAIL curl_rc=7 http=000 time=0.000850 gql=other body=
  ```

Result:

- PASS for the log line, `styrmin db status` and the restart count.
- FAIL for the client: 1 call failed.

#### Calls that failed during the rollouts

Each row is one rollout of the server Deployment in this step. "Deletion requested" is the `deletionTimestamp` of the stopping pod minus its 30-second grace period.

| Release revision or action | Stopping pod (image) | Deletion requested | Failed calls |
| --- | --- | --- | --- |
| 2: upgrade from 0.2.6 (11.4) | `…-f5zwl` (`0.2.6`) | 20:19:00 | 1, at 20:19:00.862 |
| 3: rollback to 1 (11.5) | `…-pcdtm` (`qs641-head`) | 20:20:01 | 0 |
| 4: upgrade (11.5) | `…-m68st` (`0.2.6`) | 20:21:10 | 1, at 20:21:11.297 |
| 5: rollback to 1 (control) | `…-xp72j` (`qs641-head`) | 20:22:11 | 1, at 20:22:11.966 |
| restart 1 (control) | `…-tvckp` (`0.2.6`) | 20:22:25 | 0 |
| restart 2 (control) | `…-sdvd9` (`0.2.6`) | 20:22:39 | 1, at 20:22:40.299 |
| restart 3 (control) | `…-jt999` (`0.2.6`) | 20:22:53 | 1, at 20:22:54.450 |
| restart 4 (control) | `…-6w565` (`0.2.6`) | 20:23:07 | 1, at 20:23:08.605 |
| 6: upgrade (before 11.6) | `…-78nqm` (`0.2.6`) | 20:24:03 | 0 |
| 7: upgrade to `qs641-slow` (11.6, first attempt) | `…-x7m45` (`qs641-head`) | 20:27:18 | 1, at 20:27:18.600 |
| 8: upgrade to `qs641-head` (11.6) | `…-db6rk` (`qs641-slow`) | 20:28:40 | 0 |
| 9: upgrade to `qs641-slow` (11.6) | `…-qf4n9` (`qs641-head`) | 20:31:18 | 0 |

- Each of the 7 failed calls has curl exit code 7, took about 1 ms, and came less than 1 second after the deletion of the stopping pod was requested. At that time, the new pod was already Ready.
- The 2 pods that were deleted with `kubectl delete pod` in 11.6 were never Ready and caused no failed call.
- No call took more than 0.035 s, including during the 60-second migrations of 11.6.

Control without this change. After revision 4, the release was rolled back to v0.2.6 (revision 5, from 20:22:03Z), and `kubectl rollout restart deployment/styrmin-server -n styrmin` ran 4 times, from 20:22:18Z to 20:23:07Z, each followed by `kubectl rollout status`. In these 4 restarts, the stopping pod and the new pod ran chart 0.2.6 and image 0.2.6, with no code of this change. 3 of the 4 restarts gave one failed call of the same kind, each 0.23 to 0.55 seconds after the stopping pod logged `Application shutdown complete` (`kubectl logs -f --timestamps` of the stopping pod):

| Restart | Stopping pod | `Application shutdown complete` | Failed call |
| --- | --- | --- | --- |
| 1 | `…-tvckp` | 20:22:26.010 | none |
| 2 | `…-sdvd9` | 20:22:40.066 | 20:22:40.299 |
| 3 | `…-jt999` | 20:22:54.098 | 20:22:54.450 |
| 4 | `…-6w565` | 20:23:08.057 | 20:23:08.605 |

What is known about the cause:

- The failed calls happen with v0.2.6 alone, so the migration at start does not cause them. They come from the rollout of the server Deployment.
- The server stops listening when it shuts down. The failed calls came 0.23 to 0.55 s after the stopping pod's `Application shutdown complete`, at a time when the Service still sent some new connections to that pod. This is inferred from these times. When kube-proxy removed the address of the stopping pod from the Service was not measured.
- Neither the chart of the working tree nor chart 0.2.6 gives the `styrmin-server` container a `preStop` hook or a delay before it stops: `grep -rn -E "preStop|lifecycle|terminationGracePeriod"` finds nothing in `helm/styrmin/templates/styrmin-server/` of either chart.
- The change does not touch the shutdown of the server: `git diff fb31da23` of `server/app.py` and `cli/server.py` has no line about shutdown, signals or the lifespan.

Against SC-002 and the "Expected" of step 11 ("the client recorded no error caused by the upgrade"), this is a defect. A client that calls the API once a second got one failed call in 7 of the 12 rollouts. It exists in v0.2.6 too. It is not fixed: this task changes no product code or chart.

#### 11.6: a pod stopped during a migration

Scratch worktree and image:

- `git worktree add --detach <scratchpad>/qs11-wt HEAD` (`HEAD` is `fb31da23`), then `git diff fb31da23 | git -C <scratchpad>/qs11-wt apply` and a copy of the untracked files. The `git diff fb31da23` and `git diff fb31da23 --stat` of the worktree are the same as those of `<repo>` (`35 files changed, 1001 insertions(+), 244 deletions(-)`), and each untracked file is the same (`cmp`).
- Added in the scratch worktree only: revision `5e7e0c0a0060` after `859c9d31dc11`, file `5e7e0c0a0060_qs11_slow_probe.py`. Its `upgrade()`:

  ```python
  op.add_column("backup", sa.Column("qs11_slow_probe", sa.Text(), nullable=True))
  logger.info("qs11 5e7e0c0a0060: added backup.qs11_slow_probe, sleeping 60 seconds")
  time.sleep(60)
  logger.info("qs11 5e7e0c0a0060: sleep done")
  ```

  The column is added first, so that a pod stopped during the sleep leaves a change that the database must roll back.
- `STYRMIN_IMAGE_VER=qs641-slow docker compose build`, then `helm dependency update` of `helm/agent` and `helm/styrmin`, in the scratch worktree, from 20:24:41Z to 20:25:06Z, exit code 0 for each. The image holds the revision, and `db/migrate.py` has the same SHA-256 as in `<repo>`.
- The upgrades of 11.6 use the chart of the scratch worktree, the same as `./helm/styrmin`, because the upgrade E2E session was running `helm dependency update` in `<repo>` at the same time. Command: `helm upgrade styrmin <scratchpad>/qs11-wt/helm/styrmin -n styrmin -f <scratchpad>/qs11-wt/backend/tests/e2e/fixtures/styrmin-values.yaml --set image.tag=qs641-slow --set styrmin-agent.image.tag=qs641-slow --wait --timeout 10m`.

First attempt, not valid (revision 7, from 20:25:51Z). The pod was deleted after the migration had finished, because my script was slow:

- The new pod `styrmin-server-75459dcddc-5bzsz` logged the `ALTER` line at 20:26:05.532.
- The script's snapshot of the schema, which read `information_schema.columns` and `pg_indexes`, waited about 55 seconds.
- The pod logged `Applied database revision 5e7e0c0a0060` at 20:27:05.535. The script deleted it at 20:27:07.806Z.
- Why the snapshot waited: the same query, run during the second attempt with `lock_timeout = 2s`, failed with `ERROR:  canceling statement due to lock timeout`, while the migration held an `AccessExclusiveLock` on `backup`. These two views call functions that open each table (`pg_get_expr`, `pg_get_indexdef`); that this is the lock they waited for is inferred.
- Afterwards: the database was brought back to `859c9d31dc11` with `styrmin db downgrade 859c9d31dc11` in the server pod (20:28:03Z, `Migration rolled back successfully.`, no column `qs11_slow_probe`). The release went back to `qs641-head` (revision 8, 20:28:19Z to 20:28:41Z), whose server logged `The database is at revision 859c9d31dc11, the latest: nothing to apply`.

Second attempt (revision 9, from 20:29:15.957Z). Snapshots read `pg_attribute`, `pg_class`, `pg_index`, `pg_locks` and `pg_stat_activity`, with `lock_timeout = 2s`:

| Time (UTC) | Event |
| --- | --- |
| 20:29:14.694 | Snapshot before: `alembic_version` `859c9d31dc11`, column count 0, `columns=268 md5=a034f3cdb5acaf8f5fc421701c310db3`, `indexes=63 md5=bd05b8ca4761b948c38572dad48210cb`, `tables=30`, no advisory lock |
| 20:29:15.957 | `helm upgrade` to `qs641-slow` started |
| 20:29:25 | The container of the new pod `styrmin-server-75459dcddc-w9cnq` (IP 10.244.0.51) started |
| 20:29:27.623 | Its transaction started (`xact_start`) |
| 20:29:27.663 | It logged the `ALTER` line |
| 20:29:31.025 | Snapshot during the migration: `alembic_version` `859c9d31dc11`, column count 0, the same fingerprint; the advisory lock and an `AccessExclusiveLock` on `backup` held by 10.244.0.51, `idle in transaction` |
| 20:29:37.690 | `kubectl delete pod styrmin-server-75459dcddc-w9cnq --wait=false`, 10.03 s after the `ALTER` line |
| 20:29:38 | The container of the replacement pod `styrmin-server-75459dcddc-dvrm9` (IP 10.244.0.53) started |
| 20:29:39.853 | The replacement logged `another server process is applying database revisions; waiting` |
| 20:30:07 | The deleted pod's container ended: `exitCode` 137, `reason` `Error`, 30 s after the deletion, the end of the grace period |
| 20:30:07.795 | The replacement logged `The database is at revision 859c9d31dc11` |
| 20:30:09.579 | Snapshot after the deleted pod was gone: `alembic_version` `859c9d31dc11`, column count 0, the same fingerprint as before; the advisory lock held by 10.244.0.53 |
| 20:31:07.821 | The replacement logged `Applied database revision 5e7e0c0a0060` |
| 20:31:19.050 | `helm upgrade` ended, exit code 0 |
| 20:31:19.086 | Snapshot after: `alembic_version` `5e7e0c0a0060`, column count 1, `columns=269 md5=e37794c0e728aeb250ef67f28a3185c3`, the same indexes and tables, no advisory lock |

- The log of the deleted pod ends with the `ALTER` line (`kubectl logs -f --timestamps`, until the container ended). It has no `sleep done` and no `Applied database revision` line:

  ```text
  2026-12-16 20:29:27.645 | INFO     | styrmin_backend.db.migrate:_read_state:254 - The database is at revision 859c9d31dc11
  2026-12-16 20:29:27.663 | INFO     | 5e7e0c0a0060_qs11_slow_probe_py:upgrade:24 - qs11 5e7e0c0a0060: added backup.qs11_slow_probe, sleeping 60 seconds
  ```

- Lines about revisions in the log of the replacement pod:

  ```text
  2026-12-16 20:29:39.853 | INFO     | styrmin_backend.db.migrate:_take_migration_lock:225 - another server process is applying database revisions; waiting
  2026-12-16 20:30:07.795 | INFO     | styrmin_backend.db.migrate:_read_state:254 - The database is at revision 859c9d31dc11
  2026-12-16 20:30:07.819 | INFO     | 5e7e0c0a0060_qs11_slow_probe_py:upgrade:24 - qs11 5e7e0c0a0060: added backup.qs11_slow_probe, sleeping 60 seconds
  2026-12-16 20:31:07.819 | INFO     | 5e7e0c0a0060_qs11_slow_probe_py:upgrade:26 - qs11 5e7e0c0a0060: sleep done
  2026-12-16 20:31:07.821 | INFO     | styrmin_backend.db.migrate:record:289 - Applied database revision 5e7e0c0a0060
  2026-12-16 20:31:07.826 | INFO     | styrmin_backend.db.migrate:migrate_database:150 - The database is at revision 5e7e0c0a0060
  2026-12-16 20:31:11.974 | INFO     | styrmin_backend.db.migrate:_read_state:249 - The database is at revision 5e7e0c0a0060, the latest: nothing to apply
  ```

- The replacement pod: `restartCount` 0, ready, no `ERROR` or `Traceback` line. `styrmin db status` in it: `Rev: 5e7e0c0a0060 (head)`.
- The replacement read `859c9d31dc11` after the deleted pod's connection ended, and its own `ALTER TABLE backup ADD COLUMN qs11_slow_probe` succeeded. If the deleted pod's column had been kept, that statement would have failed because the column already existed.
- The client: no failed call from 20:29:15Z to 20:31:20Z, and no call longer than 0.035 s while the migrations held the lock on `backup` (the client reads `cluster`).

Observation: SIGTERM did not stop the deleted pod during its migration. Its container ran until the end of the 30-second grace period and ended with exit code 137 (SIGKILL), and the replacement waited for the lock until then.

- PID 1 of the server container is `/source/.venv/bin/python /source/.venv/bin/styrmin server start` (`/proc/1/cmdline`).
- In the running replacement server, `SigCgt` of PID 1 is `0000000108004002`, which includes SIGTERM. That uvicorn installed this handler is inferred.
- That no SIGTERM handler is installed before uvicorn starts, and that Linux ignores a SIGTERM that PID 1 does not handle, is inferred, not read during the migration.
- With a grace period longer than the rest of a migration, the stopped pod would finish and commit the migration; this was not tested.

Result: PASS. While no pod had finished the revision, the recorded revision and the schema were unchanged; the next pod applied it.

#### Clean-up after step 11

- The pod recorder and the last `kubectl logs -f` process of this step were stopped with `kill` of their process IDs before 20:33:00Z. The other `kubectl logs -f` processes had ended with their pods. The client pod was deleted with the vCluster.
- `vcluster delete styrmin641-qs --driver=docker`, from 20:33:00Z to 20:33:07Z: `Successfully deleted virtual cluster styrmin641-qs`. It removed the context of the vCluster from `<scratchpad>/qs11/kubeconfig`. `~/.kube/config` was last changed at 2026-12-16T15:30:08Z, before these runs.
- `git worktree remove --force <scratchpad>/qs11-wt` (exit code 0), then `git worktree prune`. Whether `prune` removed the record of a worktree other than this one, whose folder no longer existed, is not known.
- `docker rmi` of `registry.opsmill.io/opsmill/styrmin:qs641-slow` and `registry.opsmill.io/opsmill/styrmin:qs641-head`.
- At 20:33:40Z:
  - `vcluster list --driver=docker` lists no vCluster;
  - `docker ps -a`, `docker volume ls` and `docker network ls` list nothing named after `styrmin641` or the two pytest vClusters;
  - no `pytest`, `sleep 365d`, recorder or `kubectl logs -f` process is left;
  - `git worktree list` does not list `qs11-wt`.

Result of step 11:

- PASS for the stamp line, `styrmin db status`, the restart counts, the record, the rollback, the second upgrade, and the pod stopped during a migration.
- FAIL for the client item ("no error caused by the upgrade"): one failed call in 7 of the 12 rollouts. These failures also happen with v0.2.6 alone; see "Calls that failed during the rollouts".

### Step 12: E2E

Both tests ran again after T056 and T057, each in its own pytest session and vCluster, and both passed. The five items of Constitution §V for each test are in "Latest runs, after T056 and T057 (T059)" in the E2E section.

Differences from the quickstart's commands:

- `sleep 365d` instead of `sleep infinity`, which the `sleep` of macOS rejects;
- the logs are in `<scratchpad>/e2e/`, not in `/tmp`.

Result: PASS.

## Code review fixes

Fixes for the findings of the code review of `44ed82d8`, on the uncommitted working tree over `44ed82d8`, on 2026-12-17. Times are UTC; the logs of Styrmin and of the vCluster CLI print local time, UTC+1. `<scratchpad>` is the session scratchpad directory. The 10 test files of the change, called "the new test files" below:

- `backend/tests/unit/cli/test_config.py`, `backend/tests/unit/cli/test_db.py`, `backend/tests/unit/cli/test_server.py`;
- `backend/tests/unit/db/test_migrate_database.py`, `test_migration_states.py`, `test_migrations_match_models.py`, `test_v0_2_6_baseline.py`;
- `backend/tests/unit/server/test_configure_logging.py`, `backend/tests/unit/services/telemetry/test_server_startup.py`, `backend/tests/unit/test_helm_startup_migrations.py`.

Before any change, `uv run pytest -p no:cacheprovider --durations=40 -q <the new test files>` ran from 07:03:01Z to 07:04:36Z: `143 passed in 91.40s (0:01:31)`. The slowest test was `test_migrate_database_stops_a_revision_that_waits_for_a_table_lock[postgresql]`, 10.82 s.

The red runs below ran the new tests against the code before the fix:

- Run A, 07:10:08Z to 07:10:23Z: the new and changed tests of `test_migrate_database.py`, `test_server_startup.py`, `test_server.py` and `test_db.py`, with `StampFailedError` imported as `DatabaseMigrationError` for this run only, because the class did not exist yet. Result: `17 failed, 19 errors`. The 19 errors are the tests that patch `log_startup_message`, which did not exist yet.
- Run B, 07:10:34Z to 07:10:41Z: the same `test_server.py` tests with that patch made with `create=True`, for this run only. Result: `3 failed`.

### 1. Secret in the error of a failed statement

- Change: `migrate_database()` creates its engine with `hide_parameters=True` (`backend/styrmin_backend/db/migrate.py`).
- Test: `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_hides_the_parameters_of_a_failed_statement[postgresql]` and `[sqlite]`. A copy of the script directory gets a data revision that reads `backupstoragelocation.secret_access_key` from a row the test adds, and binds it in an `UPDATE` that fails on a column that does not exist. The test checks that the value is neither in the error, its cause and their tracebacks (`traceback.format_exception`, what uvicorn logs when the application start fails), nor in the captured log.
- Red: in run A, both variants failed. A first version of the test wrote the value into the revision's source, which a traceback prints; the test now reads it from the database. Against `migrate.py` without `hide_parameters=True`, at 07:14:15Z, both variants of this version failed: `'secret-access-key-...he-storage-location' is contained here`.
- Not covered: the error text of the driver and of the database can still quote a value. Checked on PostgreSQL 16.16 with `hide_parameters=True`: asyncpg raised `invalid input for query argument $1: 'MARKER-VALUE'`, and PostgreSQL `invalid input syntax for type integer: "MARKER-VALUE"`. The migrations guide says so. The engine of `migrations/env.py`, which `styrmin db downgrade`, `status` and `stamp` use, is unchanged.

### 2. A failure to record `859c9d31dc11`

- Change: `_record_v0_2_6()` turns an exception of `command.stamp()` into `StampFailedError`, a subclass of `RevisionFailedError` whose message starts with `Recording revision 859c9d31dc11 (v0.2.6) failed`. The transaction rolls back as for a failed revision.
- Test: `test_migrate_database.py::test_migrate_database_rolls_back_when_recording_v0_2_6_fails[postgresql]`, with a new role that has no CREATE privilege on the schema `public`, and `[sqlite]`, with the file opened with `mode=ro`. It checks the class, the revision, the start and the end of the message, and that the schema is unchanged.
- Red, run A: the raw `asyncpg.exceptions.InsufficientPrivilegeError: permission denied for schema public` and `sqlite3.OperationalError: attempt to write a readonly database`.
- By hand, 07:24:40Z: `styrmin server start` on a v0.2.6 SQLite database opened read-only. Exit code 1, 13 lines of output, no `Traceback`. The message starts with `Recording revision 859c9d31dc11 (v0.2.6) failed: OperationalError: (sqlite3.OperationalError) attempt to write a readonly database` and ends with ``the database was left with no recorded revision. Fix the cause of the error, then restart the server or run `styrmin db migrate`, or go back to the previous release with `helm rollback`. During a `helm upgrade`, the pod of the previous release keeps serving requests.``

### 3. Telemetry line before the database wait

- Change: `log_startup_message()` in `backend/styrmin_backend/services/telemetry/state.py` logs the line once per process. `styrmin server start` calls it after `configure_logging()` and before `migrate_database()`, which waits for the database. The application start calls it before `wait_for_database()`, as before; in a process where `styrmin server start` logged it, the call logs nothing. The comment in `server/app.py` says so.
- Tests:
  - `test_server_startup.py::test_telemetry_line_comes_before_the_database_wait_and_the_id_after_the_schema` (adjusted) and `::test_app_start_does_not_log_the_telemetry_line_that_its_process_logged` (new);
  - `test_server.py::test_server_start_logs_the_telemetry_line_then_migrates_before_uvicorn_starts` (renamed from `test_server_start_migrates_the_database_before_uvicorn_starts`; the order is now logging, telemetry line, migration, uvicorn);
  - `test_server.py::test_server_start_exits_when_a_revision_fails[uvicorn_one_process]` and `[styrmin_server_start_two_workers]`: one telemetry line in the output, before the error;
  - `test_server.py::test_server_start_migrates_then_serves_requests_in_one_process`: one telemetry line in the log of a server that served requests.
- Red, run B: `test_server_start_logs_the_telemetry_line_then_migrates_before_uvicorn_starts` failed: no telemetry event before the migration. The two `test_server_start_exits_when_a_revision_fails` variants failed first on the message of finding 7.
- By hand, `styrmin server start` with the database down (`STYRMIN_DB_URL` pointing at port 1 of 127.0.0.1):
  - before the fix, 07:10:50Z to 07:11:00Z: no `Telemetry is` line;
  - after the fix, 07:25:07Z to 07:25:17Z: one line, logged at 07:25:08.086Z, before `Database not ready (attempt 1/10)` at 07:25:08.101Z.
  - Both runs end with `ConnectionError: Database not available after 10 retries` and its traceback (145 lines of output after the fix). This was not a finding and is not changed.
- By hand, `styrmin server start --workers 2`, 07:24:16Z to 07:24:30Z, with Prefect unreachable on purpose, stopped after 12 seconds: 5 `Telemetry is off` lines. The command logged one, then each of the 2 worker processes logged one, and each worker that uvicorn started again after it failed on Prefect logged one.
- E2E: `test_server_sends_daily_report`, which requires exactly one telemetry line in the server log, passed (below).

### 4. Time of the unit tests

- `test_migrate_database_stops_a_revision_that_waits_for_a_table_lock` sets `MIGRATION_LOCK_TIMEOUT` to `500ms` with `monkeypatch`, as the test with three processes does; the function reads it at call time. 10.82 s before, 1.58 s after.
- `prefect_api_url` in `test_server.py` is module-scoped: the two tests that start a server share one Prefect test server. Before, its set-up took 5.96 s and 4.33 s; after, 5.44 s once.
- Kept: the 2-second sleep of `SLOW_REVISION_SOURCE`. It holds the migration lock while the two other processes of `test_migrate_database_applies_a_revision_once_when_three_processes_start_together` find it taken.
- The new test files, after all fixes: `uv run pytest -p no:cacheprovider --durations=25 -q -rf <the new test files>`, 07:28:48Z to 07:30:12Z, exit code 0: `148 passed in 79.98s (0:01:19)`, against `143 passed in 91.40s` before. The 5 added tests are the two variants of finding 1, the two of finding 2, and `test_app_start_does_not_log_the_telemetry_line_that_its_process_logged`.

### 5. Rules for revisions

- `docs/docs/installation/upgrade.md` ("Roll back with `helm rollback`") and `dev/guides/database-migrations.md` ("Rules for revisions") now say: a new column that cannot be empty has a server default; a revision does not use a value that a revision adds to a PostgreSQL enum type; a person who skips releases gets the revisions of several releases at one start, and the rollback of one release is what is supported.
- Checked on `postgres:16-alpine` (PostgreSQL 16.16), 07:31:06Z to 07:31:09Z:
  - `ALTER TYPE state ADD VALUE 'b'` then `INSERT ... ('b')` in one transaction: `ERROR:  unsafe use of new value "b" of enum type state`; after a commit, the insert of a new value succeeds;
  - `ADD COLUMN ... NOT NULL` without a default on a table with a row: `contains null values`; an `INSERT` that does not set a `NOT NULL` column without a default: `violates not-null constraint`.

### 6. Upgrade with the automatic migration off

- `upgrade.md` ("Turn the automatic migration off") gives the order: `styrmin db migrate` with the new image and a user that can change the schema, then `helm upgrade`; and a pod that runs the command once, made with `kubectl run`, with the chart's ConfigMap `styrmin-config` and a Secret for the user.
- Checked in the vCluster of the first E2E session below (`pytest-d469508c-395f-459a-b986-5b5873ac34c2`), by `<scratchpad>/scripts/try_db_migrate_pod.sh`, once the server Deployment was ready. The `kubectl run` ran from 07:21:43Z to 07:21:47Z, exit code 0, and printed `All migrations applied successfully. The database is at revision 859c9d31dc11.`, then `pod "styrmin-db-migrate" deleted from styrmin namespace`. Differences from the page: `STYRMIN_VERSION=latest`, and `"imagePullPolicy": "IfNotPresent"` added, because `kubectl run` pulls an image tagged `latest` from the registry and the session's image is local. The Secret held the user of `styrmin-secrets`, which is the server's own user in the E2E install; a separate user with more rights was not checked.

### 7. What to do after a failed revision

- `RevisionFailedError` (and so `StampFailedError`) ends with: ``Fix the cause of the error, then restart the server or run `styrmin db migrate`, or go back to the previous release with `helm rollback`. During a `helm upgrade`, the pod of the previous release keeps serving requests.`` `upgrade.md` ("When a database change fails") has the matching paragraph.
- Tests that check the whole message: `test_migrate_database.py::test_migrate_database_rolls_back_everything_when_a_revision_fails` (4 variants), `test_server.py::test_server_start_exits_when_a_revision_fails` (2 variants), and the test of finding 2. Red: in run A, the 4 variants failed on the message.

### 8. Warning on an unknown revision

- The warning now ends with ``To bring the schema back to this version, run `styrmin db downgrade <head>` with the image of the newer release``, where `<head>` is the head of the running code.
- Tests: `test_migrate_database.py::test_migrate_database_changes_nothing_on_a_database_at_an_unknown_revision` (8 variants, whole warning), `test_db.py::test_db_migrate_changes_nothing_on_a_database_at_an_unknown_revision`, `test_server.py::test_server_start_serves_requests_on_a_database_at_an_unknown_revision`. Red: in run A, the 8 variants and the `test_db.py` test failed. `contracts/server-start.md` quotes the new line.

### 9. Installs created before v0.1.48

- `docs/docs/beta-status.md` and the start of `upgrade.md` now say that `helm upgrade` alone applies to an install created on v0.1.48 or later. `upgrade.md` has a new part, "Find what your schema lacks".
- Checked on this machine, from 07:19:38Z:
  - `registry.opsmill.io/opsmill/styrmin:0.2.6` (`linux/arm64`), `styrmin db migrate` with `STYRMIN_DB_NAME=styrmin_reference` on an empty database of `postgres:16-alpine`: `All migrations applied successfully.`; `alembic_version` holds `859c9d31dc11`;
  - `pg_dump --schema-only` of the reference, compared with `diff` to a database in the state `before_v0_1_48` of `backend/tests/unit/db/migration_states.py`: the differences are the table `alembic_version` and its primary key, the index `ix_backup_instance_id`, and the `\restrict` and `\unrestrict` lines;
  - compared to a database built by `SQLModel.metadata.create_all` with the models of the working tree, which are those of v0.2.6 (`git diff v0.2.6 -- backend/styrmin_backend/db/models.py` is empty): 189 differing lines, all from the order of columns, `DEFAULT CURRENT_TIMESTAMP` against `DEFAULT now()`, the order of the values of `deploymentstate`, the names of the foreign keys on `backup.environment_backup_id` and `restore.environment_restore_id`, `alembic_version`, and the `\restrict` lines.
- Not checked: the in-cluster variant of step 2, which relies on an `env` entry taking precedence over the same key from `envFrom` (Kubernetes API reference), and a real database created before v0.1.48.

### 10. Install pages

- `docs/docs/installation/digitalocean.md`: `--version "$STYRMIN_VERSION"` instead of `--version 0.1.24`, and `--timeout 15m` instead of `5m`, with one sentence on the 600 seconds of the startup probe.
- `docs/docs/installation/vcluster-local.md`: `--timeout 15m` instead of `10m`.

### 11. Changelog

- `docs/docs/changelog.md`, "Unreleased": the entry "The server applies the database revisions when it starts", with "What's new" and "Migration", and the breaking change of `styrmin db stamp`.
- Checked, 07:31:12Z: `styrmin db stamp` without a revision prints `Command "db stamp" parameter "--revision" requires an argument.` and exits with code 1.

### Minor findings

- `dev/adr/0091-server-applies-migrations-at-start.md`: the `helm rollback` to v0.2.6 moved from "Not verified" to a sentence that points to step 11.5 of this file. The ADR also describes `log_startup_message()`, `StampFailedError`, `hide_parameters=True` and the new warning.
- `backend/tests/unit/server/test_configure_logging.py`: after each test, the fixture `restore_loguru` gives loguru the state it has at import: one stderr sink, and a patcher that changes nothing. Loguru has no public way to read the sinks and the patcher, and `configure(patcher=None)` keeps the current patcher.

### Environment problem during the E2E runs

The first E2E session, started at 07:17:21Z, stopped before any test: `vcluster create` failed with `exec /usr/bin/nsenter: exec format error`. On this machine, `alpine:latest` held only its `linux/amd64` variant (`ADD alpine-minirootfs-3.25.1-x86_64.tar.gz`), and vCluster runs `alpine` for its network check. `docker pull alpine:latest` at 07:19:08Z added the `linux/arm64` variant; the index digest stayed `sha256:deacde40308b…`, and `docker run --rm alpine:latest uname -m` printed `aarch64`. The network `vcluster.pytest-87caf4dc-9a8f-420e-a84e-5d4b2c5465a5` that the failed creation left was removed with `docker network rm`.

### Checks after the fixes

- No Python file changed between 07:17:07Z, before both E2E sessions, and 07:38:24Z. At that time, only the docstring of the fixture `prefect_api_url` in `test_server.py` changed, after all the runs below.
- The new and changed tests, `uv run pytest -p no:cacheprovider -v -rf <node ids>`, 07:37:06Z to 07:37:47Z: `29 passed in 37.82s`. Each of these prints `PASSED`:
  - `test_migrate_database.py`: `test_migrate_database_hides_the_parameters_of_a_failed_statement` (2), `test_migrate_database_rolls_back_when_recording_v0_2_6_fails` (2), `test_migrate_database_rolls_back_everything_when_a_revision_fails` (4), `test_migrate_database_changes_nothing_on_a_database_at_an_unknown_revision` (8), `test_migrate_database_stops_a_revision_that_waits_for_a_table_lock[postgresql]`;
  - `test_server_startup.py`: all 4 tests;
  - `test_configure_logging.py`: both tests;
  - `test_server.py`: `test_server_start_logs_the_telemetry_line_then_migrates_before_uvicorn_starts`, `test_server_start_migrates_then_serves_requests_in_one_process`, `test_server_start_serves_requests_on_a_database_at_an_unknown_revision`, `test_server_start_exits_when_a_revision_fails` (2);
  - `test_db.py`: `test_db_migrate_changes_nothing_on_a_database_at_an_unknown_revision`.
- `uv run invoke test`, 07:30:19Z to 07:36:45Z: `1 failed, 6309 passed, 3 skipped, 41 warnings in 367.77s (0:06:07)`. The failure is `tests/unit/services/telemetry/test_sender.py::test_send_report_returns_false_when_the_connection_is_refused` (`assert 7.792871292011114 < 2`). Neither the change nor these fixes touch `services/telemetry/sender.py` or its test: `git diff --name-only origin/develop` lists neither. Whether it fails on `origin/develop` on this machine was not checked.
- `uv run invoke format lint`, 07:37:51Z to 07:38:01Z, exit code 0: `1150 files left unchanged`, ruff and ty `All checks passed!`, rumdl `No issues found in 70 files`, `284/284 .graphql files passed validation.`
- `uv run rumdl check --no-exclude` on the 9 changed Markdown files: `Success: No issues found in 9 files`.
- `cd docs && pnpm build`, 07:24:53Z to 07:24:58Z, exit code 0, `[SUCCESS] Generated static files in "build".` with `onBrokenLinks: 'throw'`. In `docs/build/docs/installation/upgrade/index.html`, each of the anchors `find-what-your-schema-lacks`, `roll-back-with-helm-rollback`, `turn-the-automatic-migration-off` and `run-the-upgrade` exists once.

### E2E runs after the fixes

Server log, one session for both tests, Constitution §V:

- (a) Node IDs: `backend/tests/e2e/test_server_telemetry.py::test_server_sends_daily_report[api-chromium]` and `backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[api-chromium]`. The `[ui-chromium]` variants are skipped by their `api_only` markers.
- (b) Command, from the repository root:

  ```bash
  sleep 365d | uv run pytest "backend/tests/e2e/test_server_telemetry.py" "backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision" -v -s --pdb 2>&1 | tee <scratchpad>/e2e/e2e-review-ci.log
  ```

- (c) Time: the session started at 07:19:18Z. pytest printed both `PASSED` lines before 07:22:44Z, the time at which the vCluster teardown started on the next line (`08:22:44` local time). The session took 207.67 s.
- (d) Cluster: vCluster `pytest-d469508c-395f-459a-b986-5b5873ac34c2`, created and deleted by the session fixture. Kubeconfig: `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-172/vcluster0/kubeconfig`.
- (e) Output, without the fixture output that `-s` prints between the first node ID and its `PASSED`:

  ```text
  backend/tests/e2e/test_server_telemetry.py::test_server_sends_daily_report[api-chromium]
  PASSED
  backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[api-chromium] PASSED
  backend/tests/e2e/test_server_telemetry.py::test_server_sends_daily_report[ui-chromium] SKIPPED
  backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[ui-chromium] SKIPPED
  ============= 2 passed, 2 skipped, 6 warnings in 207.67s (0:03:27) =============
  ```

`helm upgrade` from v0.2.6, in its own session, Constitution §V:

- (a) Node ID: `backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions`. The test is not parametrised.
- (b) Command, from the repository root:

  ```bash
  sleep 365d | uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions" -v -s --pdb 2>&1 | tee <scratchpad>/e2e/e2e-review-upgrade.log
  ```

- (c) Time: the session started at 07:23:18Z. pytest printed `PASSED` at 07:28:25Z, the time at which the vCluster teardown started on the same line (`08:28:25` local time). `helm install` of chart 0.2.6 is `LAST DEPLOYED` `08:23:49` local time, and `helm upgrade` to `./helm/styrmin` `08:24:55` local time. The session took 310.40 s.
- (d) Cluster: vCluster `pytest-1b311c4e-5af9-4327-8822-958cb9db2c25`, created and deleted by the session fixture. Kubeconfig: `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-173/vcluster0/kubeconfig`.
- (e) Output, without the `helm` and `docker compose build` output between the node ID and `PASSED`, and without the vCluster teardown line that follows `PASSED` on the same line:

  ```text
  backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions
  PASSED
  ================== 1 passed, 3 warnings in 310.40s (0:05:10) ===================
  ```

After each session printed its summary, its `sleep 365d` pipeline was stopped. At 07:28:48Z, `vcluster list --driver=docker` listed no vCluster, and `docker ps -a` and `docker network ls` listed nothing named after `vcluster` or `pytest`.
