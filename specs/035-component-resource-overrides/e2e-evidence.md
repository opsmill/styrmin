# Test evidence: per-component CPU and memory resource overrides

## Failures that exist before any change (T001)

The checks ran on 2026-12-30 on commit `7d6465b6` of the branch `035-component-resource-overrides`. At that commit, the branch differs from `develop` (`efd2afb5`) only by files in `specs/035-component-resource-overrides/`, so no change of this feature causes the failures below.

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
  - kubeconfig `<pytest temporary directory>/pytest-63/vcluster0/kubeconfig`.
- Code: commit `149e1dd7` with the test changes of T016, committed together with this section.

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
  - kubeconfig `<pytest temporary directory>/pytest-74/vcluster0/kubeconfig`.
- Code: the changes of T028, T029 and T033 to T038 on commit `b89d050e`, committed together with this section. After the run, a comment and an unused fallback in `services/backup/clone.py` changed, without a change of behavior. This test does not clone an environment.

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
  - kubeconfig `<pytest temporary directory>/pytest-90/vcluster0/kubeconfig`.
- Code: the changes of T039 to T046 on commit `27385dbf`, committed together with this section.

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
  - kubeconfig `<pytest temporary directory>/pytest-131/vcluster0/kubeconfig`.
- Code: the changes of T048 to T055 on commit `71b24f65`, committed together with this section.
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

Three runs on 2026-12-30, all with the code of T057 to T066 on commit `4f3b4d34`, committed together with this section. Each run used a new virtual cluster with Kubernetes v1.36.0, and `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest <arguments> -v -s --pdb`, with `pdb` reading from a named pipe.

| Run | Arguments of `pytest` | Started and ended (+01:00) | Cluster | Node ids that passed |
|---|---|---|---|---|
| 1 | `backend/tests/e2e/test_backup_restore.py backend/tests/e2e/test_pod_scheduling.py -k "test_environment_clone_lifecycle or test_backup_and_restore_lifecycle or test_scheduling_end_to_end"` | 15:49:06 to 16:17:07 | `pytest-6767c3d1-8656-4450-9c91-7a1a7ac2ba1f`, kubeconfig in `pytest-166` | `test_environment_clone_lifecycle[api-chromium]`, `test_scheduling_end_to_end[api-chromium]` |
| 2 | `backend/tests/e2e/test_backup_restore.py -k "(test_environment_clone_lifecycle or test_backup_and_restore_lifecycle) and ui-chromium"` | 16:18:01 to 16:32:39 | `pytest-247af177-f609-4b19-a489-69cd8fff7d2c`, kubeconfig in `pytest-181` | `test_backup_and_restore_lifecycle[ui-chromium]`, `test_environment_clone_lifecycle[ui-chromium]` |
| 3 | `backend/tests/e2e/test_backup_restore.py -k "test_backup_and_restore_lifecycle and api-chromium"` | 16:32:45 to 16:40:59 | `pytest-ebdfc654-7145-4d47-ac8a-93dd257fa054`, kubeconfig in `pytest-182` | `test_backup_and_restore_lifecycle[api-chromium]` |

The kubeconfig files are under the temporary directory of pytest, each at `vcluster0/kubeconfig`.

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

## Manual checks on the local demo (T078)

Scenarios 1 to 6 of the [quickstart](./quickstart.md#manual-checks-on-the-local-demo) ran on 2026-12-30, between 18:25 and 18:52 (+01:00), and all gave the expected result.

- Server, agent and web UI: image `registry.opsmill.io/opsmill/styrmin:local-382`, built from commit `675c2c06`.
- Application driver: `infrahub-enterprise` version 5, loaded from `develop` on GitHub at `efd2afb5`, application version 1.6.0.
- Cluster: vCluster 0.37.1 named `styrmin`, Kubernetes v1.36.0.
- Setup: the steps of `uv run invoke start` ran one by one, with `--set image.tag=local-382 --set styrmin-agent.image.tag=local-382` added to the Helm install. `invoke start` deploys the `latest` image tag, which other worktrees of this machine use. Every command used a temporary kubeconfig.

| Scenario | What was observed |
|---|---|
| 1, two components sized | The `database` pod had requests of `1` CPU and `4Gi`, and a memory limit of `4Gi`. Both `task-worker` pods had requests of `100m` and `256Mi` and a CPU limit of `500m`. The `server` pod had the requests of the environment. `deployments get` showed each value with its source. |
| 2, chart values | With no value on the environment and a CPU limit of `2` on `task-manager`, its pod had the chart requests (`500m`, `512Mi`), the chart memory limit of `1Gi` and a CPU limit of `2`. |
| 3, request above the chart limit | The environment update was accepted. Helm refused the `task-manager` `Deployment`: `must be less than or equal to memory limit of 1Gi`. About 4 minutes later, after 4 attempts, the deployment read `failed` with that message. After the override was removed, the deployment read `running` again in about 2 minutes, and `task-manager` had only the request of `2Gi`. |
| 4, invalid values | Each of the six manifests and the environment update was refused with the expected code, through `deployments apply` or `updateEnvironment`. The refusal of the environment update named the deployment. The stored configurations did not change and no task started. |
| 5, unknown key | `apply` failed with `spec.config has unknown keys: spec.config.components[0].resources.limts` and exit code 1. Nothing changed. |
| 6, scale and web save | `cache` got `ephemeral_storage` and `example.com/dongle` values, and its pod ran with them. `deployments scale` on `task-worker` and then a change of its CPU limit from `500m` to `600m` in the edit drawer left the overrides of `cache` and `database` unchanged. The review listed only the changed limit, and the three `task-worker` pods got `600m`. |

In scenario 6, no node has the resource `example.com/dongle`, so it was first added to the node with `kubectl patch node styrmin --subresource=status`. The edit drawer was driven with Playwright, with the page objects of the end-to-end tests.

### Resource names cut in a narrow terminal, fixed

At 80 columns, the `Resources` table of `deployments get` showed `ephemeral_stor…` and `example.com/do…`, so two extended resources could not be told apart. The `component` and `resource` columns are now never cut. `test_deployments_get_keeps_the_resource_names_whole_in_a_narrow_terminal` in `cli/tests/test_deployments.py` failed before this change and passes with it.

### Other observations

- A CPU limit on `task-worker`, whose chart sets no request, also gave its pods a CPU request equal to the limit when the environment set none. Kubernetes does this, and the [resource overrides page](../../docs/docs/concepts-and-architecture/resource-overrides.md) says so.
- The Networking card of the web UI showed `http://:8080` as the External URL of the demo environment. This branch does not change `NetworkingSummary.tsx`, and the cause was not investigated.
- [Scenario 8](./quickstart.md#scenario-8-recover-a-statefulset-pod-that-kubernetes-does-not-replace) says that the chart limit of `cache` and `message-queue` is below a large request. With chart 4.19.2, the containers of these two components have no requests and no limits. The quickstart was not changed.

## Checks on the final code (T079)

The checks ran on 2026-12-30, between 18:27 and 20:00 (+01:00), on commit `675c2c06` plus the fix of the [resource names cut in a narrow terminal](#resource-names-cut-in-a-narrow-terminal-fixed), which is committed together with this section. The machine is the one of [T001](#failures-that-exist-before-any-change-t001).

### Automated checks, frontend and documentation

| Command | Result |
|---|---|
| `uv run invoke format` | Passed, and changed no file |
| `uv run invoke lint` | Failed at the yamllint step with 27 errors, all under `.specify/`, as [before any change](#yamllint-errors-in-uv-run-invoke-lint). The ruff, ty and rumdl steps passed |
| `uv run invoke validate-graphql` | Passed, 293 of 293 files |
| `uv run invoke generate-validate` | Passed |
| `uv run invoke test` | 6760 passed, 3 skipped, 1 failed: the telemetry test that [fails on macOS](#one-telemetry-test-fails-on-macos) |
| `uv run pytest python_sdk/tests` | 679 passed, 1 failed as expected (`xfail`) |
| `uv run pytest cli/tests` | 511 passed |
| `pnpm test` in `frontend/` | 112 test files and 1429 tests passed |
| `pnpm lint` in `frontend/` | 0 errors and 35 warnings |
| `pnpm build` in `frontend/` | Passed |
| `pnpm install` in `docs/` | Passed |
| `pnpm build` in `docs/` | Passed |
| `git diff origin/develop -- backend/styrmin_backend/db helm driver` | No difference with `origin/develop` at `efd2afb5` |

The checks in `frontend/` and `docs/` ran before the CLI fix, which changes no file of these folders.

The Python tests ran without `DO_NOT_TRACK` and `STYRMIN_TELEMETRY` in the shell. With `DO_NOT_TRACK=1`, five tests that this branch does not change fail:

- `test_config_show_output_loads_back_as_a_config_file` in `backend/tests/unit/cli/test_config.py`;
- four tests in `cli/tests/telemetry/test_runtime.py`.

The local demo of T078 was removed with `uv run invoke destroy --yes`. `vcluster list --driver=docker` then listed no cluster.

### End-to-end tests, one at a time

The branch changes five end-to-end tests and adds none. All five ran on the final code and passed:

- `test_scheduling_end_to_end`;
- `test_apply_files_batch_continues_past_failure`;
- `test_drawer_scheduling_edit`;
- `test_backup_and_restore_lifecycle`, in the `api` and `ui` variants;
- `test_environment_clone_lifecycle`, in the `api` and `ui` variants.

Each run used a new virtual cluster with Kubernetes v1.36.0, and `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest <arguments> -v -s --pdb`, with `pdb` reading from a named pipe.

| Run | Arguments of `pytest` | Started and ended (+01:00) | Cluster | Node ids that passed |
|---|---|---|---|---|
| 1 | `backend/tests/e2e/test_pod_scheduling.py` | 18:53:57 to 19:01:26 | `pytest-8f106c7a-30c1-4a56-a8c4-01051e9b0c34`, kubeconfig in `pytest-201` | `test_scheduling_end_to_end[api-chromium]`, `test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium]` |
| 2 | `backend/tests/e2e/test_deployments_apply.py` | 19:02:47 to 19:19:34 | `pytest-522a1d4e-127a-470d-9d1d-28ae4f7e2916`, kubeconfig in `pytest-205` | The six `[api-chromium]` node ids of the file, which include `test_apply_files_batch_continues_past_failure` |
| 3 | `backend/tests/e2e/configuration/test_drawer_scheduling_edit.py` | 19:21:47 to 19:30:14 | `pytest-f112b27e-d66b-4c3a-812a-163c7e4ecc2f`, kubeconfig in `pytest-206` | `test_drawer_scheduling_edit[ui-chromium]`, `test_drawer_scheduling_edit_keyboard_only[ui-chromium]` |
| 4 | `backend/tests/e2e/test_backup_restore.py -k "(test_environment_clone_lifecycle or test_backup_and_restore_lifecycle) and api-chromium"` | 19:31:11 to 19:44:49 | `pytest-4db4d383-833e-444b-97b3-c83fc2a62342`, kubeconfig in `pytest-207` | `test_backup_and_restore_lifecycle[api-chromium]`, `test_environment_clone_lifecycle[api-chromium]` |
| 5 | `backend/tests/e2e/test_backup_restore.py -k "(test_environment_clone_lifecycle or test_backup_and_restore_lifecycle) and ui-chromium"` | 19:45:13 to 20:00:22 | `pytest-e9b7e7f4-59c3-4b59-83cd-27bb85b9d8d0`, kubeconfig in `pytest-210` | `test_backup_and_restore_lifecycle[ui-chromium]`, `test_environment_clone_lifecycle[ui-chromium]` |

The kubeconfig files are under the temporary directory of pytest, each at `vcluster0/kubeconfig`.

The Mac went to sleep several times during runs 2 and 3, so the time between their start and end is longer than the duration that pytest reports.

`test_infrahub_enterprise_backup_and_restore_lifecycle`, in `test_infrahub_backup_restore.py`, is not changed by this branch and was not run again. It passed at 18:02:30 with the backup command that T068 changed, and that command has not changed since ([report](./opsmill-implement-report.md)).

Verbatim lines of the output. With `-s`, the `PASSED` of a test can be on a line of its own, and a line of the cluster removal can follow on the same line; that part is left out here.

```text
PASSED
backend/tests/e2e/test_pod_scheduling.py::test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium] PASSED
============= 2 passed, 2 skipped, 4 warnings in 446.36s (0:07:26) =============
PASSED
backend/tests/e2e/test_deployments_apply.py::test_apply_creates_a_second_deployment_with_a_service_name_override[api-chromium] PASSED
PASSED
backend/tests/e2e/test_deployments_apply.py::test_apply_sets_env_vars_with_the_version_that_adds_their_container[api-chromium] PASSED
backend/tests/e2e/test_deployments_apply.py::test_apply_files_batch_continues_past_failure[api-chromium] PASSED
backend/tests/e2e/test_deployments_apply.py::test_apply_files_wait_blocks_until_running[api-chromium] PASSED
============= 6 passed, 6 skipped, 5 warnings in 572.71s (0:09:32) =============
PASSED
backend/tests/e2e/configuration/test_drawer_scheduling_edit.py::test_drawer_scheduling_edit_keyboard_only[ui-chromium] PASSED
============= 2 passed, 2 skipped, 4 warnings in 206.52s (0:03:26) =============
PASSED
backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[api-chromium] PASSED
=========== 2 passed, 14 deselected, 6 warnings in 816.12s (0:13:36) ===========
PASSED
backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[ui-chromium] PASSED
=========== 2 passed, 14 deselected, 6 warnings in 906.09s (0:15:06) ===========
```

### End-to-end tests after the code review

The five end-to-end tests ran again on 2026-12-31 on commit `b3370cc2`, which holds the fixes of the code review. All passed at the first attempt. Up to three runs took place at the same time, each on its own virtual cluster and with its own `STYRMIN_IMAGE_VER`. The other arguments are those of the runs above.

| Run | Test file | Started and ended (+01:00) | Cluster | Result |
|---|---|---|---|---|
| 1 | `test_pod_scheduling.py` | 09:23:03 to 09:31:38 | `pytest-53a9d82a-7a83-487b-a3a7-f356ce043b1d` | 2 passed, 2 skipped |
| 2 | `test_backup_restore.py`, `api` variant | 09:24:03 to 09:42:11 | `pytest-235a2c0d-6e5e-49ee-b0d7-dadf8e64dc2a` | 2 passed |
| 3 | `test_deployments_apply.py` | 11:23:28 to 11:34:37 | `pytest-aef03c09-a5fd-4b23-ba3a-80c4f976aa3e` | 6 passed, 6 skipped |
| 4 | `test_backup_restore.py`, `ui` variant | 11:24:13 to 11:40:45 | `pytest-578dec4a-44aa-42f1-a89a-c4801c027a2b` | 2 passed |
| 5 | `configuration/test_drawer_scheduling_edit.py` | 11:24:58 to 11:29:34 | `pytest-3abb45f8-f36a-4a9e-95ee-861116ab9509` | 2 passed, 2 skipped |

Each skipped test is the variant, `api` or `ui`, that the test does not support.
