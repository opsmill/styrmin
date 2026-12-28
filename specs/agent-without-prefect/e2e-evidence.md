# E2E evidence: Agent without Prefect

Each entry records the node id, the command, the time (ISO 8601, UTC), the
vCluster and kubeconfig, and the verbatim result line.

## Chunk 6 (T033 to T041, agent runtime and token wiring): smoke run, blocked

- Node: `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]" -v -s --pdb`
- Result: not run to the test body. Three attempts failed in the session fixtures,
  before Styrmin was installed, for reasons on the host:
  1. 2026-12-20T23:14Z, `/tmp/pytest-of-ubuntu/pytest-128/vcluster0/kubeconfig`:
     `TimeoutError: service chart-server in default has no ready endpoints`.
     kube-flannel crashed with `Failed to check br_netfilter: stat
     /proc/sys/net/bridge/bridge-nf-call-iptables: no such file or directory`.
     Fixed on the host with `sudo modprobe br_netfilter`.
  2. 2026-12-20T23:17Z, vCluster `pytest-20b6454e-afdf-4aa0-836d-65e506f7b993`,
     `/tmp/pytest-of-ubuntu/pytest-129/vcluster0/kubeconfig`:
     `TimeoutError: service git-server in default has no ready endpoints`. The
     node had the taint `node.kubernetes.io/disk-pressure:NoSchedule`; the host
     disk was 90 % full (21 GB free of 193 GB).
  3. 2026-12-20T23:19Z, vCluster `pytest-9289f540-4e48-49c1-b22e-c00c825e82a2`,
     `/tmp/pytest-of-ubuntu/pytest-130/vcluster0/kubeconfig`, after pruning the
     Docker build cache (29 GB free, 86 %): `TimeoutError: service chart-server
     in default has no ready endpoints`, pods evicted, `DiskPressure True`.
- Status: blocked by host disk space. Not known whether the agent pod
  authenticates in a live install; the unit tests of the client, status
  reporter, operator context fetch and Helm rendering pass.

## Chunk 7 (T042 to T047, first handlers): run blocked by host disk pressure

- Nodes:
  - `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]`
  - `backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium]`
    (its upgrade hook calls `stop_components` and `start_components`, whose
    child tasks run `update_instance` on the agent)
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]" "backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium]" -v -s --pdb`
- Time: 2026-12-20T23:38Z to 2026-12-20T23:44Z
- vCluster: `pytest-326b0631-6dff-49ae-a09e-377889a8176c`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-133/vcluster0/kubeconfig`
- Result: not run to the test body. The session fixture failed with
  `TimeoutError: service git-server in default has no ready endpoints`. The node
  had the taint `node.kubernetes.io/disk-pressure:NoSchedule` (added
  2026-12-20T23:41:53Z) and the condition `DiskPressure True`; pods were
  pending or evicted. The host disk was 86 % full (29 GB free of 193 GB) after
  `docker builder prune -f` and `uv cache prune`.
- Not attempted for the same reason:
  `backend/tests/e2e/test_backup_restore.py::test_renamed_bsl_cluster_objects_follow_the_location_id`
  (`sync_bsl`) and the `update_instance` nodes of `backend/tests/e2e/test_task_steps.py`
  (`test_update_recreates_a_missing_namespace`, `test_hook_action_error_shows_failed_step`).
  `test_task_steps.py` has no test named for component start and stop; the
  start and stop path is covered by `test_upgrade_simple_app`.
- Status: blocked by host disk space.

## Local vCluster override used from chunk 10 on (not committed)

The host disk was 86 % full (28 GB free of 193 GB), which gives the vCluster
node the `disk-pressure` taint with the default kubelet eviction thresholds.
For each local run below, `backend/tests/conftest.py` was edited locally (and
the edit reverted before each commit) to pass `-f vc-eviction.yaml` to
`vcluster create`, with these values:

```yaml
privateNodes:
  kubelet:
    config:
      evictionHard:
        nodefs.available: "1%"
        imagefs.available: "1%"
        nodefs.inodesFree: "1%"
        imagefs.inodesFree: "1%"
      imageGCHighThresholdPercent: 99
      imageGCLowThresholdPercent: 98
```

A probe cluster confirmed that the kubelet of the vCluster node read these
values (`/var/lib/kubelet/config.yaml`) and reported `DiskPressure False`.

## Chunk 10 (T063 to T068)

### T067: previous and target in one upgrade hook

- Node: `backend/tests/e2e/test_agent_upgrade_previous_target.py::test_upgrade_hook_runs_commands_as_the_previous_and_the_target_version[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_agent_upgrade_previous_target.py" -v -s --pdb -p no:cacheprovider`
- Time: 2026-12-21T00:54:10Z to 2026-12-21T00:58:51Z
- vCluster: `pytest-92ddf24f-d69a-431d-a82f-763994d4d214`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-155/vcluster0/kubeconfig`, with the eviction override above
- Result: `backend/tests/e2e/test_agent_upgrade_previous_target.py::test_upgrade_hook_runs_commands_as_the_previous_and_the_target_version[api-chromium] PASSED`
  (`1 passed, 1 skipped, 4 warnings in 274.20s`; the `[ui-chromium]` variant is skipped by `api_only`)
- Two earlier attempts failed in the test code, not in Styrmin: the git-server
  image had no `previous-target.git` repository, and the step id was passed to
  the GraphQL query as a `UUID`. In the second attempt the upgrade task had already
  succeeded with the pre, core and post hook steps `SUCCEEDED` in order.

### T068: existing upgrade tests on the agent transport, batch 1

- Nodes:
  - `backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium]`
  - `backend/tests/e2e/test_task_steps.py::test_hook_action_error_shows_failed_step[api-chromium]`
  - `backend/tests/e2e/test_task_steps.py::test_command_output_on_failed_step[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium]" "backend/tests/e2e/test_task_steps.py::test_hook_action_error_shows_failed_step" "backend/tests/e2e/test_task_steps.py::test_command_output_on_failed_step" -v -s --pdb -p no:cacheprovider`
- Time: 2026-12-21T01:07:14Z to 2026-12-21T01:12:44Z
- vCluster: `pytest-18fe9947-6a4f-400c-89df-32bc68643878`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-157/vcluster0/kubeconfig`, with the eviction override above
- Result: `3 passed, 2 skipped, 5 warnings in 328.31s`; verbatim lines:
  - `backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium] ... PASSED`
  - `backend/tests/e2e/test_task_steps.py::test_hook_action_error_shows_failed_step[api-chromium] PASSED`
  - `backend/tests/e2e/test_task_steps.py::test_command_output_on_failed_step[api-chromium] PASSED`
- An earlier run (2026-12-21T01:01Z, vCluster `pytest-a6ddc68a-270e-4583-a7f3-e53f61b5692d`)
  failed `test_upgrade_simple_app` on its step expectations: the upgrade succeeded, but its
  task listed only `plan` and `hook:upgrade:core`. With the order of research R8 the
  hook's `stop_components` child task applies the target, so the upgrade writes no
  `StyrminDeployment` and has no operator steps. The test now expects that, and checks
  the operator steps on the last child task (`start_components`) instead.

### T068: existing upgrade tests on the agent transport, batch 2

- Nodes:
  - `backend/tests/e2e/test_deployment_image_override.py::test_override_with_version_change_reaches_upgrade_job[api-chromium]`
  - `backend/tests/e2e/test_deployment_image_override.py::test_token_follows_upgrade_and_action_job[api-chromium]`
  - `backend/tests/e2e/test_local_driver_actions.py` (three tests, `[api-chromium]`)
  - `backend/tests/e2e/test_driver_version_reselection.py::test_driver_version_reselection[api-chromium]`
  - `backend/tests/e2e/test_driver_version_reselection.py::test_drivers_of_one_repository_keep_their_own_actions[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_deployment_image_override.py::test_override_with_version_change_reaches_upgrade_job" "backend/tests/e2e/test_deployment_image_override.py::test_token_follows_upgrade_and_action_job[api-chromium]" "backend/tests/e2e/test_local_driver_actions.py" "backend/tests/e2e/test_driver_version_reselection.py::test_driver_version_reselection[api-chromium]" "backend/tests/e2e/test_driver_version_reselection.py::test_drivers_of_one_repository_keep_their_own_actions[api-chromium]" -v -s --pdb -p no:cacheprovider`
- Time: 2026-12-21T01:14:03Z to 2026-12-21T01:26:20Z
- vCluster: `pytest-fe56cb5f-343c-4ec2-92be-0ce4de2d66fa`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-158/vcluster0/kubeconfig`, with the eviction override above
- Result: `7 passed, 4 skipped, 5 warnings in 733.83s`; verbatim lines:
  - `backend/tests/e2e/test_deployment_image_override.py::test_override_with_version_change_reaches_upgrade_job[api-chromium] ... PASSED`
  - `backend/tests/e2e/test_deployment_image_override.py::test_token_follows_upgrade_and_action_job[api-chromium] PASSED`
  - `backend/tests/e2e/test_local_driver_actions.py::test_local_driver_actions_run_on_create_and_upgrade[api-chromium] PASSED`
  - `backend/tests/e2e/test_local_driver_actions.py::test_the_agent_runs_the_actions_stored_at_load[api-chromium] PASSED`
  - `backend/tests/e2e/test_local_driver_actions.py::test_a_second_upgrade_replaces_the_job_of_the_first[api-chromium] PASSED`
  - `backend/tests/e2e/test_driver_version_reselection.py::test_driver_version_reselection[api-chromium] ... PASSED`
  - `backend/tests/e2e/test_driver_version_reselection.py::test_drivers_of_one_repository_keep_their_own_actions[api-chromium] PASSED`
- Not run: the `[ui-chromium]` variants of `test_token_follows_upgrade_and_action_job`
  and `test_driver_version_reselection` (UI flows unchanged by this chunk).
- Test changes in this chunk, because the behaviour they checked is gone:
  - `test_override_with_version_change_reaches_upgrade_job` no longer suspends the
    HelmRelease: the Job now takes its image from the target version's component
    profile, captured once the target release is ready, so a suspended release
    blocks the hook instead of showing a stale read.
  - `test_local_driver_actions.py`: the markers are read from the hook step output,
    not Prefect flow run logs. The two fingerprint and missing-files tests (the
    agent read the driver files at the path) became one test that the agent runs the
    text stored at load; the missing-registration test became the Job-replacement test.
  - `test_driver_version_reselection.py`: the Prefect action deployment checks are
    replaced by checks on the setup hook steps and the stored driver directory and
    commit.

### T067: bundled Infrahub upgrade on the new format, not completed

- Node: `backend/tests/e2e/test_infrahub_local_driver_actions.py::test_bundled_infrahub_driver_loaded_from_a_local_directory_runs_its_actions[api-chromium]`
  (no `ci` marker; run by hand)
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_infrahub_local_driver_actions.py" -v -s --pdb -p no:cacheprovider`
- Time: 2026-12-21T01:27Z to 2026-12-21T01:35Z, vCluster
  `pytest-3bea5809-4bba-4699-aff2-49a5adbcbe7e`, with the eviction override above
- Result: not run to the end. While the vCluster node pulled the Infrahub images,
  the host disk reached 99 % (3.6 GB free of 193 GB). The run was stopped and the
  vCluster deleted, so that the shared host did not run out of space. No test
  result. Not known whether the bundled Infrahub upgrade passes on the new format;
  the Monty unit test of the bundled Infrahub actions passes
  (`backend/tests/unit/agent/actions/test_monty_host.py`).

### T067: bundled Infrahub upgrade on the new format, passed (chunk 11)

- Node: `backend/tests/e2e/test_infrahub_local_driver_actions.py::test_bundled_infrahub_driver_loaded_from_a_local_directory_runs_its_actions[api-chromium]`
- Command: `sleep infinity | uv run pytest backend/tests/e2e/test_infrahub_local_driver_actions.py -v -s --pdb`
- Time: 2026-12-21T07:41:00Z to 2026-12-21T07:53:00Z, run after commit 59de01cc
- vCluster: `pytest-b9bdf1ce-6cf1-4ff1-b67e-9f31aa237fb4`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-174/vcluster0/kubeconfig`; no eviction override;
  host disk 52 % used at the start and 59 % at the end
- Result: `1 passed, 1 skipped, 4 warnings in 720.63s (0:12:00)`; verbatim line:
  - `backend/tests/e2e/test_infrahub_local_driver_actions.py::test_bundled_infrahub_driver_loaded_from_a_local_directory_runs_its_actions[api-chromium] ... PASSED`
- Skipped: the `[ui-chromium]` variant (the test skips it itself).

### T074: back up, upgrade and restore one deployment without changing another (chunk 11)

- Node: `backend/tests/e2e/test_backup_upgrade_restore_isolation.py::test_backup_upgrade_restore_leaves_another_deployment_unchanged[api-chromium]`
  (`ci`, `shard_backup`, `api_only`)
- Command: `sleep infinity | uv run pytest backend/tests/e2e/test_backup_upgrade_restore_isolation.py backend/tests/e2e/test_backup_restore.py backend/tests/e2e/test_backup_restore_databases.py -k "not ui-chromium" -v -s --pdb -p no:cacheprovider`
- Time: 2026-12-21T08:17:24Z to about 2026-12-21T08:42Z (whole session)
- vCluster: `pytest-afaaa169-15a2-4cbe-9bae-4035c4407202`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-177/vcluster0/kubeconfig`; no eviction override; host
  disk 63 % to 66 % used
- Verbatim line: `backend/tests/e2e/test_backup_upgrade_restore_isolation.py::test_backup_upgrade_restore_leaves_another_deployment_unchanged[api-chromium] ... PASSED`
- Earlier attempts in this chunk:
  - First run: the test failed on its own assertion helper (it passed an SDK restore
    to a helper that reads the scenario driver's restore). The backup, upgrade and
    restore had completed. Fixed in the test.
  - Second run (vCluster `pytest-8f42c26e-06e2-4d8a-a3ae-8996b51ad493`): the test
    passed, but its second deployment was still being deleted when
    `test_backup_and_restore_lifecycle` changed the environment. The environment
    change gave the deployment being deleted a new instance, the deployment came
    back, and `test_environment_backup_and_restore_lifecycle` then found an extra
    deployment. The test now waits until the second deployment is gone.

### T075: existing backup E2E tests on the agent transport (chunk 11)

Same session as T074 for the first five nodes, then a second session for the rest.

- Session 1: vCluster `pytest-afaaa169-15a2-4cbe-9bae-4035c4407202`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-177/vcluster0/kubeconfig`, command above,
  2026-12-21T08:17Z to 2026-12-21T08:42Z. Verbatim lines:
  - `backend/tests/e2e/test_backup_restore.py::test_backup_and_restore_lifecycle[api-chromium] PASSED`
  - `backend/tests/e2e/test_backup_restore.py::test_environment_backup_and_restore_lifecycle[api-chromium] PASSED`
  - `backend/tests/e2e/test_backup_restore.py::test_restore_lifecycle_transitions[api-chromium] PASSED`
  - `backend/tests/e2e/test_backup_restore.py::test_restore_failure_marks_failed_not_indefinite[api-chromium] PASSED`
  - `backend/tests/e2e/test_backup_restore.py::test_restore_of_removed_velero_backup_fails_velero_step[api-chromium] ... PASSED`
  - `test_renamed_bsl_cluster_objects_follow_the_location_id[api-chromium]` FAILED:
    `assert_bsl_keys_not_readable_from_prefect` expected the Prefect flow runs
    `sync_bsl_create` and `sync_bsl_update_credentials`. Since T044 the location is
    written by `sync_bsl` agent operations, so there are no such flow runs. The check
    of the flow runs was removed; the check that the Prefect Secret block does not
    show the keys stays. The session was stopped there.
- Session 2: vCluster `pytest-eb2593a7-09f7-42be-bed9-5e410abcf33f`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-178/vcluster0/kubeconfig`, 2026-12-21T08:43:31Z to
  2026-12-21T08:55:39Z, command:
  `sleep infinity | uv run pytest "backend/tests/e2e/test_backup_restore.py::test_renamed_bsl_cluster_objects_follow_the_location_id" "backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle" backend/tests/e2e/test_backup_restore_databases.py -k "not ui-chromium" -v -s --pdb -p no:cacheprovider`.
  Result: `3 passed, 3 deselected, 6 warnings in 752.71s (0:12:32)`:
  - `backend/tests/e2e/test_backup_restore.py::test_renamed_bsl_cluster_objects_follow_the_location_id[api-chromium] PASSED`
  - `backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[api-chromium] PASSED`
  - `backend/tests/e2e/test_backup_restore_databases.py::test_mariadb_mongodb_backup_and_restore_lifecycle[api-chromium] PASSED`
- Not run: the `[ui-chromium]` variants (deselected; the UI flows did not change in
  this chunk).

### T077 and T078: agent NetworkPolicy and the hostile driver (chunk 12)

- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]" "backend/tests/e2e/test_malicious_action_contained.py::test_hostile_hooks_fail_and_leave_another_deployment_unchanged[api-chromium]" -v -s --pdb`
- Session: 2026-12-21T09:15:57Z to 2026-12-21T09:24:11Z, vCluster
  `pytest-988331ff-24ac-4d0f-874c-4a416228167a`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-185/vcluster0/kubeconfig`. Result:
  `2 passed, 5 warnings in 502.51s (0:08:22)`.
  - `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium] PASSED`
  - `backend/tests/e2e/test_malicious_action_contained.py::test_hostile_hooks_fail_and_leave_another_deployment_unchanged[api-chromium] PASSED`
- The agent chart installed with `agent.networkPolicy.enabled=true` (the default). The
  NetworkPolicy `styrmin-styrmin-agent-agent` in namespace `styrmin` held the rules for
  DNS (port 53), the Styrmin API (pods `styrmin`/`server`, port 8000), the Prefect API
  (pods `prefect-server`/`server`, port 4200) and the Kubernetes API server. The chart
  read the API server's address from the `default/kubernetes` Endpoints:
  `172.25.0.2/32`, port 8443. The vCluster's network plugin does not enforce
  NetworkPolicies, so this run shows that the chart installs and the agent works with
  the policy present. It does not show that the policy is enforced.
- Known limit, recorded by the `reach` probe (critique E8): a Job that the upgrade
  hook of deployment 1 started connected to
  `hostile-peer.styrmin-<deployment 2 id>.svc.cluster.local:8000`, the service port of
  deployment 2. On the vCluster this does not depend on NetworkPolicies, which are not
  enforced. On a cluster that enforces them, Styrmin's NetworkPolicies admit the
  namespaces of the environment on each service's ports, so the same connection is
  allowed (spec, "Known limit").
- An earlier attempt at 2026-12-21T09:08Z (vCluster
  `pytest-88ef20d3-2860-49b3-b0d0-811af800f713`) stopped in the `git_server` fixture: the
  git-server image had no bare repository `hostile-actions.git`. The repository was
  added to `fixtures/git-server/Dockerfile`, the run was stopped and its vCluster
  deleted.
- Not run: the `[ui-chromium]` variant of `test_deploy_simple_app` (the UI did not
  change). The new test is `api_only`.

## T085: agent replacement and recovery (`shard_agent_recovery`)

- Node id: `backend/tests/e2e/test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium]" -v -s --pdb`
- Passing session: 2026-12-21T10:40:49Z to 2026-12-21T11:00:28Z, vCluster
  `pytest-5d95c779-af71-42ab-9c4d-ce3cdcc61ac2`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-193/vcluster0/kubeconfig`. Result:
  `1 passed, 4 warnings in 1180.63s (0:19:40)`.
  - `backend/tests/e2e/test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium] PASSED`
- The server's recovery decisions in that session, from the `styrmin-server` log that the
  test prints:
  - upgrade with a running migration Job: `kind=upgrade_instance decision=fail error_code=AGENT_LOST attempt=1`;
  - backup: attempt 2 at checkpoint `backup_created`, Backup present with no phase yet
    (Velero held at 0 replicas): `continue from monitor`;
  - restore a: attempt 2 at checkpoint `namespace_delete_requested`, namespace absent,
    Restore absent: `continue from create_restore`;
  - restore b: attempt 2 at checkpoint `restore_created`, Restore present with no phase
    yet: `continue from monitor`;
  - restore c: attempt 2 at checkpoint `restore_created`, Restore present and
    `Completed`: `continue from finalize`.
- An earlier passing session at 2026-12-21T10:22:10Z to 2026-12-21T10:40:02Z (vCluster
  `pytest-ecf071ed-7209-43a2-b713-de0338b9d4bb`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-191/vcluster0/kubeconfig`, `1 passed, 4 warnings in
  1071.29s (0:17:51)`) checked the reservation only when the lease had not expired. The
  check was made unconditional and the test was run again (the session above).
- Earlier failing attempts, each stopped and its vCluster deleted:
  - 09:43Z (`pytest-27031401-105e-4a44-b624-117df2ce80b0`): `psql` in the PostgreSQL pod
    had no password; the Bitnami image sets `POSTGRES_PASSWORD_FILE`, not
    `POSTGRES_PASSWORD`.
  - 09:49Z (`pytest-3e737fe3-a0f1-47a5-8efd-de2b2ddd5103`): restore c resumed at
    `finalize` and the step "Run the Velero restore" that attempt 1 opened stayed
    `RUNNING`. The handler now ends the steps an interrupted attempt left running
    (`VeleroRestoreRun.end_steps_of_earlier_attempt`). In the same run, restore a resumed
    at `wait_namespace_gone`, not `create_restore`, because the new agent claimed the
    operation before the namespace was gone.
  - 10:07Z (`pytest-a2caff8c-abab-4c63-9263-b0e854d12d62`): with the agent scaled to 0,
    the namespace of restore a never went away, because the agent's operator must remove
    its finalizer from the StyrminDeployment. The test now waits until the test's own
    finalizer is the only one left before it stops the agent.
- Not run: the `[ui-chromium]` variant. The test is `api_only`, and the `ui` matrix cell
  of `shard_agent_recovery` stays excluded in `.github/workflows/ci.yml`.

## T086 to T091: the agent without Prefect code (chunk 14)

The agent-side Prefect flows, the Prefect primitives, the USER catalogue entries and
the agent's Prefect worker are removed, and the server runs the `user-work-pool`
cutover at start. The deploy, upgrade and backup tests were run again on that code.

### Deploy and upgrade

- Node ids:
  - `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]`
  - `backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]" "backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium]" "backend/tests/e2e/test_backup_restore.py::test_backup_and_restore_lifecycle[api-chromium]" -v -s --pdb`
- Session: started 2026-12-21T11:31:17Z, vCluster
  `pytest-8e3e96e0-d65a-4729-ba57-a6516736fa73`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-201/vcluster0/kubeconfig`. Results, as pytest wrote them:
  - `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium] PASSED`
  - `backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium] PASSED`
- The third test of that session failed with `The backup should show the application
  version it was taken at, got '0.2.0'`. `test_upgrade_simple_app` upgrades the shared
  session deployment `deployed_simple_app` to 0.2.0 in place, and the backup test uses the
  same deployment and expects 0.1.0. The two tests run in different CI shards
  (`shard_general`, `shard_backup`), so they never share a session in CI. The backup test
  was run again alone (below). The session was stopped and its vCluster deleted.
- Checks made on that cluster while pytest was paused:
  - In the agent pod, `python -c "import sys, styrmin_backend.entrypoint.combined; ..."`
    listed no `prefect` module (`[]`). The agent's command is `styrmin agent start`.
  - Deleting the agent pod took 1.5 s. The agent's log ends with `Signal SIGTERM is
    received. Operator is stopping.`, `Status reporter stopped` and `Operation loop
    stopped`, and has no `AttributeError`.
  - The server's `task-manager-setup` flow, which now runs the cutover first, finished
    `Completed()` on a fresh install.

### Backup

- Node id: `backend/tests/e2e/test_backup_restore.py::test_backup_and_restore_lifecycle[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_backup_restore.py::test_backup_and_restore_lifecycle[api-chromium]" -v -s --pdb`
- Session: 2026-12-21T11:43:40Z to 2026-12-21T11:51Z, vCluster
  `pytest-8320d5cf-c6a7-40c6-8c0a-b981ee4a24c1`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-202/vcluster0/kubeconfig`. Result:
  `1 passed, 5 warnings in 438.73s (0:07:18)`.
  - `backend/tests/e2e/test_backup_restore.py::test_backup_and_restore_lifecycle[api-chromium] PASSED`
- Not run: the `[ui-chromium]` variants.

## Chunk 15 (T092 to T097): chart values, agent access to Prefect, agent API auth, capacity

### Agent install after the chart changes, and T095 (agent API auth)

- Node ids:
  - `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]` (the agent
    chart without `agent.workPool`, `agent.prefectApiUrl` and `PREFECT_API_URL` installs and
    the agent deploys an application)
  - `backend/tests/e2e/test_agent_auth.py::test_agent_api_refuses_anonymous_and_wrong_token_callers[api-chromium]`
  - `backend/tests/e2e/test_agent_auth.py::test_agent_token_with_a_wrong_protocol_header_gets_426[api-chromium]`
- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium]" "backend/tests/e2e/test_agent_auth.py::test_agent_api_refuses_anonymous_and_wrong_token_callers[api-chromium]" "backend/tests/e2e/test_agent_auth.py::test_agent_token_with_a_wrong_protocol_header_gets_426[api-chromium]" "backend/tests/e2e/test_agent_without_prefect_access.py::test_agent_work_succeeds_without_prefect_access[api-chromium]" ... -v -s --pdb`
- Session: started 2026-12-21T12:08:24Z, vCluster
  `pytest-5fc73d72-5110-4804-9b65-4dc4883e2a2d`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-205/vcluster0/kubeconfig`. Results, as pytest wrote them:
  - `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium] ... PASSED`
  - `backend/tests/e2e/test_agent_auth.py::test_agent_api_refuses_anonymous_and_wrong_token_callers[api-chromium] ... PASSED`
  - `backend/tests/e2e/test_agent_auth.py::test_agent_token_with_a_wrong_protocol_header_gets_426[api-chromium] ... PASSED`
  - The fourth test failed in its own probe (see T094 below); the session was stopped and
    its vCluster deleted.
- What the auth test observed, from the agent pod to `http://styrmin-server:8000`
  (`STYRMIN_URL_API`): 16 entry points (the 11 agent API fields, `reportPodStatuses`,
  `reportDeploymentStatuses`, `environments`, `callback` and
  `GET /deployments/{id}/context`), each sent without a token and with a random wrong
  token, 32 requests. Every GraphQL request got HTTP 200 with one error, code
  `UNAUTHENTICATED`, and no data; the REST route got HTTP 401 both times. With the agent's
  own token and the header `X-Styrmin-Agent-Protocol: 0`, and without the header, all 32
  requests got HTTP 426 with `AGENT_PROTOCOL_MISMATCH`.
- An earlier session at 2026-12-21T12:03Z (vCluster
  `pytest-9783184d-89cc-4594-b74a-791d5494efd2`, `/tmp/pytest-of-ubuntu/pytest-204/vcluster0/kubeconfig`)
  passed the same three nodes, then failed the fourth on a test bug
  (`V1ServiceSpec.cluster_i_ps`); it was stopped and its vCluster deleted.

### T094 (agent work without Prefect access) and T096 (two upgrades at full capacity)

- Node ids:
  - `backend/tests/e2e/test_agent_without_prefect_access.py::test_agent_work_succeeds_without_prefect_access[api-chromium]`
  - `backend/tests/e2e/test_deployment_timeline.py::test_deployment_timeline_has_entries[api-chromium]`
    (an existing `shard_general` test, run after T094 in the same session; it uses the
    shared `deployed_simple_app`)
  - `backend/tests/e2e/test_concurrent_upgrades_full_capacity.py::test_two_upgrades_at_full_capacity_and_a_refused_restore[api-chromium]`
- Final command: `sleep infinity | uv run pytest "backend/tests/e2e/test_agent_without_prefect_access.py::test_agent_work_succeeds_without_prefect_access[api-chromium]" "backend/tests/e2e/test_deployment_timeline.py::test_deployment_timeline_has_entries[api-chromium]" "backend/tests/e2e/test_concurrent_upgrades_full_capacity.py::test_two_upgrades_at_full_capacity_and_a_refused_restore[api-chromium]" -v -s --pdb`
- Final session: 2026-12-21T12:59:00Z to 2026-12-21T13:12:24Z, vCluster
  `pytest-25b9ad2a-95fb-4306-bb45-d5312834b199`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-208/vcluster0/kubeconfig`. Result:
  `3 passed, 4 warnings in 813.40s (0:13:33)`.
  - `backend/tests/e2e/test_agent_without_prefect_access.py::test_agent_work_succeeds_without_prefect_access[api-chromium] ... PASSED`
  - `backend/tests/e2e/test_deployment_timeline.py::test_deployment_timeline_has_entries[api-chromium] PASSED`
  - `backend/tests/e2e/test_concurrent_upgrades_full_capacity.py::test_two_upgrades_at_full_capacity_and_a_refused_restore[api-chromium] ... PASSED`
- The session before it (2026-12-21T12:31:57Z to 12:58:28Z, vCluster
  `pytest-b12e33eb-8a4d-450f-a81c-e3a090cca454`, kubeconfig
  `/tmp/pytest-of-ubuntu/pytest-207/vcluster0/kubeconfig`) passed the same three nodes and
  also `backend/tests/e2e/test_deployments_apply.py::test_apply_creates_updates_then_noops[api-chromium] PASSED`
  (an existing `shard_apply` test, run after T096): `4 passed, 4 warnings in 1599.34s
  (0:26:39)`. After it, the cleanup of the two new tests was changed to wait on the delete
  task instead of polling `deployments.get` until "not found" (which waits the full
  300 s per deployment because a deleted deployment is still returned), and the final
  session above was run.

What T094 shows:

- The agent container has no Prefect setting and its modules import no Prefect module in
  the agent image (probe in the agent pod: `prefect_env` and `prefect_modules` both
  empty). Kubernetes still adds `PREFECT_SERVER_SERVICE_*` and `PREFECT_SERVER_PORT*`
  service-link variables for the `prefect-server` Service to every pod of the namespace;
  they are addresses, not Prefect settings, and the probe leaves them out.
- The agent chart's NetworkPolicy has no rule for the Prefect server, and the test
  installs `e2e-agent-deny-prefect`, which admits egress to every address except the
  Prefect Service and pod addresses.
- The vCluster runs flannel, which does not enforce NetworkPolicies. After the work, the
  test opened one connection from the agent pod to `prefect-server.styrmin.svc:4200` and
  it connected (`agent pod to Prefect with the chart NetworkPolicy in place: connected`).
  So on this cluster the NetworkPolicy is not what keeps the agent away from Prefect. The
  proof is the socket watch: the agent pod's `/proc/net/tcp` and `/proc/net/tcp6` were
  read every second during create, update, backup, upgrade with hooks (stop and start
  child tasks), runJob, restore and a storage location assign, key change and unassign:
  `275 samples, 0 failed, remote endpoints seen: [('10.96.0.1', 443), ('10.99.236.156', 8000)]; Prefect addresses: ['10.111.127.77', '10.244.0.10']`.
  The agent pod connected only to the Kubernetes API and the Styrmin API, and its
  container did not restart.
- runJob prerequisites: the Job of a runJob task sets `runtimeClassName` to the cluster's
  runtime class (`default` unless the cluster sets one) and requires a pod labelled
  `helm.neo4j.com/pod_category=neo4j-instance` on the same node. Both come from the
  former Prefect flow. The E2E cluster has no RuntimeClass `default` and simple-app has no
  Neo4j pod, so in the session started at 2026-12-21T12:15:14Z (vCluster
  `pytest-318debc7-a618-4a21-b9bb-7301203c98be`, `/tmp/pytest-of-ubuntu/pytest-206/vcluster0/kubeconfig`)
  the runJob task stayed RUNNING with `pod rejected: RuntimeClass "default" not found`.
  The test now creates the RuntimeClass `default` (handler `runc`) when the cluster has
  none and a stand-in pod with the Neo4j label for the runJob step, and removes both.

What T096 shows (agent operations of the final session, epoch seconds):

- The two `UPGRADE_INSTANCE` operations ran one after the other with
  `STYRMIN_AGENT_MAX_CONCURRENT_OPERATIONS=1`: 1797858606.47 to 1797858638.95, then
  1797858640.61 to 1797858675.78.
- The four child `UPDATE_INSTANCE` operations (stop and start of each hook,
  `counts_toward_capacity` false) ran inside their upgrade's operation, while the one slot
  was taken: 1797858614.50, 1797858636.60, 1797858646.66, 1797858674.90.
- The restore of the first deployment's backup, asked for while its upgrade ran, was
  refused with `DEPLOYMENT_BUSY`, `holder_kind` `task`, `holder_id` the upgrade task id and
  `work` `upgrade_instance`, and `listRestores` for the backup stayed empty.
- Not run: the `[ui-chromium]` variants. The three new tests are `api_only`.

## T098: the complete E2E suite on this branch, all shards (chunk 16)

Every CI shard ran with the `api` entrypoint, one shard at a time, each in its own
pytest session and vCluster. The command copies the CI step
(`.github/workflows/ci.yml`, "Run E2E tests"), which selects the entrypoint with `-k`,
and adds `-s --pdb`:

```text
sleep infinity | uv run pytest -v -s --pdb -m "ci and shard_<shard>" -k "api-chromium" backend/tests/e2e
```

(The runs fed pdb from a FIFO held open by `sleep infinity` instead of a pipe, so that
pytest could be resumed with `c` or ended with `q` after an inspection.)

Not run locally: the `[ui-chromium]` variants of every shard. CI runs them.

Local vCluster setting: from the `configuration` shard on, `backend/tests/conftest.py`
passed the eviction values of "Local vCluster override used from chunk 10 on" to
`vcluster create` (edit not committed). The first `infrahub` session failed because the
host disk reached 86 % and the kubelet evicted the Styrmin pods (below). The `general`,
`env`, `compute`, `backup`, `env_backup` and first `infrahub` sessions ran without the
override.

### Final result per shard

| Shard | Session (UTC) | vCluster | Kubeconfig | pytest summary |
|-------|---------------|----------|------------|----------------|
| general | 2026-12-21T17:29:41Z to 17:50:56Z | `pytest-1c58ab3e-bd79-42e8-a352-b216d8bec597` | `/tmp/pytest-of-ubuntu/pytest-226/vcluster0/kubeconfig` | `29 passed, 11 skipped, 207 deselected, 14 warnings in 1272.66s (0:21:12)` |
| env | 2026-12-21T16:19:45Z to 16:30:56Z | `pytest-9d6acec4-f341-444e-9343-d565d29fda23` | `/tmp/pytest-of-ubuntu/pytest-221/vcluster0/kubeconfig` | `10 passed, 2 skipped, 235 deselected, 6 warnings in 667.71s (0:11:07)` |
| compute | 2026-12-21T16:30:56Z to 16:43:58Z | `pytest-72cc5cbd-fc29-44dd-8310-4796c04a4143` | `/tmp/pytest-of-ubuntu/pytest-222/vcluster0/kubeconfig` | `7 passed, 1 skipped, 239 deselected, 9 warnings in 780.38s (0:13:00)` |
| backup | 2026-12-21T14:22:51Z to 14:46:11Z | `pytest-9447a2b5-f72c-47a8-a9d2-203e5a958cfc` | `/tmp/pytest-of-ubuntu/pytest-214/vcluster0/kubeconfig` | `7 passed, 240 deselected, 8 warnings in 1397.48s (0:23:17)` |
| env_backup | 2026-12-21T14:46:12Z to 14:57:00Z | `pytest-dd0129dc-8a20-4ac5-8a3e-ecf28723b097` | `/tmp/pytest-of-ubuntu/pytest-215/vcluster0/kubeconfig` | `2 passed, 245 deselected, 6 warnings in 646.10s (0:10:46)` |
| infrahub | 2026-12-21T17:16:23Z to 17:29:41Z | `pytest-a4097cd8-f4d2-4921-81fc-f5766f6462e7` | `/tmp/pytest-of-ubuntu/pytest-225/vcluster0/kubeconfig` | `5 passed, 1 skipped, 241 deselected, 8 warnings in 795.65s (0:13:15)` |
| configuration | 2026-12-21T16:43:58Z to 16:58:54Z | `pytest-0e847090-440a-4b8f-843b-18b6a7df07db` | `/tmp/pytest-of-ubuntu/pytest-223/vcluster0/kubeconfig` | `10 passed, 12 skipped, 225 deselected, 5 warnings in 892.85s (0:14:52)` |
| apply | 2026-12-21T15:24:06Z to 15:37:29Z | `pytest-d9701f89-39f5-4ebf-bbea-ba439eb36aec` | `/tmp/pytest-of-ubuntu/pytest-218/vcluster0/kubeconfig` | `7 passed, 240 deselected, 5 warnings in 799.64s (0:13:19)` |
| task_steps | 2026-12-21T16:58:54Z to 17:16:23Z | `pytest-06eb8b2e-c8e5-4ff6-922d-fec907ae759c` | `/tmp/pytest-of-ubuntu/pytest-224/vcluster0/kubeconfig` | `7 passed, 240 deselected, 4 warnings in 1046.27s (0:17:26)` |
| agent_recovery | 2026-12-21T17:51:05Z to 18:05:17Z | `pytest-fc356456-62c4-454f-bee8-c4af1039b2f9` | `/tmp/pytest-of-ubuntu/pytest-227/vcluster0/kubeconfig` | `1 passed, 246 deselected, 4 warnings in 849.67s (0:14:09)` |

The skipped tests are marked `ui_only`, so they skip under `[api-chromium]`, or carry a
`pytest.mark.skip` marker that the base commit `1cf77673` already has. The `general`, `env`, `compute`,
`configuration`, `task_steps` and `infrahub` rows are the second session of the shard,
after the fixes below, and the `agent_recovery` row is the second session, run again
without a change. Each fix was made in test code only.

### First sessions that failed, and the cause of each failure

1. `general`, 2026-12-21T13:16:07Z to 13:40:26Z, vCluster
   `pytest-1151fd7a-62bb-484f-9a18-e89862817d3e`,
   `/tmp/pytest-of-ubuntu/pytest-210/vcluster0/kubeconfig`:
   `1 failed, 28 passed, 11 skipped, 207 deselected, 14 warnings in 1455.95s (0:24:15)`.
   - `test_delete_deployment_api[api-chromium]` failed with `The dedicated ingress
     controller is being removed. Retry once the removal completes.`
   - Cause, from this branch: `test_agent_without_prefect_access.py` (T094) deletes its
     deployment, the last application of the shared scenario environment, so Styrmin
     removes the environment's ingress controller. The test after it in the session
     created a deployment at 13:24:03, while the controller was still being removed
     (deleted at 13:24:27).
   - Fix: a new helper, `wait_for_ingress_teardown` in `backend/tests/e2e/conftest.py`,
     waits until no deployment of the environment is `deleting`. The cleanup of
     `test_agent_without_prefect_access.py` and of
     `test_concurrent_upgrades_full_capacity.py`, which also deletes deployments of the
     scenario environment, calls it.
   - Check: the three tests in the failing order (2026-12-21T13:40:49Z to 13:52:55Z,
     vCluster `pytest-af268500-1ee3-457b-9110-c66fa8c5be29`,
     `/tmp/pytest-of-ubuntu/pytest-211/vcluster0/kubeconfig`):
     `3 passed, 1 skipped, 4 deselected, 4 warnings in 723.08s (0:12:03)`, then the full
     shard (table).
2. `env`, 2026-12-21T13:54:05Z to 14:09:09Z, vCluster
   `pytest-1e2520e0-54c0-4446-b6c1-b0a8b383298d`,
   `/tmp/pytest-of-ubuntu/pytest-212/vcluster0/kubeconfig`:
   `1 failed, 9 passed, 2 skipped, 235 deselected, 6 warnings in 901.15s (0:15:01)`.
   - `test_deployment_env_vars.py::test_back_to_back_updates_keep_the_newest_config[api-chromium]`
     failed: the second update was refused with `The deployment is busy: task ...
     (update_instance) is in progress on it.`
   - Cause, from this branch: the test expected two updates sent one after the other to
     be accepted, the first ending `SUPERSEDED`. FR-022 (research R4) now refuses the
     second one while the first runs.
   - Fix: the test now checks the refusal (`DEPLOYMENT_BUSY`, `holder_kind` `task`,
     `holder_id` the first update's task, `work` `update_instance`, no task created),
     waits for the first update, sends the second again, and still checks that the
     StyrminDeployment and the pod end with `LOG_LEVEL=debug`. Both tasks end
     `SUCCEEDED`.
3. `compute`, 2026-12-21T14:09:09Z to 14:22:51Z, vCluster
   `pytest-a1b369c8-fd8d-4a2e-9ea3-cd680ffc11be`,
   `/tmp/pytest-of-ubuntu/pytest-213/vcluster0/kubeconfig`:
   `1 failed, 6 passed, 1 skipped, 239 deselected, 9 warnings in 820.04s (0:13:40)`.
   - `test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium]` failed: the
     deployment update expected to fail with `VALIDATION_ERROR` failed with
     `DEPLOYMENT_BUSY` instead.
   - Cause, from this branch: the fixture `_environment_requires_linux_nodes` updates the
     environment, which redeploys the environment's deployment (task `update_instance`
     created at 14:20:07, ended at 14:20:15), and the test updated the deployment before
     that redeploy ended.
   - Fix: the fixture waits for the redeploy that each environment update starts on each
     running deployment of the environment, at setup and at teardown.
4. `infrahub`, 2026-12-21T14:57:00Z to 15:12:22Z, vCluster
   `pytest-d0d79879-cc99-4946-95b3-d6dc68cc6e19`,
   `/tmp/pytest-of-ubuntu/pytest-216/vcluster0/kubeconfig`:
   `1 failed, 1 passed, 1 skipped, 241 deselected, 5 warnings in 919.74s (0:15:19)`.
   - `test_infrahub_backup_restore.py::test_infrahub_enterprise_backup_and_restore_lifecycle[api-chromium]`
     failed with `assert 'failed' == 'completed'` for the backup.
   - Cause, host: the host disk reached 86 %, the vCluster node got
     `node.kubernetes.io/disk-pressure` from 15:02:01, and the kubelet evicted Velero,
     Garage, Prefect, the source-controller, the git server and the Infrahub pods
     (`The node was low on resource: ephemeral-storage`). `docker builder prune -f` and
     `uv cache prune` brought the disk to 81 %. The session was ended and the shard ran
     again with the eviction override (table).
5. `configuration`, 2026-12-21T15:12:22Z to 15:24:06Z, vCluster
   `pytest-d25d226d-3d72-436b-ae40-863f011645db`,
   `/tmp/pytest-of-ubuntu/pytest-217/vcluster0/kubeconfig`:
   `1 failed, 9 passed, 12 skipped, 225 deselected, 5 warnings in 701.06s (0:11:41)`.
   - `test_deployment_container_overrides.py::test_us4_invalid_overrides_rejected[api-chromium]`
     failed: the update that restores a healthy state was refused with `DEPLOYMENT_BUSY`.
   - Cause, from this branch: the update accepted just before it (an empty-string
     command element) was still running (task created at 15:17:29, ended `SUCCESS` at
     15:17:36).
   - Fix: the test waits for the accepted update's task before it sends the next update.
6. `task_steps`, 2026-12-21T15:37:29Z to 15:53:37Z, vCluster
   `pytest-7b4e401e-fc31-4319-bfc4-efd08b7f2d69`,
   `/tmp/pytest-of-ubuntu/pytest-219/vcluster0/kubeconfig`:
   `1 failed, 3 passed, 240 deselected, 4 warnings in 965.96s (0:16:05)` (the session was
   ended with `q` after the first failure, so the last three tests of the shard did not
   run in it).
   - `test_task_steps.py::test_prerequisite_failure_shows_attempts[api-chromium]` failed:
     `Deployment ... did not reach 'running' after 300.0s (status: failed)`.
   - Cause, from this branch: the two tests before it fail an upgrade on purpose in their
     core hook. The core hook now runs before the upgrade writes the target to the cluster
     (research R8; before, the target was written first). So the StyrminDeployment keeps
     the previous instance and reports `Running`, the deployment's active instance is the
     target that was never applied, and the server ignores the report (stale-instance
     guard: `reported instance ebe3f0ec-... does not match active instance 5eacae99-...`).
     The deployment stays `failed` until the next change. On the base branch the target
     was applied before the hook, so the deployment returned to `running` and the test
     passed in CI (job 154160068075, 2026-12-17).
   - Fix: the helper `_upgrade_hook_failure` upgrades the deployment back to `0.1.0`
     after the failed upgrade and waits for it to run, so each test of the module starts
     from a running deployment.
   - Behaviour to note: after an upgrade whose core hook fails, a deployment now shows
     `failed` while its pods keep running the previous version, until the next change.
7. `agent_recovery`, 2026-12-21T15:53:37Z to 16:19:44Z, vCluster
   `pytest-f8e163ef-303c-4fe4-bde6-82c416b14a18`,
   `/tmp/pytest-of-ubuntu/pytest-220/vcluster0/kubeconfig`:
   `1 failed, 246 deselected, 4 warnings in 1564.69s (0:26:04)`.
   - `test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium]`
     failed at stage c of the restore resumes: `the Velero Restore completing not reached
     within 600s`.
   - What Velero recorded: the Restore created while Velero was scaled to 0 ended
     `FailedValidation` with `The BSL styrmin-bsl-ebcb3d78-... is unavailable, cannot
     retrieve the backup`. Velero started at 16:07:00, the Restore is dated 16:06:56, and
     Velero validated the storage location only after it had checked the Restore. The
     storage location was `Available` when inspected afterwards.
   - The same test, run again alone and unchanged, passed (table). The failure comes from
     the order in which a starting Velero checks a pending Restore and its storage
     location, not from a change of this branch. It is recorded as a flaky failure; the
     test may fail again in CI for the same reason.

### PASSED lines of the new and modified E2E tests of this feature

Files: the test files in `git diff --name-only 1cf77673..HEAD -- backend/tests/e2e`, plus
the four files this chunk changed (`test_deployment_env_vars.py`, `test_pod_scheduling.py`,
`test_deployment_container_overrides.py`, `test_task_steps.py`). Each line is from the
final session of its shard (table above).

With `-s`, the output of a test can sit between its node id and the result word, so each
line below joins the node id and the result word that pytest wrote for it.

- `backend/tests/e2e/test_agent_auth.py::test_agent_api_refuses_anonymous_and_wrong_token_callers[api-chromium] PASSED`
- `backend/tests/e2e/test_agent_auth.py::test_agent_token_with_a_wrong_protocol_header_gets_426[api-chromium] PASSED`
- `backend/tests/e2e/test_agent_without_prefect_access.py::test_agent_work_succeeds_without_prefect_access[api-chromium] PASSED`
- `backend/tests/e2e/test_deploy_app.py::test_deploy_simple_app[api-chromium] PASSED`
- `backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium] PASSED`
- `backend/tests/e2e/test_deploy_app.py::test_deployment_records_created_by[api-chromium] PASSED`
- `backend/tests/e2e/test_deploy_app.py::test_deployed_service_external_url_includes_port[api-chromium] PASSED`
- `backend/tests/e2e/test_deploy_app.py::test_styrmin_driver_matches_helm_release[api-chromium] PASSED`
- `backend/tests/e2e/test_deploy_app.py::test_driver_load_errors_reach_the_client_with_the_message_of_styrmin_driver[api-chromium-missing-action-VALIDATION_ERROR-Missing entrypoint for action upgrade: upgrade_missing-metadata0] PASSED`
- `backend/tests/e2e/test_driver_version_reselection.py::test_driver_version_reselection[api-chromium] PASSED`
- `backend/tests/e2e/test_driver_version_reselection.py::test_drivers_of_one_repository_keep_their_own_actions[api-chromium] PASSED`
- `backend/tests/e2e/test_local_driver_actions.py::test_local_driver_actions_run_on_create_and_upgrade[api-chromium] PASSED`
- `backend/tests/e2e/test_local_driver_actions.py::test_the_agent_runs_the_actions_stored_at_load[api-chromium] PASSED`
- `backend/tests/e2e/test_local_driver_actions.py::test_a_second_upgrade_replaces_the_job_of_the_first[api-chromium] PASSED`
- `backend/tests/e2e/test_deploy_app.py::test_driver_load_errors_reach_the_client_with_the_message_of_styrmin_driver[api-chromium-retired-filter-RETIRED_TEMPLATE_FILTER-values.j2.yml line 2 calls the 'component_command' template filter, which was removed-metadata1] PASSED`
- `backend/tests/e2e/test_deployment_env_vars.py::test_component_env_var_merges_into_chart_env[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_env_vars.py::test_us1_deployment_level_env_var[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_env_vars.py::test_back_to_back_updates_keep_the_newest_config[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_env_vars.py::test_us2_environment_level_env_var_propagates_to_all_deployments[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_env_vars.py::test_us3_per_component_env_var_overrides_deployment_level[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_env_vars.py::test_us4_driver_env_var_docs_surfaced_via_graphql[api-chromium] PASSED`
- `backend/tests/e2e/test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium] PASSED`
- `backend/tests/e2e/test_pod_scheduling.py::test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium] PASSED`
- `backend/tests/e2e/test_backup_restore.py::test_backup_and_restore_lifecycle[api-chromium] PASSED`
- `backend/tests/e2e/test_backup_restore.py::test_restore_lifecycle_transitions[api-chromium] PASSED`
- `backend/tests/e2e/test_backup_restore.py::test_restore_failure_marks_failed_not_indefinite[api-chromium] PASSED`
- `backend/tests/e2e/test_backup_restore.py::test_restore_of_removed_velero_backup_fails_velero_step[api-chromium] PASSED`
- `backend/tests/e2e/test_backup_restore.py::test_renamed_bsl_cluster_objects_follow_the_location_id[api-chromium] PASSED`
- `backend/tests/e2e/test_backup_upgrade_restore_isolation.py::test_backup_upgrade_restore_leaves_another_deployment_unchanged[api-chromium] PASSED`
- `backend/tests/e2e/test_backup_restore.py::test_environment_backup_and_restore_lifecycle[api-chromium] PASSED`
- `backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[api-chromium] PASSED`
- `backend/tests/e2e/test_agent_upgrade_previous_target.py::test_upgrade_hook_runs_commands_as_the_previous_and_the_target_version[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_container_overrides.py::test_us1_override_args_on_server[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_container_overrides.py::test_us2_command_independent_of_args[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_container_overrides.py::test_us3_set_and_clear_command_and_args[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_container_overrides.py::test_us4_invalid_overrides_rejected[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_image_override.py::test_scale_server_and_singleton_guard[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_image_override.py::test_create_with_replica_override[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_image_override.py::test_override_then_clear[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_image_override.py::test_override_with_version_change_reaches_upgrade_job[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_image_override.py::test_token_follows_upgrade_and_action_job[api-chromium] PASSED`
- `backend/tests/e2e/test_deployment_image_override.py::test_misnamed_container_never_added[api-chromium] PASSED`
- `backend/tests/e2e/test_concurrent_upgrades_full_capacity.py::test_two_upgrades_at_full_capacity_and_a_refused_restore[api-chromium] PASSED`
- `backend/tests/e2e/test_malicious_action_contained.py::test_hostile_hooks_fail_and_leave_another_deployment_unchanged[api-chromium] PASSED`
- `backend/tests/e2e/test_task_steps.py::test_hook_action_error_shows_failed_step[api-chromium] PASSED`
- `backend/tests/e2e/test_task_steps.py::test_command_output_on_failed_step[api-chromium] PASSED`
- `backend/tests/e2e/test_task_steps.py::test_prerequisite_failure_shows_attempts[api-chromium] PASSED`
- `backend/tests/e2e/test_task_steps.py::test_update_recreates_a_missing_namespace[api-chromium] PASSED`
- `backend/tests/e2e/test_task_steps.py::test_pod_statuses_name_scheduling_and_init_container_failures[api-chromium] PASSED`
- `backend/tests/e2e/test_task_steps.py::test_helmrelease_failure_shows_fluxcd_reason[api-chromium] PASSED`
- `backend/tests/e2e/test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium] PASSED`

Skipped in these sessions, because they are `ui_only` or carry a skip marker of the base
commit:

- `backend/tests/e2e/test_deploy_app.py::test_environment_views_hide_ingress_controller[api-chromium] SKIPPED`
- `backend/tests/e2e/test_driver_version_reselection.py::test_drivers_list_caps_long_histories[api-chromium] SKIPPED`
- `backend/tests/e2e/test_deployment_env_vars.py::test_us5_orphan_visible_across_driver_upgrade[api-chromium] SKIPPED`

## T107: quickstart checks after chunk 17 (chunk 18)

### Sections 2 and 3: E2E journeys

Not run again. `git diff --stat 7bf3ffee..HEAD` at the start of chunk 18 lists only Markdown files and `docs/sidebars.ts` (chunk 17: documentation, ADRs and changelog fragments), so no code ran by the E2E tests changed after the T098 runs. The T098 section above is the evidence for every journey of quickstart sections 2 and 3. Chunk 18 changed only `tasks/benchmarks/agent_baseline.py`, `tasks/__init__.py` and their unit test, which no E2E test imports.

### Section 1 and the static checks

Run on 2026-12-21 on commit `6a170294` plus the chunk 18 changes:

- `uv run styrmin export graphql-schema schema.graphql && uv run invoke generate`: no diff.
- `uv run invoke format lint`: passed.
- `uv run invoke validate-graphql`: `300/300 .graphql files passed validation.`
- `uv run invoke test` (finished 2026-12-21T18:31:55Z): `6460 passed, 12 skipped, 10 warnings in 397.45s (0:06:37)`.
- `cd frontend && pnpm test`: passed (exit code 0).

### Section 4: manual checks

Run on the "after" vCluster of T106 (`pytest-e6042126-034e-4542-b7a5-7aff3b75d67a`, kubeconfig `/tmp/pytest-of-ubuntu/pytest-229/vcluster0/kubeconfig`), which the E2E session fixtures built from this branch, instead of the dev stack of `uv run invoke dev`. The agent Deployment there is `styrmin-styrmin-agent-agent`.

1. Agent environment (2026-12-21T18:30:18Z): `kubectl exec deploy/styrmin-styrmin-agent-agent -- env` has no `PREFECT_API_URL` and no `STYRMIN_TOKEN`. It has `STYRMIN_AGENT_TOKEN_FILE`. It also has the `PREFECT_SERVER_SERVICE_*` and `PREFECT_SERVER_PORT_*` variables that Kubernetes adds to every pod for each Service in the namespace (service links), because the server stack still runs a `prefect-server` Service there.
2. Unauthenticated requests (2026-12-21T18:30:18Z): `{ agentDeployments { id } }` without a token returned `"Authentication is required"` with code `UNAUTHENTICATED`; `GET /deployments/<id>/context` returned 401.
3. Upgrade of the bundled Infrahub deployment from the UI: not run. The vCluster ran only simple-app. The `[ui-chromium]` upgrade flow is in `test_deploy_app.py::test_upgrade_simple_app`, which CI runs; T098 ran the `infrahub` shard, including `test_agent_upgrade_previous_target.py`, with the `api` entrypoint.
4. Agent token rotation (2026-12-21T18:31:17Z): `kubectl patch secret styrmin-secrets` with a new `agent-token`, then `kubectl rollout restart` of `styrmin-server` and `styrmin-styrmin-agent-agent`. Afterwards the old token returned `UNAUTHENTICATED` for `{ agentDeployments { id } }` (with the header `X-Styrmin-Agent-Protocol: 1`), the new token returned both deployments, and the agent log showed `Status poll: 2 deployments, 4 pods, 2 CRD statuses reported` at 18:31:48 and 18:31:53, after the restart.

### Section 5: measurements

See [benchmarks.md](benchmarks.md) (T106).


## Review fixes batch 1

Run to check that the batch 1 review fixes (stale reservation holders, callback checks, cancelled flow runs, lease expiry on the agent, `INVALID_RESULT`, checkpoint retries, agent session refresh, credential redaction) did not break the agent and upgrade journeys. Both nodes ran in one pytest session with the `api` entrypoint.

- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium]" "backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium]" -v -s --pdb`
- Session started 2026-12-21T19:06:11Z (vCluster creation) and ended 2026-12-21T19:22:22Z.
- vCluster: `pytest-0b4945e0-d9c0-4ce9-bb1e-530c8750a1ab`, kubeconfig `/tmp/pytest-of-ubuntu/pytest-current/vcluster0/kubeconfig` (removed by the session fixture at the end).
- `backend/tests/e2e/test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium] PASSED`
- `backend/tests/e2e/test_deploy_app.py::test_upgrade_simple_app[api-chromium] PASSED`
- Summary line: `2 passed, 5 warnings in 970.38s (0:16:10)`

## Review fixes batch 2

Run to check the batch 2 review fixes: the check constraints on `agentoperation` and the `may_still_run` predicate that releases the deployment reservation (type H1, H2), and the restored check for issue #375 in `test_driver_version_reselection` (tests H2). That test now publishes a second build whose upgrade action prints a marker, pins the deployment back to the original build, and upgrades it to another application version and back; the output of each upgrade hook must be the original build's text without the marker. Both nodes ran in one pytest session with the `api` entrypoint.

- Command: `sleep infinity | uv run pytest "backend/tests/e2e/test_driver_version_reselection.py::test_driver_version_reselection[api-chromium]" "backend/tests/e2e/test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium]" -v -s --pdb`
- Session started 2026-12-21T19:32:00Z (vCluster creation at 19:32:02Z) and ended 2026-12-21T19:50:52Z. `test_driver_version_reselection[api-chromium]` passed at about 2026-12-21T19:39:47Z.
- vCluster: `pytest-08bb30aa-8be2-4c29-902a-6d0beb58c558`, kubeconfig `/tmp/pytest-of-ubuntu/pytest-current/vcluster0/kubeconfig` (removed by the session fixture at the end).
- `backend/tests/e2e/test_driver_version_reselection.py::test_driver_version_reselection[api-chromium] PASSED`
- `backend/tests/e2e/test_agent_replacement_recovery.py::test_agent_replacement_recovery[api-chromium] PASSED`
- Summary line: `2 passed, 5 warnings in 1130.17s (0:18:50)`
