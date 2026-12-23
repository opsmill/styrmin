# Implementation report: spec 034, the server applies pending database migrations when it starts

- Feature: issue [#641](https://github.com/opsmill/styrmin/issues/641). Spec directory: `specs/034-startup-migrations/`.
- Base commit (HEAD at the start of the implementation): `fb31da23`. Head commit at the time of this report: `bc2645d5`. This report is committed after it.
- Run status: DONE. Every task is done; local-pass evidence has no missing row; the review ran in mode `command`.
- Wall-clock time: from 2026-12-16T15:51Z (chunk 1) to 2026-12-17T07:55Z (last test run), with pauses for the user's approvals.
- Commits: the user approved each commit; the chunk subagents did not commit (user rule), so the work of chunks 1 to 15 is in `44ed82d8`, and the code review fixes are in `bc2645d5`.

## 1. Chunk ledger

| # | Chunk (tasks.md phase) | Tasks | ✅ / ⚠️ / ❌ | Commit | Decisions and surprises flagged upward |
| --- | --- | --- | --- | --- | --- |
| 1 | Phase 1, Setup | T001–T002 | 2 / 0 / 0 | 44ed82d8 | `frontend/node_modules` was missing in the worktree; the subagent ran the documented `pnpm install` |
| 2 | Phase 2, Foundational | T003–T010 | 8 / 0 / 0 | 44ed82d8 | Test helpers compute the head at run time; one test (`test_sender.py`) fails on the base commit too |
| 3 | Phase 3, US1 (no E2E) | T011–T018 | 8 / 0 / 0 | 44ed82d8 | Critique finding E1 reproduced: the cached engine across two event loops fails with "Future attached to a different loop" |
| 4 | Phase 4, US2 (no E2E) | T021–T023 | 3 / 0 / 0 | 44ed82d8 | Rich wrapped long error lines without a terminal; `soft_wrap=True` |
| 5 | Phase 5, US3 | T026–T028 | 3 / 0 / 0 | 44ed82d8 | uvicorn with `--workers 2` restarted a failing process 78 times in 20 s: the pre-start migration is needed |
| 6 | Phase 6, US4 | T029–T031 | 3 / 0 / 0 | 44ed82d8 | Without the lock, two of three processes failed; the order lock → lock timeout is checked by a test |
| 7 | Phase 7, US5 (chart part) | T032–T033 | 2 / 0 / 0 | 44ed82d8 | `startupProbe: {}` does not remove the probe; only `null` does. Contract corrected |
| 8 | Phase 8, US6 | T036–T039 | 4 / 0 / 0 | 44ed82d8 | The ConfigMap value goes through a `dig` helper, so `--reuse-values` from an older chart renders `"true"` |
| 9 | Phase 9, US7 | T040–T041 | 2 / 0 / 0 | 44ed82d8 | — |
| 10 | Phase 10, US8 (+ FR-008 server start test) | T042–T043 | 2 / 0 / 0 | 44ed82d8 | Research R10 was wrong: the comparison does report foreign keys between the two tables that reference each other. Corrected |
| 11 | Phase 11, US9 | T044–T045 | 2 / 0 / 0 | 44ed82d8 | — |
| 12a | E2E, CI test | T019, T020, T034 (first part) | 2 / 0 / 0 | 44ed82d8 | `sleep infinity` exits at once on macOS (AGENTS.md recipe); `sleep 365d` used |
| 12b | E2E, local upgrade test | T024, T025, T034, T035 | 4 / 0 / 0 | 44ed82d8 | The test skips when a Styrmin release already exists in its cluster |
| 13 | Phase 12, documentation | T046–T052 | 7 / 0 / 0 | 44ed82d8 | `--reuse-values` from v0.2.6 renders no startup probe (documented, not fixed) |
| 14 | Phase 12, checks | T053–T055 | 3 / 0 / 0 | 44ed82d8 | No dependency added |
| 15a | Phase 12, quality gates (deslop, thermo-nuclear) | T056–T057 | 2 / 0 / 0 | 44ed82d8 | 5 findings fixed, 9 kept with a reason |
| 15b | Phase 12, quickstart in depth, E2E re-runs | T058–T059 | 2 / 0 / 0 | 44ed82d8 | One refused connection per rollout, also on v0.2.6 alone; the user decided on a separate issue |
| R | Code review and fixes, security review, PR description | T060–T062 | 3 / 0 / 0 | bc2645d5 | See section 5 |

## 2. Tasks not completed

None.

## 3. Local-pass evidence

Run A: `cd backend && uv run pytest -p no:cacheprovider -v -rf tests/unit/db/test_migrate_database.py tests/unit/db/test_migration_states.py tests/unit/db/test_migrations_match_models.py tests/unit/db/test_v0_2_6_baseline.py tests/unit/server/test_configure_logging.py tests/unit/test_helm_startup_migrations.py tests/unit/cli/test_config.py tests/unit/cli/test_db.py tests/unit/cli/test_server.py tests/unit/services/telemetry/test_server_startup.py`, at `bc2645d5`, from 2026-12-17T07:53:56Z to 07:55:17Z: `148 passed in 77.99s`, 0 failed. The rows list the tests that this change adds or modifies; the other tests of the changed files passed in the same run.

| Test id | Type | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
| --- | --- | --- | --- | --- | --- |
| `backend/tests/unit/cli/test_config.py::test_database_settings_migrate_on_start_is_off_when_the_environment_variable_is_false` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_config.py::test_database_settings_migrate_on_start_is_on_by_default` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_command_applies_every_pending_revision_whatever_the_start_setting` (4 cases) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (4/4); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_command_prints_the_migration_error_and_exits_1` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_command_says_nothing_was_applied_on_a_database_at_an_unknown_revision` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_init_with_config_file` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_migrate_brings_a_v0_2_6_database_to_the_head` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_migrate_changes_nothing_on_a_database_at_an_unknown_revision` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_migrate_refuses_a_database_created_before_v0_1_48` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_stamp_help_says_it_records_without_migrating_and_when_the_server_does_it` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_stamp_records_the_given_revision` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_stamp_with_config_file` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_stamp_without_a_revision_is_a_usage_error_and_records_nothing` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_server.py::test_server_start_exits_when_a_revision_fails` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | subprocess server start | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_server.py::test_server_start_logs_the_telemetry_line_then_migrates_before_uvicorn_starts` (1 case) | unit | run A | 2026-12-17T07:55:17Z | subprocess server start | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_server.py::test_server_start_migrates_then_serves_requests_in_one_process` (1 case) | unit | run A | 2026-12-17T07:55:17Z | subprocess server start | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_server.py::test_server_start_prints_the_migration_error_and_exits_1_before_uvicorn` (1 case) | unit | run A | 2026-12-17T07:55:17Z | subprocess server start | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_server.py::test_server_start_serves_requests_on_a_database_at_an_unknown_revision` (1 case) | unit | run A | 2026-12-17T07:55:17Z | subprocess server start | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_server.py::test_server_start_with_migration_off_exits_on_a_database_behind` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | subprocess server start | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_applies_a_revision_once_when_three_processes_start_together` (1 case) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_applies_every_revision_to_an_empty_database` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_applies_only_the_head_to_a_database_one_revision_behind` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_applies_the_revisions_after_the_one_it_records` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_changes_nothing_on_a_database_at_an_unknown_revision` (8 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (8/8); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_changes_nothing_on_a_database_at_the_head` (4 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (4/4); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_hides_the_parameters_of_a_failed_statement` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_reads_a_database_with_only_other_applications_tables_as_empty` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_reads_an_empty_version_table_as_no_recorded_revision` (4 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (4/4); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_records_v0_2_6_on_a_database_built_by_create_all` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_refuses_a_database_created_before_v0_1_48` (8 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (8/8); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_rolls_back_everything_when_a_revision_fails` (4 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (4/4); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_rolls_back_when_recording_v0_2_6_fails` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_stops_a_revision_that_waits_for_a_table_lock` (1 case) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_without_apply_refuses_a_database_behind_the_head` (6 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (6/6); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrate_database.py::test_migrate_database_without_apply_waits_for_the_migration_lock` (1 case) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migration_states.py::test_before_v0_1_48_has_no_v0_1_48_index_and_no_recorded_revision` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migration_states.py::test_behind_records_the_parent_of_the_head` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migration_states.py::test_empty_has_no_table` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migration_states.py::test_script_copy_applies_its_extra_revision_after_the_head` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migration_states.py::test_unknown_revision_beside_the_head_records_both` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migration_states.py::test_unknown_revision_records_a_revision_no_script_has` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migration_states.py::test_up_to_date_records_the_head` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migration_states.py::test_v0_2_6_has_the_v0_1_48_index_and_no_recorded_revision` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrations_match_models.py::test_comparison_reports_a_column_that_no_revision_adds` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrations_match_models.py::test_comparison_reports_a_foreign_key_between_the_tables_that_reference_each_other` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_migrations_match_models.py::test_revisions_build_the_schema_of_the_models` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | PostgreSQL 16 testcontainer and SQLite | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_v0_2_6_baseline.py::test_both_revisions_exist_in_the_script_directory` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_v0_2_6_baseline.py::test_the_backup_model_declares_the_v0_1_48_index` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/db/test_v0_2_6_baseline.py::test_the_v0_1_48_revision_is_an_ancestor_of_the_v0_2_6_revision` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/server/test_configure_logging.py::test_configure_logging_redacts_sensitive_fields` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/server/test_configure_logging.py::test_configure_logging_twice_adds_one_sink` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/services/telemetry/test_server_startup.py::test_app_start_does_not_log_the_telemetry_line_that_its_process_logged` (1 case) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/services/telemetry/test_server_startup.py::test_migrate_database_applies_revisions_as_the_setting_says` (2 cases) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (2/2); run summary `148 passed in 77.99s` |
| `backend/tests/unit/test_helm_startup_migrations.py::test_configmap_renders_migrate_on_start_as_a_quoted_boolean` (4 cases) | unit | run A | 2026-12-17T07:55:17Z | helm v4.3.0 | `PASSED` (4/4); run summary `148 passed in 77.99s` |
| `backend/tests/unit/test_helm_startup_migrations.py::test_configmap_renders_migrate_on_start_false_from_a_values_file` (1 case) | unit | run A | 2026-12-17T07:55:17Z | helm v4.3.0 | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/test_helm_startup_migrations.py::test_custom_startup_probe_values_are_rendered_as_given` (1 case) | unit | run A | 2026-12-17T07:55:17Z | helm v4.3.0 | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/test_helm_startup_migrations.py::test_liveness_and_readiness_probes_keep_their_values` (1 case) | unit | run A | 2026-12-17T07:55:17Z | helm v4.3.0 | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/test_helm_startup_migrations.py::test_null_startup_probe_renders_no_startup_probe` (1 case) | unit | run A | 2026-12-17T07:55:17Z | helm v4.3.0 | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/test_helm_startup_migrations.py::test_server_startup_probe_checks_health_for_at_least_600_seconds` (1 case) | unit | run A | 2026-12-17T07:55:17Z | helm v4.3.0 | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/cli/test_db.py::test_db_stamp_handles_error` (1 case, modified) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/unit/services/telemetry/test_server_startup.py::test_telemetry_line_comes_before_the_database_wait_and_the_id_after_the_schema` (1 case, modified) | unit | run A | 2026-12-17T07:55:17Z | n/a | `PASSED` (1/1); run summary `148 passed in 77.99s` |
| `backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision[api-chromium]` | e2e (CI, `shard_general`) | `sleep 365d \| uv run pytest "backend/tests/e2e/test_server_telemetry.py" "backend/tests/e2e/test_server_database_migrations.py::test_server_records_the_latest_revision" -v -s --pdb` | 2026-12-17, session 07:19:18Z, passed before teardown at 07:22:44Z | vCluster `pytest-d469508c-395f-459a-b986-5b5873ac34c2`, kubeconfig `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-172/vcluster0/kubeconfig` | `PASSED`; `2 passed, 2 skipped, 6 warnings in 207.67s` |
| `backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions` | e2e (local only) | `sleep 365d \| uv run pytest "backend/tests/e2e/test_server_database_migrations.py::test_helm_upgrade_from_v0_2_6_applies_the_revisions" -v -s --pdb` | 2026-12-17T07:28:25Z (session 07:23:18Z) | vCluster `pytest-1b311c4e-5af9-4327-8822-958cb9db2c25`, kubeconfig `/var/folders/h8/b5b4gccj4h5c0sjlqjymm1y40000gq/T/pytest-of-Simon/pytest-173/vcluster0/kubeconfig` | `PASSED`; `1 passed, 3 warnings in 310.40s` |

## 4. Review findings

Review mode: command (/code-review)

The repository's `code-review` skill ran in a subagent that did not write the change, on `653c41fe..44ed82d8`; it has no level parameter. The built-in `security-review` skill ran in another such subagent on `653c41fe...bc2645d5`: 0 High, 0 Medium, 0 Low.

| Severity | Where | Summary | Outcome |
| --- | --- | --- | --- |
| IMPORTANT | `db/migrate.py` | Bound parameters could appear in a failed revision's message | Fixed in bc2645d5 (`hide_parameters=True`, test) |
| IMPORTANT | `db/migrate.py`, `cli/server.py` | A failed stamp of `859c9d31dc11` printed a long traceback | Fixed (typed error, rollback, test) |
| IMPORTANT | `cli/server.py`, `server/app.py` | The telemetry line came after the database wait (spec 020 FR-010) | Fixed (logged first, once per process; E2E telemetry test passed) |
| IMPORTANT | `test_migrate_database.py` | The lock-timeout test waited 10 s; CI job limit 10 min | Fixed (500 ms) |
| IMPORTANT | docs | The rule for revision authors was incomplete | Fixed |
| IMPORTANT | `upgrade.md` | No in-cluster steps with migration off | Fixed |
| IMPORTANT | `db/migrate.py`, docs | A failed revision gave no next step | Fixed |
| IMPORTANT | `db/migrate.py` | The unknown-revision warning gave no downgrade target | Fixed |
| IMPORTANT | `beta-status.md`, `upgrade.md` | "helm upgrade alone" not limited to installs from v0.1.48 | Fixed |
| IMPORTANT | `digitalocean.md`, `vcluster-local.md` | Old pinned version; timeout equal to the probe budget | Fixed |
| IMPORTANT | `docs/docs/changelog.md` | No entry for the change | Fixed |
| IMPORTANT | `spec.md` | Fatih Acar has not reviewed three details | Kept: in the PR description |
| MINOR | various | 16 findings (listed in the PR description) | 2 fixed, 14 left |

## 5. Autonomous decisions

- Chunks: the E2E tasks of US1, US2 and US5 (T019, T020, T024, T025, T034, T035) ran as two chunks after US9, to boot the E2E stack twice instead of five times. T034 was split between the two.
- Commits: the chunk subagents did not commit, because the user's rule asks for approval before every commit; the user approved two commits.
- Review: the repository's `code-review` skill has no level parameter; it ran as written instead of "level high".
- Not fixed, by decision: one refused connection per rollout (pre-existing, separate issue); SIGTERM during a migration (database rolls back); `--reuse-values` and the startup probe (documented); the upgrade E2E is local only.

## 6. Suggested next steps

1. Push the branch and open a draft pull request with the description prepared in this session.
2. File the separate issue about the refused connection during a rollout.
3. Ask Fatih Acar to review the three details and the setting name, and decide whether the upgrade E2E should run in CI.
4. Watch the CI time of the Unit Tests job.
