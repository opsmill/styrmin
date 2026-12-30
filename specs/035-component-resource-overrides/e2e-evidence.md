# Test evidence: per-component CPU and memory resource overrides

## Failures that exist before any change (T001)

The checks ran on 2026-12-30 on commit `ddffb1d1` of the branch `035-component-resource-overrides`. At that commit, the branch differs from `develop` (`efd2afb5`) only by files in `specs/035-component-resource-overrides/`, so no change of this feature causes the failures below.

Machine: macOS (Darwin 25.6.0, arm64), Python 3.14.7, uv 0.12.15, Node 26.5.0 (the plan targets Node 22), pnpm 10.34.5, Docker 29.9.3, vcluster 0.37.1, helm 4.3.0.

| Command | Result |
|---|---|
| `uv sync` | Passed |
| `pnpm install` in `frontend/` | Passed, and changed no tracked file |
| `uv run invoke lint` | Failed at the yamllint step |
| `uv run invoke validate-graphql` | Passed, 290 of 290 files |
| `uv run invoke generate-validate` | Passed |
| `uv run invoke test` | 1 test failed, 6527 passed, 3 skipped |
| `uv run pytest python_sdk/tests cli/tests` | Failed before any test ran |
| `uv run pytest python_sdk/tests` | 653 passed, 1 failed as expected (`xfail`) |
| `uv run pytest cli/tests` | 503 passed |
| `pnpm test` in `frontend/` | 112 test files and 1407 tests passed |
| `pnpm lint` in `frontend/` | Passed, with 35 warnings |
| `pnpm build` in `frontend/` | Passed |

T001 does not list `pnpm lint` and `pnpm build`. They ran as a reference for T056 and T079.

### yamllint errors in `uv run invoke lint`

yamllint reports 27 errors:

- 10 lines longer than 200 characters, in two tracked files that are the same on `develop`:
  - 2 in `.specify/workflows/opsmill-implement/workflow.yml`
  - 8 in `.specify/workflows/opsmill-prep/workflow.yml`
- 17 indentation errors in the `workflow.yml` files under `.specify/workflows/runs/`. Git ignores these files, which hold the state of local Spec Kit workflow runs, so a fresh clone does not have them.

CI does not report these errors, because the [pre-commit configuration](../../.pre-commit-config.yaml) excludes `.specify/`.

The ruff, ty and rumdl steps, which run before yamllint, passed. `validate-graphql` and `generate-validate` run after yamllint, so they were run on their own.

### One telemetry test fails on macOS

`backend/tests/integration/services/telemetry/test_sender.py::test_send_report_returns_false_when_the_connection_is_refused` fails with `assert 7.79039416697924 < 2`.

The test reserves a local port without listening on it, and expects the connection to be refused. On this machine the connection is not refused: it times out after about 8 seconds, which is longer than the 2 seconds that the test allows. A script that makes the same connection outside the test got `TimeoutError` after 7.82 seconds.

The same test passed on Linux in the [CI run of `develop` at `efd2afb5`](https://github.com/opsmill/styrmin/actions/runs/52375520962).

### The SDK tests and the CLI tests cannot run in one command

`uv run pytest python_sdk/tests cli/tests` ends with exit code 4 and `ImportPathMismatchError`, because pytest imports `python_sdk/tests/conftest.py` and `cli/tests/conftest.py` under the same module name, `tests.conftest`. CI runs the two folders separately.

T079 and the [automated checks of the quickstart](./quickstart.md#automated-checks) use the combined command. Run the two folders separately instead.

### One end-to-end test failed in CI on `develop`

This was read in CI and not run locally. In the [CI run of `develop` at `efd2afb5`](https://github.com/opsmill/styrmin/actions/runs/52375520962), the job `E2E Tests (api / env)` failed, and every other job passed or was skipped. The failed test is `test_environment_update_and_restore_redeploy_the_dedicated_ingress_controller[api-chromium]`, with `got no redeploy task within 300.0s`. The cause is not known.

## A resource override on a cluster (T016, T025)

`test_scheduling_end_to_end` now ends with three updates of its `hook-job` deployment. Each one is checked on the virtual cluster by [`resource_overrides.py`](../../backend/tests/e2e/helpers/resource_overrides.py).

| Update of `server` | Component container of `server` | Pre-upgrade hook `Job` of `server` |
|---|---|---|
| Override `requests.cpu: 60m` and `limits.memory: 320Mi`. The deployment sets `requests.memory: 192Mi` and `limits.cpu: 500m` | `requests` `60m` and `192Mi`, `limits` `500m` and `320Mi` | A new `Job`, with the same resources as before |
| Override `limits.memory: 512Mi` only. No level sets `scheduling.resources` | Chart `requests` `50m` and `128Mi`, `limits.memory` `512Mi` | Chart resources |
| No override | Chart `requests`, no `limits` | Not checked |

The same test also checks that:

- the first override changes neither the init container of `server`, nor the generation of the `database` `StatefulSet`, nor the pods of `database`;
- `componentResources` lists the first override as applicable, `resolvedScheduling` reports `component` as the source of its CPU request and `deployment` as the source of the memory request, and `componentResources` is empty after the removal.

The run is the first one of this feature with Flux helm-controller v1.7.1, the version of the [agent chart](../../helm/agent/templates/helm-controller/deployment.yaml). Its merge sets `cpu` and `memory` by resource name and keeps the chart keys that the patch does not name. [research.md](./research.md#the-override-is-applied-to-the-component-container-by-the-existing-component-container-patch) had left the behavior of this `kustomize` library as not verified.

Not verified with Flux:

- `ephemeral_storage` and `extended` values;
- a chart container without `resources`;
- a sidecar.

The [kustomize tests](../../backend/tests/integration/test_component_container_kustomize.py) cover `ephemeral_storage` and a sidecar with `kubectl kustomize`. No test renders an extended resource, or a successful merge into a container without `resources`, through kustomize.

### Passing run

- Node IDs:
  - `backend/tests/e2e/test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium]`, changed;
  - `backend/tests/e2e/test_pod_scheduling.py::test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium]`, not changed, in the same file.
- Command: `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_pod_scheduling.py -v -s --pdb`, with `pdb` reading from a named pipe.
- Time: started 2026-12-30T12:30:23+01:00, ended 2026-12-30T12:37:26+01:00.
- Cluster:
  - fixture `vcluster0`, name `pytest-6a133b45-0998-434e-ae75-f2cebf809284`, Kubernetes v1.36.0;
  - kubeconfig `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-63/vcluster0/kubeconfig`.
- Code: commit `79194016` with the test changes of T016, committed together with this section.

`STYRMIN_IMAGE_VER` keeps the run from replacing the `latest` Styrmin image that other worktrees of this machine use. The empty `KUBECONFIG` keeps any command without `--kubeconfig` away from the current context of this machine.

Verbatim lines of the output. With `-s`, the `PASSED` of `test_scheduling_end_to_end[api-chromium]` is on its own line, after the output of its fixtures. The two `[ui-chromium]` variants are skipped because both tests are `api_only`.

```text
PASSED
backend/tests/e2e/test_pod_scheduling.py::test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium] PASSED
============= 2 passed, 2 skipped, 4 warnings in 421.40s (0:07:01) =============
```

## A refused environment update on a cluster (T038)

In `test_scheduling_end_to_end`, the second update of `server` now also sets `limits.cpu: 250m` in the override. The test then updates the environment with `requests.cpu: 300m`. [`resource_overrides.py`](../../backend/tests/e2e/helpers/resource_overrides.py) checks that:

- the update is refused with `RESOURCE_REQUEST_EXCEEDS_LIMIT`, for the component `server`, with the request from the `environment` level and the limit from the `component` level;
- the stored configuration of the environment does not change;
- the generation and the pods of the `server` and `database` workloads do not change.

### Passing run

- Node IDs:
  - `backend/tests/e2e/test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium]`, changed;
  - `backend/tests/e2e/test_pod_scheduling.py::test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium]`, not changed, in the same file.
- Command: `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_pod_scheduling.py -v -s --pdb`, with `pdb` reading from a named pipe.
- Time: started 2026-12-30T13:34:28+01:00, ended 2026-12-30T13:41:36+01:00.
- Cluster:
  - fixture `vcluster0`, name `pytest-8fad7287-e8e6-4700-9013-2876fbf742e4`, Kubernetes v1.36.0;
  - kubeconfig `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-74/vcluster0/kubeconfig`.
- Code: the changes of T028, T029 and T033 to T038 on commit `5406201a`, committed together with this section. After the run, a comment and an unused fallback in `services/backup/clone.py` changed, without a change of behavior. This test does not clone an environment.

Verbatim lines of the output. With `-s`, the `PASSED` of `test_scheduling_end_to_end[api-chromium]` is on its own line. The two `[ui-chromium]` variants are skipped because both tests are `api_only`.

```text
PASSED
backend/tests/e2e/test_pod_scheduling.py::test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium] PASSED
============= 2 passed, 2 skipped, 4 warnings in 424.54s (0:07:04) =============
```

## `apply` fails on an unknown configuration key (T042, T047)

`test_apply_files_batch_continues_past_failure` now applies a fourth manifest, `delta.yaml`. It updates the deployment of `alpha.yaml` and writes `limts` for `limits` under `spec.config.components[0].resources`, which is the case of issue #382 on an update. The test checks that:

- the four outcomes are `updated`, `created`, `failed` (`delta.yaml`) and `failed` (`gamma.yaml`, another driver);
- the reason of `delta.yaml` is `manifest <path>: spec.config has unknown keys: spec.config.components[0].resources.limts`;
- the stored configuration of `alpha` is the one that `alpha.yaml` sets, so `delta.yaml` changed nothing.

### Passing run

- Node IDs:
  - `backend/tests/e2e/test_deployments_apply.py::test_apply_files_batch_continues_past_failure[api-chromium]`, changed;
  - the five other tests of the same file, not changed: `test_apply_creates_updates_then_noops`, `test_apply_creates_a_second_deployment_with_a_service_name_override`, `test_apply_partial_change_dispatches_exactly_one_reconcile`, `test_apply_sets_env_vars_with_the_version_that_adds_their_container` and `test_apply_files_wait_blocks_until_running`, each `[api-chromium]`.
- Command: `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_deployments_apply.py -v -s --pdb`, with `pdb` reading from a named pipe.
- Time: started 2026-12-30T14:01:46+01:00, ended 2026-12-30T14:15:05+01:00.
- Cluster:
  - fixture `vcluster0`, name `pytest-771cec55-1452-4295-85ae-886f1d44d767`, Kubernetes v1.36.0;
  - kubeconfig `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-90/vcluster0/kubeconfig`.
- Code: the changes of T039 to T046 on commit `ce8b0318`, committed together with this section.

Verbatim lines of the output. With `-s`, the `PASSED` of `test_apply_creates_updates_then_noops[api-chromium]` and of `test_apply_partial_change_dispatches_exactly_one_reconcile[api-chromium]` are on their own lines. The six `[ui-chromium]` variants are skipped because every test of the file is `api_only`.

```text
PASSED
backend/tests/e2e/test_deployments_apply.py::test_apply_creates_a_second_deployment_with_a_service_name_override[api-chromium] PASSED
PASSED
backend/tests/e2e/test_deployments_apply.py::test_apply_sets_env_vars_with_the_version_that_adds_their_container[api-chromium] PASSED
backend/tests/e2e/test_deployments_apply.py::test_apply_files_batch_continues_past_failure[api-chromium] PASSED
backend/tests/e2e/test_deployments_apply.py::test_apply_files_wait_blocks_until_running[api-chromium] PASSED
============= 6 passed, 6 skipped, 5 warnings in 796.46s (0:13:16) =============
```

## Component CPU and memory in the web UI (T051, T056)

`test_drawer_scheduling_edit` now starts from a deployment whose `database` component has a stored override with only an ephemeral storage request of `100Mi`. After its change of the deployment CPU request to `275m`, the test:

- sets a CPU limit of `500m` on `server` in the edit drawer, and checks that the review lists `Component "server" limit cpu` and the statement that the pods are recreated;
- applies, and checks that the stored override of `database` is unchanged;
- checks that the summary card shows `limits.cpu` `500m` from `component` and `requests.cpu` `275m` from `deployment` on `server`, and `requests.ephemeral_storage` `100Mi` from `component` on `database`;
- submits a CPU request of `1`, which is above the limit, and checks that the dialog shows the error of the server and that the stored configuration is unchanged.

### Frontend checks

Run in `frontend/` between 2026-12-30T15:05:31+01:00 and 2026-12-30T15:06:04+01:00, on macOS arm64 with Node 26.5.0:

- `pnpm test`: 112 files and 1429 tests passed;
- `pnpm lint`: 0 errors and 35 warnings;
- `pnpm build`: passed.

### Passing run

- Node IDs:
  - `backend/tests/e2e/configuration/test_drawer_scheduling_edit.py::test_drawer_scheduling_edit[ui-chromium]`, changed;
  - `backend/tests/e2e/configuration/test_drawer_scheduling_edit.py::test_drawer_scheduling_edit_keyboard_only[ui-chromium]`, not changed, on the deployment that now has the override.
- The two `[api-chromium]` variants are skipped, because both tests are `ui_only`.
- Command: `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/configuration/test_drawer_scheduling_edit.py -v -s --pdb`, with `pdb` reading from a named pipe.
- Time: started 2026-12-30T14:54:07+01:00, ended 2026-12-30T15:04:29+01:00.
- Cluster:
  - fixture `vcluster0`, name `pytest-b044190d-94f0-4ff8-b1d9-40d2f6d828e8`, Kubernetes v1.36.0;
  - kubeconfig `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-131/vcluster0/kubeconfig`.
- Code: the changes of T048 to T055 on commit `22ae7c79`, committed together with this section.
- Before this run, the Chromium build of Playwright 1.64.0 was installed with `uv run playwright install chromium`. A first run had failed because the build was missing.

Verbatim lines of the output. With `-s`, the `PASSED` of `test_drawer_scheduling_edit[ui-chromium]` is on a line of its own:

```text
PASSED
backend/tests/e2e/configuration/test_drawer_scheduling_edit.py::test_drawer_scheduling_edit_keyboard_only[ui-chromium] PASSED
============= 2 passed, 2 skipped, 4 warnings in 616.13s (0:10:16) =============
```

## Overrides through a clone and a restore (T063, T067)

`test_environment_clone_lifecycle` and `test_backup_and_restore_lifecycle`, in `test_backup_restore.py`, now check a resource override of `server`, so no further application is deployed. [`resource_overrides.py`](../../backend/tests/e2e/helpers/resource_overrides.py) reads the pods.

| Test | Override of `server` | What the test checks |
|---|---|---|
| `test_environment_clone_lifecycle` | `requests.cpu: 60m` and `limits.memory: 320Mi`, set on the source deployment before the clone | The counterpart holds the override in its configuration, and its `server` pods run with it |
| `test_backup_and_restore_lifecycle` | `requests.cpu: 60m` and `limits.memory: 320Mi` before the backup, `requests.cpu: 70m` and `limits.cpu: 500m` after it | The upgrade keeps the second override. The restore returns the first one, in the configuration and in the pods |

Both tests remove the override at the end, because other tests of the session use the deployment. `test_scheduling_end_to_end` ran too, because `check_server_resource_override` now waits with the same function as the new checks.

### One attempt failed after the restore

In one attempt, `test_backup_and_restore_lifecycle[api-chromium]` failed after the restore: `GET /count` of the application answered `Internal Server Error`. This step comes before the checks that the restore returns the first override.

The probable cause does not come from this feature:

- the restore hook of PostgreSQL terminates the other database connections while `pg_restore` runs ([`hooks.py`](../../backend/styrmin_backend/agent/service/kubernetes/velero/hooks.py));
- the application of the test keeps a connection pool that does not check a connection before it uses it ([`database.py`](../../driver/examples/simple-app/src/simple_app/database.py)), so its first request after the hook can fail;
- the log of PostgreSQL shows a crash recovery at 15:03:17 UTC, a few seconds before the request.

This cause is not proven, because the log of the application pod that answered was not kept. A request to the pod that replaced it succeeded. The test was run again without a change of code.

### Passing runs

Three runs on 2026-12-30, all with the code of T057 to T066 on commit `9ab6ea39`, committed together with this section. Each run used a new virtual cluster with Kubernetes v1.36.0, and `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest <arguments> -v -s --pdb`, with `pdb` reading from a named pipe.

| Run | Arguments of `pytest` | Started and ended (+01:00) | Cluster | Node ids that passed |
|---|---|---|---|---|
| 1 | `backend/tests/e2e/test_backup_restore.py backend/tests/e2e/test_pod_scheduling.py -k "test_environment_clone_lifecycle or test_backup_and_restore_lifecycle or test_scheduling_end_to_end"` | 15:49:06 to 16:17:07 | `pytest-6767c3d1-8656-4450-9c91-7a1a7ac2ba1f`, kubeconfig in `pytest-166` | `test_environment_clone_lifecycle[api-chromium]`, `test_scheduling_end_to_end[api-chromium]` |
| 2 | `backend/tests/e2e/test_backup_restore.py -k "(test_environment_clone_lifecycle or test_backup_and_restore_lifecycle) and ui-chromium"` | 16:18:01 to 16:32:39 | `pytest-247af177-f609-4b19-a489-69cd8fff7d2c`, kubeconfig in `pytest-181` | `test_backup_and_restore_lifecycle[ui-chromium]`, `test_environment_clone_lifecycle[ui-chromium]` |
| 3 | `backend/tests/e2e/test_backup_restore.py -k "test_backup_and_restore_lifecycle and api-chromium"` | 16:32:45 to 16:40:59 | `pytest-ebdfc654-7145-4d47-ac8a-93dd257fa054`, kubeconfig in `pytest-182` | `test_backup_and_restore_lifecycle[api-chromium]` |

The kubeconfig files are under `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/`, each at `vcluster0/kubeconfig`.

In run 1, two node ids did not pass:

- `test_backup_and_restore_lifecycle[api-chromium]` failed after the restore, as [described above](#one-attempt-failed-after-the-restore);
- `test_backup_and_restore_lifecycle[ui-chromium]` failed at its setup, because the `api` variant of the same session had already created the one cluster that Styrmin allows. CI runs each variant in its own session.

The Mac hibernated from 15:53 to 16:00 during run 1, because its battery was empty.

Verbatim lines of the output. With `-s`, the `PASSED` of a test can be on a line of its own, and a line of the cluster removal can follow on the same line; that part is left out here.

```text
backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[api-chromium] PASSED
backend/tests/e2e/test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium] PASSED
= 1 failed, 2 passed, 14 deselected, 6 warnings, 1 error in 1299.78s (0:21:39) =
PASSED
backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[ui-chromium] PASSED
=========== 2 passed, 14 deselected, 6 warnings in 874.90s (0:14:34) ===========
PASSED
=========== 1 passed, 15 deselected, 5 warnings in 490.92s (0:08:10) ===========
```
