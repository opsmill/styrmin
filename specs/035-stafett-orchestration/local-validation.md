# Test results and the cluster that the E2E tests used

**Date**: 2026-12-28

The E2E tests did not run on vCluster. The container of this work cannot run the Docker driver of vCluster and cannot reach some registries. The tests ran on k3s with the replacements below, so they do not replace the CI run (task T025).

## Suites

| Suite | Result | Not run, and why |
|---|---|---|
| Backend, unit | 4,624 passed | Nothing |
| Backend, integration | 1,103 passed, 1 failed, 3 skipped, 14 errors | The errors need the command `vcluster` or an image of `registry.k8s.io`. Three of them are the cleanup of a vCluster that was not created. The failure was a fault of the test: it stopped the agent before the step was recorded. After the correction, the file passed three times at the same time |
| Backend, functional | 897 passed, 2 skipped | |
| Python SDK (before decision D27) | 652 passed, 1 skipped, 1 expected failure | |
| CLI (before decision D27) | 501 passed, 2 failed | The two tests need a directory without write permission. The container runs as root, which can write to each directory |
| Frontend | 1,410 passed | |
| Documentation site | Built without a broken link | |

`ruff`, `ty` and the validation of the 291 GraphQL files report no error. `yamllint` reports errors in `.specify` and in the driver `infrahub-mcp`, in lines that this branch does not change.

## Differences from the CI cluster

- k3s 1.33.5 in a container on the host network, with one node, in place of vCluster.
- Network policies are created, but the cluster does not enforce them. The tests do not prove that the agent's NetworkPolicy lets its traffic pass.
- The Styrmin image is built by another Dockerfile with the same installation steps. `docker/Dockerfile` was not built, because it downloads `uv` from `astral.sh`.
- The Traefik chart comes from its source on GitHub, and the image is Traefik 3.7.1 in place of OpsMill's build. Two options that only OpsMill's build knows were removed from the chart values of the test image.
- Garage listens on IPv4 only.

## E2E tests that ran

All tests ran with the SDK (`api-chromium`). No test ran in the browser variant.

The tests ran in several sessions, each on a new cluster. The table gives the last result of each test: 29 passed and 1 was skipped, of the 125 tests of this variant.

The capacity, backup, deploy and server restart tests ran on the final code. The other files ran before the change of decision D27, which changes the size of the Monty pool and the limit on hook operations.

| File | Tests | Result | What it shows |
|---|---|---|---|
| `test_agent_work.py` | 1 | Passed | Create, update, upgrade with a hook, backup, job, restore and storage changes |
| `test_deploy_app.py` | 8 | 7 passed, 1 skipped | Create and upgrade of an application |
| `test_agent_auth.py` | 2 | Passed | The server refuses an unknown agent and another protocol version |
| `test_server_telemetry.py` | 1 | Passed | The scheduled report is sent |
| `test_server_restart_recovery.py` | 1 | Passed | An upgrade continues after the server pod is deleted, and its Job runs once |
| `test_agent_replacement_recovery.py` | 1 | Passed | One backup and three restores continue on a new agent. An interrupted upgrade fails with `AGENT_LOST` |
| `test_concurrent_upgrades_full_capacity.py` | 1 | Passed | Two upgrades complete with one agent slot |
| `test_malicious_action_contained.py` | 1 | Passed | Monty refuses hostile hooks, and another deployment does not change |
| `test_task_steps.py` | 6 | Passed | Steps, output and errors of failed work |
| `test_backup_restore.py` | 8 | Passed | Backups and restores of deployments and environments, and an environment clone |

## Faults that the E2E runs found

- Two upgrades could wait for each other without end, because the pool of Monty processes was as small as the number of agent slots. Corrected (decision D27), with a unit test and the capacity test.
- A `runJob` Job had no image pull policy. Kubernetes then pulled a `latest` image for each Job, which Prefect did not do. Corrected, with a unit test.
- The server restart test accepted a workflow that was executed only once. It now requires a second execution.
