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
