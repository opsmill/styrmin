# Quickstart: validate the agent without Prefect

**Feature**: [spec.md](spec.md) · **Plan**: [plan.md](plan.md)

This guide lists the checks that show the feature works end to end. Each one names the requirement or success criterion it proves. The E2E tests create their own vCluster (`backend/tests/e2e/conftest.py`); they need only `docker` and `vcluster` on `PATH`.

## Prerequisites

```bash
uv sync
cd frontend && pnpm install && cd ..
uv run invoke format lint
uv run styrmin export graphql-schema schema.graphql && uv run invoke generate   # no diff expected after the change
```

## 1. Unit, propagation and functional tests

```bash
uv run invoke test
```

Expected: all tests pass. These suites show the following.

| Suite (planned path) | Shows |
| --- | --- |
| `backend/tests/unit/services/agent_operations/` | Claim with `SKIP LOCKED`, renewal, the lease rules, sweeper timing within 40 s (FR-018, SC-007) |
| `backend/tests/unit/services/agent_operations/test_recovery_decisions.py` | One case per row of the checkpoint tables in [contracts/operation-kinds.md](contracts/operation-kinds.md) (FR-026, FR-027) |
| `backend/tests/unit/services/test_deployment_reservation.py` | Racing inserts, the typed `DEPLOYMENT_BUSY` error with no side effects, children exempt (FR-022, FR-024) |
| `backend/tests/unit/agent/actions/test_monty_host.py` | Real Monty: the five bundled actions run, hostile probes are refused, limits terminate the action (FR-003, FR-007, FR-030) |
| `backend/tests/unit/agent/actions/test_component_profiles.py` | `previous` / `target` selection, an absent component, Secret references kept and a missing Secret refused (FR-009 to FR-016) |
| `backend/tests/unit/services/driver/test_action_load_checks.py` | Old-format drivers rejected with the action named (FR-031) |
| `backend/tests/unit/api/test_mutation_authz_coverage.py` | The allow-list holds only `login`, `logout`, `currentUser` and `ok` (FR-005) |
| `backend/tests/unit/api/graphql/test_agent_api_propagation.py` | Propagation for every new field ([`dev/guides/graphql-propagation-tests.md`](../../dev/guides/graphql-propagation-tests.md)) |
| `backend/tests/unit/agent/test_redaction.py` | No test credential appears in operation rows, steps or logs (FR-017, FR-019, SC-006) |

## 2. E2E journeys

Run each with `--pdb`, as [`AGENTS.md`](../../AGENTS.md) requires. In a non-interactive shell, prefix the command with `sleep infinity |`.

```bash
uv run pytest backend/tests/e2e/test_agent_upgrade_previous_target.py -v -s --pdb        # User Story 1
uv run pytest backend/tests/e2e/test_backup_upgrade_restore_isolation.py -v -s --pdb     # User Story 2
uv run pytest backend/tests/e2e/test_malicious_action_contained.py -v -s --pdb           # User Story 3, SC-004
uv run pytest backend/tests/e2e/test_agent_replacement_recovery.py -v -s --pdb           # User Story 4, SC-002, SC-007, SC-008
uv run pytest backend/tests/e2e/test_concurrent_upgrades_full_capacity.py -v -s --pdb    # FR-023, SC-009
uv run pytest backend/tests/e2e/test_agent_auth.py -v -s --pdb                          # FR-005, SC-005
uv run pytest backend/tests/e2e/test_agent_without_prefect_access.py -v -s --pdb        # FR-001, SC-001
```

Expected outcomes:

- **User Story 1**: the hook step output shows the `previous` command ran with version A's image and the `target` command with version B's image. The task shows the pre-hook, core-hook and post-hook steps as succeeded.
- **User Story 2**: after the restore, the known data reads back, the deployment reports version A, its active instance is the backup's instance, and the second deployment's resource versions are unchanged.
- **User Story 3**: every hostile hook fails its step with a refusal message. The second deployment is unchanged, and no Styrmin token appears in any step output.
- **User Story 4**: for each stage, the outcome matches the spec's interruption table. The Velero Backup and Restore are each created once, and the namespace is deleted once.

## 3. Existing suites on the new transport (SC-003)

```bash
uv run pytest backend/tests/e2e/test_deploy_app.py backend/tests/e2e/test_backup_restore.py \
  backend/tests/e2e/test_task_steps.py backend/tests/e2e/test_local_driver_actions.py \
  backend/tests/e2e/test_deployment_image_override.py backend/tests/e2e/test_infrahub_local_driver_actions.py -v -s --pdb
```

Expected: all pass. Together they cover create, update, upgrade, actions, Jobs, backups, restores, environment backup and clone, and backup storage locations (FR-002) for all five bundled drivers.

## 4. Manual checks on a dev stack

```bash
uv run invoke dev
```

1. Check that the agent pod has no `PREFECT_API_URL` and no `STYRMIN_TOKEN` in its environment: `kubectl exec deploy/styrmin-agent -- env`.
2. Check that `curl -s -X POST $STYRMIN/graphql -d '{"query":"{ agentDeployments { id } }"}'` returns an authentication error, and that `curl -s $STYRMIN/deployments/<id>/context` returns 401.
3. Upgrade the bundled Infrahub deployment from the UI, and read the hook step output on the task page.
4. Rotate the agent token by changing the `agent-token` key and restarting the server and the agent. Check that the old token is refused and the agent reconnects.

## 5. Measurements (R14)

```bash
uv run invoke benchmark-agent --output specs/agent-without-prefect/benchmarks.md
```

Run it on `develop` before the change (with `--latency-source prefect`) and on this branch after it. [benchmarks.md](benchmarks.md) lists the options and the results. No threshold applies.
