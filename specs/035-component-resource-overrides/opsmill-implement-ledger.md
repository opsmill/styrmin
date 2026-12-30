# Implementation ledger

Base commit: f77218fbee223b9b3a7348216eac691698d82d87

## Chunk: Phase 1: State of the branch before any change

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T001 | ✅ done | |

Decisions worth flagging:

- `uv run pytest python_sdk/tests cli/tests` fails before any test runs, because both `conftest.py` files are imported as `tests.conftest`. The two folders were run one after the other. T079 and the quickstart use the combined command, so run them separately there too.
- `pnpm lint` and `pnpm build` in `frontend/` were also run, although T001 does not list them, as a reference for T056 and T079.
- [e2e-evidence.md](./e2e-evidence.md) lists what already fails before this feature. A later chunk compares its failures with this list to tell which ones it caused.

Lint and format: `uv run invoke format` changed no file. `uv run invoke lint` fails only at the yamllint step, with the same 27 errors as before this chunk, none in a file of this feature.

No new or modified tests in this chunk.

## Chunk: Phase 2: Stored override and GraphQL input that every user story needs

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T002 | ✅ done | |
| T003 | ✅ done | |
| T004 | ✅ done | |
| T005 | ✅ done | |
| T006 | ✅ done | |
| T007 | ✅ done | |

Decisions worth flagging:

- This state of the branch cannot be released on its own:
  - the server accepts and stores `resources`, and no pod gets the values before T017 to T020;
  - the new error codes that the GraphQL description of `resources` names come with T031 to T033;
  - `scale` of the SDK removes a stored override until T022.
- `ComponentConfigBlock` reads a `resources` value without any quantity as `None`, as `DeploymentConfig` already does for an empty `services` block. A later task can read `block.resources is not None` as "an override is stored".
- The propagation test of the schema change ([Constitution §V](../../dev/constitution.md)) is T012, in the next phase. A temporary functional test against PostgreSQL checked in this chunk that `deploy` and `updateDeployment` store `resources`. It passed and was removed.
- `backend/tests/unit/api/definitions/test_component_config_input_resources.py` is not listed in the tasks. It tests the rule of T006 that drops a `resources` value without any quantity.
- Before the implementation, the new tests failed: `test_component_context_resources.py` did not import, and 28 of the 29 tests of the two other files failed. The test that passed refuses an unknown key in the component block, which the server already did.

Lint and format: `uv run invoke format` changed no file. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as before (T001), none in a file of this chunk. `validate-graphql` (290 of 290 files) and `generate-validate`, which `lint` does not reach after yamllint, pass when run on their own.

Regression runs on the final code:

- `uv run invoke test`: 6561 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- `uv run pytest python_sdk/tests`: 653 passed, 1 expected failure. `uv run pytest cli/tests`: 503 passed.
- In `frontend/`: `pnpm test` passed with 1407 tests, `pnpm build` passed, and `pnpm lint` passed with the 35 warnings it had before.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `backend/tests/unit/context/test_component_config_block_resources.py::test_override_dumps_with_the_same_values` | unit | `uv run pytest "backend/tests/unit/context/test_component_config_block_resources.py::test_override_dumps_with_the_same_values" -q` | 2026-12-30T11:43:02+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/context/test_component_config_block_resources.py::test_one_quantity_keeps_the_override` | unit | `uv run pytest "backend/tests/unit/context/test_component_config_block_resources.py::test_one_quantity_keeps_the_override" -q` | 2026-12-30T11:43:03+01:00 | macOS arm64, Python 3.14.7, no external service | `4 passed in 0.02s` |
| `backend/tests/unit/context/test_component_config_block_resources.py::test_override_without_a_quantity_is_left_out` | unit | `uv run pytest "backend/tests/unit/context/test_component_config_block_resources.py::test_override_without_a_quantity_is_left_out" -q` | 2026-12-30T11:43:05+01:00 | macOS arm64, Python 3.14.7, no external service | `12 passed in 0.03s` |
| `backend/tests/unit/context/test_component_config_block_resources.py::test_driver_context_of_an_empty_override_has_no_key` | unit | `uv run pytest "backend/tests/unit/context/test_component_config_block_resources.py::test_driver_context_of_an_empty_override_has_no_key" -q` | 2026-12-30T11:43:06+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/context/test_component_config_block_resources.py::test_unknown_key_is_refused` | unit | `uv run pytest "backend/tests/unit/context/test_component_config_block_resources.py::test_unknown_key_is_refused" -q` | 2026-12-30T11:43:08+01:00 | macOS arm64, Python 3.14.7, no external service | `4 passed in 0.03s` |
| `backend/tests/unit/context/test_component_context_resources.py::test_component_without_applied_override_dumps_without_the_key` | unit | `uv run pytest "backend/tests/unit/context/test_component_context_resources.py::test_component_without_applied_override_dumps_without_the_key" -q` | 2026-12-30T11:43:09+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.02s` |
| `backend/tests/unit/context/test_component_context_resources.py::test_applied_override_without_another_value_keeps_the_key` | unit | `uv run pytest "backend/tests/unit/context/test_component_context_resources.py::test_applied_override_without_another_value_keeps_the_key" -q` | 2026-12-30T11:43:11+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.03s` |
| `backend/tests/unit/context/test_component_context_resources.py::test_values_without_override_survive_a_stored_context_round_trip` | unit | `uv run pytest "backend/tests/unit/context/test_component_context_resources.py::test_values_without_override_survive_a_stored_context_round_trip" -q` | 2026-12-30T11:43:12+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/api/definitions/test_component_config_input_resources.py::test_override_without_a_quantity_is_not_stored` | unit | `uv run pytest "backend/tests/unit/api/definitions/test_component_config_input_resources.py::test_override_without_a_quantity_is_not_stored" -q` | 2026-12-30T11:43:14+01:00 | macOS arm64, Python 3.14.7, no external service | `4 passed in 0.26s` |
| `backend/tests/unit/api/definitions/test_component_config_input_resources.py::test_override_with_a_value_is_stored` | unit | `uv run pytest "backend/tests/unit/api/definitions/test_component_config_input_resources.py::test_override_with_a_value_is_stored" -q` | 2026-12-30T11:43:16+01:00 | macOS arm64, Python 3.14.7, no external service | `3 passed in 0.26s` |

## Chunk: Phase 3: User Story 1 - Size one component without changing the others (Priority: P1)

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T008 | ✅ done | |
| T009 | ✅ done | |
| T010 | ✅ done | |
| T011 | ✅ done | |
| T017 | ✅ done | |
| T018 | ✅ done | |
| T019 | ✅ done | |
| T020 | ✅ done | |

Decisions worth flagging:

- Phase 3 had 18 unticked tasks, so this chunk takes its server side only: the merge of the override and the patches that apply it. T012 to T016 and T021 to T025 are left for later chunks.
- `resolve_component_scheduling` takes the override and returns a third value, the resources without it. The caller passes the override only for a component with a component container. `Deployment.resolvedScheduling` passes none yet, so T021 must pass it with the same condition.
- The log line `component_container_patches_built` has a new field, `resources_set`, as it already has one for each other override. The expected lines of `TestLogging` changed for it.
- Before the implementation, 17 of the 21 new or modified tests failed. The 4 that passed check behaviour that must not change.
- A temporary functional test, removed afterwards, wrote an override with `updateDeployment` (SQLite), then built the context and the patches from the database. `Deployment` and `StatefulSet` got the merge patch with the effective values, the other kinds got the values without the override, and a component without a component container was unchanged.
- The kustomize library of the Flux helm-controller is not verified until T025 passes. The kustomize tests of this chunk use `kubectl kustomize`.
- This state of the branch cannot be released:
  - the write checks of User Story 2 do not exist yet, so a request above its limit is accepted, and so is an override on a component without a component container;
  - `Deployment.componentResources` does not exist, and `resolvedScheduling` does not show the override (T021);
  - `scale` of the SDK (T022) and a save in the web UI (T024) remove a stored override.

Lint and format: `uv run invoke format` reformatted 2 files, and its last run changed none. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file. `uv run invoke validate-graphql` (290 of 290) and `uv run invoke generate-validate` pass.

Regression runs:

- `uv run invoke test`: 6584 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos). The run started just before the last edits of four files.
- `uv run pytest backend/tests/unit backend/tests/integration/test_component_container_kustomize.py`, after those edits: 4676 passed.
- The SDK, CLI and frontend tests were not run, because this chunk changes only backend files.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_resource_override_is_merged_key_by_key_over_the_other_levels` | unit | `uv run pytest "backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_resource_override_is_merged_key_by_key_over_the_other_levels" -q` | 2026-12-30T11:55:47+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.05s` |
| `backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_resource_override_values_come_from_the_component` | unit | `uv run pytest "backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_resource_override_values_come_from_the_component" -q` | 2026-12-30T11:55:49+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_values_without_override_hold_the_other_levels` | unit | `uv run pytest "backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_values_without_override_hold_the_other_levels" -q` | 2026-12-30T11:55:51+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_resource_override_alone_gives_the_component_scheduling` | unit | `uv run pytest "backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_resource_override_alone_gives_the_component_scheduling" -q` | 2026-12-30T11:55:52+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_component_without_a_container_keeps_the_other_levels` | unit | `uv run pytest "backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_component_without_a_container_keeps_the_other_levels" -q` | 2026-12-30T11:55:54+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_component_without_a_container_and_no_other_value_has_no_scheduling` | unit | `uv run pytest "backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_component_without_a_container_and_no_other_value_has_no_scheduling" -q` | 2026-12-30T11:55:56+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_injection_off_reports_the_values_without_applying_them` | unit | `uv run pytest "backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_injection_off_reports_the_values_without_applying_them" -q` | 2026-12-30T11:55:57+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_component_without_override_has_no_resource_override` | unit | `uv run pytest "backend/tests/unit/services/test_services_context.py::TestPopulateComponentScheduling::test_component_without_override_has_no_resource_override" -q` | 2026-12-30T11:55:59+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/test_scheduling_patch_builder.py::TestBuildResourcesPatchesWithResourceOverride::test_other_kinds_get_the_values_without_the_override` | unit | `uv run pytest "backend/tests/unit/services/test_scheduling_patch_builder.py::TestBuildResourcesPatchesWithResourceOverride::test_other_kinds_get_the_values_without_the_override" -q` | 2026-12-30T11:56:01+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/test_scheduling_patch_builder.py::TestBuildResourcesPatchesWithResourceOverride::test_nothing_when_no_other_level_sets_a_value` | unit | `uv run pytest "backend/tests/unit/services/test_scheduling_patch_builder.py::TestBuildResourcesPatchesWithResourceOverride::test_nothing_when_no_other_level_sets_a_value" -q` | 2026-12-30T11:56:03+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.02s` |
| `backend/tests/unit/services/test_scheduling_patch_builder.py::TestBuildResourcesPatchesWithResourceOverride::test_without_override_every_kind_gets_the_effective_values` | unit | `uv run pytest "backend/tests/unit/services/test_scheduling_patch_builder.py::TestBuildResourcesPatchesWithResourceOverride::test_without_override_every_kind_gets_the_effective_values" -q` | 2026-12-30T11:56:04+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/agent/test_application_builder_scheduling.py::TestResourceOverrideSchedulingPatches::test_overridden_component_keeps_the_other_values_on_the_other_kinds` | unit | `uv run pytest "backend/tests/unit/agent/test_application_builder_scheduling.py::TestResourceOverrideSchedulingPatches::test_overridden_component_keeps_the_other_values_on_the_other_kinds" -q` | 2026-12-30T11:56:06+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/agent/test_container_merge_patch.py::TestContainerMergePatchResources::test_renders_kubernetes_resource_names_as_strings` | unit | `uv run pytest "backend/tests/unit/agent/test_container_merge_patch.py::TestContainerMergePatchResources::test_renders_kubernetes_resource_names_as_strings" -q` | 2026-12-30T11:56:07+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/agent/test_container_merge_patch.py::TestContainerMergePatchResources::test_a_side_without_a_value_is_left_out` | unit | `uv run pytest "backend/tests/unit/agent/test_container_merge_patch.py::TestContainerMergePatchResources::test_a_side_without_a_value_is_left_out" -q` | 2026-12-30T11:56:09+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/agent/test_container_merge_patch.py::TestContainerMergePatchResources::test_no_value_leaves_the_resources_key_out` | unit | `uv run pytest "backend/tests/unit/agent/test_container_merge_patch.py::TestContainerMergePatchResources::test_no_value_leaves_the_resources_key_out" -q` | 2026-12-30T11:56:10+01:00 | macOS arm64, Python 3.14.7, no external service | `3 passed in 0.02s` |
| `backend/tests/unit/services/component_container/test_patch_builder.py::TestResourceOverride::test_resources_alone_get_one_merge_and_one_guard_per_kind` | unit | `uv run pytest "backend/tests/unit/services/component_container/test_patch_builder.py::TestResourceOverride::test_resources_alone_get_one_merge_and_one_guard_per_kind" -q` | 2026-12-30T11:56:12+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/component_container/test_patch_builder.py::TestResourceOverride::test_values_without_an_applied_override_get_no_patch` | unit | `uv run pytest "backend/tests/unit/services/component_container/test_patch_builder.py::TestResourceOverride::test_values_without_an_applied_override_get_no_patch" -q` | 2026-12-30T11:56:13+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/services/component_container/test_patch_builder.py::TestLogging::test_logs_one_line_per_component_without_values` | unit | `uv run pytest "backend/tests/unit/services/component_container/test_patch_builder.py::TestLogging::test_logs_one_line_per_component_without_values" -q` | 2026-12-30T11:56:15+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/integration/test_component_container_kustomize.py::TestResourceOverride::test_sets_the_values_and_keeps_the_chart_values_it_does_not_name` | integration | `uv run pytest "backend/tests/integration/test_component_container_kustomize.py::TestResourceOverride::test_sets_the_values_and_keeps_the_chart_values_it_does_not_name" -q` | 2026-12-30T11:56:17+01:00 | macOS arm64, Python 3.14.7, kubectl 1.36.1 (kustomize 5.8.1), no cluster | `1 passed in 0.09s` |
| `backend/tests/integration/test_component_container_kustomize.py::TestResourceOverride::test_job_is_the_same_with_and_without_the_override` | integration | `uv run pytest "backend/tests/integration/test_component_container_kustomize.py::TestResourceOverride::test_job_is_the_same_with_and_without_the_override" -q` | 2026-12-30T11:56:18+01:00 | macOS arm64, Python 3.14.7, kubectl 1.36.1 (kustomize 5.8.1), no cluster | `1 passed in 0.12s` |
| `backend/tests/integration/test_component_container_kustomize.py::TestResourceOverride::test_wrong_container_name_fails_with_guard_key` | integration | `uv run pytest "backend/tests/integration/test_component_container_kustomize.py::TestResourceOverride::test_wrong_container_name_fails_with_guard_key" -q` | 2026-12-30T11:56:20+01:00 | macOS arm64, Python 3.14.7, kubectl 1.36.1 (kustomize 5.8.1), no cluster | `1 passed in 0.08s` |

## Chunk: Phase 3: User Story 1 - Size one component without changing the others (Priority: P1)

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T012 | ✅ done | |
| T013 | ✅ done | |
| T014 | ✅ done | |
| T015 | ✅ done | |
| T021 | ✅ done | |
| T022 | ✅ done | |
| T023 | ✅ done | |
| T024 | ✅ done | |

Decisions worth flagging:

- This chunk takes the client side of Phase 3: the read through GraphQL, the SDK, the CLI and the web save. T016 and T025, the end-to-end test and its run on a virtual cluster, are left for the next chunk, because this chunk already changes 17 files.
- `get_component_resources` also reads `components { name container }`, which T022 does not name, so that `get` can give the reason an override is not applied.
- `get` of the CLI prints a `warning:` line on stderr for any error of this read, not only against a server of an earlier release, so that it still prints the deployment. From the code, not tested: the read also fails when an affinity term of the deployment names a deleted deployment.
- The check for a server of an earlier release reuses the helper of `updateDeploymentVersion(input:)`, renamed `_raise_if_server_lacks`. The message for that mutation is unchanged.
- `componentResources` returns `null` for `requests` or `limits` without a quantity.
- The three earlier `get` tests of the CLI now stub the new read.
- The two `apply` cases of T013 passed before the change, because the input types generated in Phase 2 already send `resources`. Before the implementation, the 10 propagation cases, the 3 other SDK cases and the frontend case failed, and the CLI tests did not import.
- For T054: `holdsOnlyReplicas` in `ComponentOverridesSection.tsx` does not read `resources`. Once the drawer edits them, clearing the replica count of a component without a stored block would drop its unsaved resources.
- This state of the branch cannot be released:
  - the write checks of User Story 2 do not exist yet, so a request above its limit is accepted, and so is an override on a component without a component container;
  - no page of `docs/` describes the override yet (Phase 8);
  - no run on a real cluster has happened yet (T025).

Lint and format: the last run of `uv run invoke format` changed no file. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file. `uv run invoke validate-graphql` (292 of 292) and `uv run invoke generate-validate` pass.

Regression runs:

- `uv run invoke test`, on the final code: 6594 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- `uv run pytest python_sdk/tests`: 658 passed, 1 expected failure. `uv run pytest cli/tests`: 505 passed.
- In `frontend/`: `pnpm test` passed with 1408 tests, `pnpm build` passed, and `pnpm lint` passed with the 35 warnings it had before.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_update_deployment_stores_the_override` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_update_deployment_stores_the_override" -q` | 2026-12-30T12:15:42+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.13s` |
| `backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_deploy_stores_the_override` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_deploy_stores_the_override" -q` | 2026-12-30T12:15:44+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.11s` |
| `backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_update_deployment_version_stores_the_override` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_update_deployment_version_stores_the_override" -q` | 2026-12-30T12:15:46+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.14s` |
| `backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_update_deployment_without_a_quantity_stores_nothing` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_update_deployment_without_a_quantity_stores_nothing" -q` | 2026-12-30T12:15:48+01:00 | macOS arm64, Python 3.14.7, no external service | `4 passed in 0.41s` |
| `backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_component_resources_lists_each_stored_override` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_component_resources_lists_each_stored_override" -q` | 2026-12-30T12:15:50+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.09s` |
| `backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_component_resources_is_not_applicable_with_injection_off_on_the_deployment` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_component_resources_is_not_applicable_with_injection_off_on_the_deployment" -q` | 2026-12-30T12:15:52+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.09s` |
| `backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_resolved_scheduling_holds_the_override` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_overrides_propagation.py::test_resolved_scheduling_holds_the_override" -q` | 2026-12-30T12:15:54+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.10s` |
| `python_sdk/tests/test_deployments.py::test_apply_sends_component_resources` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_apply_sends_component_resources" -q` | 2026-12-30T12:15:55+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.02s` |
| `python_sdk/tests/test_deployments.py::test_scale_resends_the_stored_resource_overrides` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_scale_resends_the_stored_resource_overrides" -q` | 2026-12-30T12:15:56+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `python_sdk/tests/test_deployments.py::test_get_component_resources_returns_the_overrides_and_effective_values` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_get_component_resources_returns_the_overrides_and_effective_values" -q` | 2026-12-30T12:15:57+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `python_sdk/tests/test_deployments.py::test_get_component_resources_on_a_server_without_the_field` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_get_component_resources_on_a_server_without_the_field" -q` | 2026-12-30T12:15:57+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `cli/tests/test_deployments.py::test_deployments_get` | unit | `uv run pytest "cli/tests/test_deployments.py::test_deployments_get" -q` | 2026-12-30T12:15:58+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.14s` |
| `cli/tests/test_deployments.py::test_deployments_get_renders_driver_version_label_with_short_suffix` | unit | `uv run pytest "cli/tests/test_deployments.py::test_deployments_get_renders_driver_version_label_with_short_suffix" -q` | 2026-12-30T12:15:59+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.14s` |
| `cli/tests/test_deployments.py::test_deployments_get_shows_each_replica_count_and_its_source` | unit | `uv run pytest "cli/tests/test_deployments.py::test_deployments_get_shows_each_replica_count_and_its_source" -q` | 2026-12-30T12:16:00+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.15s` |
| `cli/tests/test_deployments.py::test_deployments_get_shows_the_resources_of_each_component` | unit | `uv run pytest "cli/tests/test_deployments.py::test_deployments_get_shows_the_resources_of_each_component" -q` | 2026-12-30T12:16:00+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.15s` |
| `cli/tests/test_deployments.py::test_deployments_get_on_a_server_without_component_resources` | unit | `uv run pytest "cli/tests/test_deployments.py::test_deployments_get_on_a_server_without_component_resources" -q` | 2026-12-30T12:16:01+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.15s` |
| `frontend/src/lib/deployment-input.test.ts` > `carries per-component resources into the input and through the drawer save` | unit | `cd frontend && pnpm exec vitest run src/lib/deployment-input.test.ts -t "carries per-component resources into the input and through the drawer save"` | 2026-12-30T12:16:02+01:00 | macOS arm64, Node 26.5.0, Vitest 4.1.0, no external service | `Tests  1 passed \| 34 skipped (35)` |

## Chunk: Phase 3: User Story 1 - Size one component without changing the others (Priority: P1)

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T016 | ✅ done | |
| T025 | ✅ done | |

Decisions worth flagging:

- The new checks are in `backend/tests/e2e/helpers/resource_overrides.py`, called at the end of `test_scheduling_end_to_end`. Inline, they would have taken `test_pod_scheduling.py` past 1000 lines. `_rolled_out` moved to `helpers/workloads.py` as `rolled_out`, so that both files use it.
- The API scenario driver dropped the `resources` of a component block. It now sends them.
- The test also checks `componentResources` and `resolvedScheduling`, which T016 does not list, because the independent test of User Story 1 includes the read views.
- T025 ran with `STYRMIN_IMAGE_VER=local-382`, so that it did not replace the `latest` Styrmin image of other worktrees, and with a `KUBECONFIG` without a cluster, so that no command without `--kubeconfig` could reach the current context of this machine. `pdb` read from a named pipe instead of `sleep infinity |`, so that a paused run could be quit and still delete its cluster.
- The run needed no change of the server or agent code. It passed on its first complete run. A first start was stopped during the image builds, to clean up the test code before the run that counts, and its cluster was deleted.
- What the run verified on Flux helm-controller v1.7.1, and what it did not, is in [e2e-evidence.md](./e2e-evidence.md#a-resource-override-on-a-cluster-t016-t025). [research.md](./research.md) was not changed.
- Phase 3 is complete. The branch cannot be released yet: the write checks of User Story 2 do not exist (T026 to T038), and no page of `docs/` describes the override (Phase 8).

Lint and format: `uv run invoke format` changes no file on the final code. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file.

Regression runs: `uv run pytest backend/tests/unit -n auto`: 4652 passed. The functional, integration, SDK, CLI and frontend tests were not run, because this chunk changes only end-to-end test code and documents of this spec.

Every Docker resource that this chunk started was removed: both virtual clusters and the `local-382` image.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `backend/tests/e2e/test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 uv run pytest backend/tests/e2e/test_pod_scheduling.py -v -s --pdb` | 2026-12-30T12:37:26+01:00 (end of the run) | macOS arm64, Python 3.14.7, Docker 29.9.3, vcluster 0.37.1, cluster `pytest-6a133b45-0998-434e-ae75-f2cebf809284` (Kubernetes v1.36.0) | `PASSED` (on its own line, after the output of the fixtures) |
| `backend/tests/e2e/test_pod_scheduling.py::test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium]` (not changed, uses the moved helper) | e2e | same command | 2026-12-30T12:37:26+01:00 (end of the run) | same run | `backend/tests/e2e/test_pod_scheduling.py::test_pod_anti_affinity_cross_deployment_via_graphql[api-chromium] PASSED` |

## Chunk: Phase 4: User Story 2 - Refuse invalid resource values before they are saved (Priority: P1)

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T026 | ✅ done | |
| T027 | ✅ done | |
| T030 | ✅ done | |
| T031 | ✅ done | |
| T032 | ✅ done | |

Decisions worth flagging:

- Phase 4 has 13 tasks and touches more than 15 files, so this chunk takes the checks and their unit tests only. T028, T029 and T033 to T038 are left for later chunks.
- No write calls the new checks yet. An operator can therefore still save a request above its limit, a quantity such as `0` or `1K`, and an override on a component without a component container. The branch cannot be released in this state.
- The later tasks call three functions of `backend/styrmin_backend/services/resources/validator.py`:
  - `validate_submitted_resources` checks the component of each override, then the quantities, in the configuration as submitted;
  - `validate_level_resource_limits` compares requests with limits in `scheduling.resources` and in each override of one configuration;
  - `validate_effective_resource_limits` compares requests with limits in the values that the components of a deployment get.
- Two writes need other calls than the rest:
  - a clone (T035) calls `validate_submitted_resources` on the configuration override of the clone only, and passes `skip_unreadable` to the two other functions;
  - an environment update (T034) calls `validate_level_resource_limits` on the environment values and, for each deployment, only `validate_effective_resource_limits`, as the table of [research.md](./research.md#write-checks-run-before-anything-is-saved) says.
- "Unchanged" compares the quantities of the stored and the submitted override, field by field. T032 describes a comparison of two parsed `ResourceRequirements`, but this check runs before the model validation, where a malformed value cannot be parsed. `ResourceSpec` keeps each string as written, so the result is the same for every override that the model accepts, with one exception: an empty `requests: {}` equals an absent `requests`.
- The comparison at one level also runs when resource injection is off, and for a component without a component container. research.md leaves such values out of the comparison of effective values only.
- A quantity that is not a string, such as the number `1` in `extended`, returns `INVALID_RESOURCE_QUANTITY`.
- When a request is above its limit in the values without the override, the error message adds that these are the values of the `Job`, `CronJob`, `DaemonSet` and `ReplicaSet` workloads. The error details do not change.
- The parser and `kubectl set resources --local` 1.36.1 accept and refuse the same values in a set of 783. For 18 accepted values, below `1n` or above the 64-bit integer range, the two read a different number. The parser also refuses `.`, `+`, `-` and `Gi`, which kubectl reads as zero.

Lint and format: `uv run invoke format` changes no file on the final code. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file. `uv run invoke validate-graphql` (292 of 292) and `uv run invoke generate-validate` pass.

Regression runs, on the final code:

- `uv run invoke test`: 6722 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- `uv run pytest backend/tests/unit -n auto`: 4780 passed.
- `uv run pytest python_sdk/tests`: 658 passed, 1 expected failure.
- `uv run pytest cli/tests`: 505 passed.
- The frontend and end-to-end tests were not run: this chunk changes no frontend file, and no write calls the new checks yet.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `backend/tests/unit/services/resources/test_quantity.py::test_reads_a_quantity` | unit | `uv run pytest "backend/tests/unit/services/resources/test_quantity.py::test_reads_a_quantity" -q` | 2026-12-30T13:13:40+01:00 | macOS arm64, Python 3.14.7, no external service | `30 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_quantity.py::test_refuses_a_value_that_is_not_a_quantity` | unit | `uv run pytest "backend/tests/unit/services/resources/test_quantity.py::test_refuses_a_value_that_is_not_a_quantity" -q` | 2026-12-30T13:13:41+01:00 | macOS arm64, Python 3.14.7, no external service | `26 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_quantity.py::test_compares_across_unit_forms` | unit | `uv run pytest "backend/tests/unit/services/resources/test_quantity.py::test_compares_across_unit_forms" -q` | 2026-12-30T13:13:43+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/services/resources/test_validator.py::test_override_on_an_undeclared_component_is_refused` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_override_on_an_undeclared_component_is_refused" -q` | 2026-12-30T13:13:45+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_override_on_a_component_without_a_container_is_refused` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_override_on_a_component_without_a_container_is_refused" -q` | 2026-12-30T13:13:46+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_the_stored_override_sent_again_is_accepted` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_the_stored_override_sent_again_is_accepted" -q` | 2026-12-30T13:13:48+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_removed_override_is_accepted` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_removed_override_is_accepted" -q` | 2026-12-30T13:13:50+01:00 | macOS arm64, Python 3.14.7, no external service | `5 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_broken_quantity_rule_is_refused` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_broken_quantity_rule_is_refused" -q` | 2026-12-30T13:13:52+01:00 | macOS arm64, Python 3.14.7, no external service | `24 passed in 0.04s` |
| `backend/tests/unit/services/resources/test_validator.py::test_quantity_of_scheduling_resources_is_refused` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_quantity_of_scheduling_resources_is_refused" -q` | 2026-12-30T13:13:53+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_well_formed_quantities_are_accepted` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_well_formed_quantities_are_accepted" -q` | 2026-12-30T13:13:55+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/services/resources/test_validator.py::test_component_is_checked_before_quantity` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_component_is_checked_before_quantity" -q` | 2026-12-30T13:13:57+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_quantity_is_refused_before_the_request_is_compared` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_quantity_is_refused_before_the_request_is_compared" -q` | 2026-12-30T13:13:58+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_request_above_the_limit_of_one_level_is_refused` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_request_above_the_limit_of_one_level_is_refused" -q` | 2026-12-30T13:14:00+01:00 | macOS arm64, Python 3.14.7, no external service | `8 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_request_up_to_the_limit_is_accepted` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_request_up_to_the_limit_is_accepted" -q` | 2026-12-30T13:14:02+01:00 | macOS arm64, Python 3.14.7, no external service | `5 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_request_above_the_limit_inside_one_override_is_refused` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_request_above_the_limit_inside_one_override_is_refused" -q` | 2026-12-30T13:14:04+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_captured_value_that_cannot_be_read_is_left_out_of_one_level` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_captured_value_that_cannot_be_read_is_left_out_of_one_level" -q` | 2026-12-30T13:14:06+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `backend/tests/unit/services/resources/test_validator.py::test_override_above_the_environment_limit_is_refused` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_override_above_the_environment_limit_is_refused" -q` | 2026-12-30T13:14:07+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_environment_request_above_the_limit_of_an_override_is_refused` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_environment_request_above_the_limit_of_an_override_is_refused" -q` | 2026-12-30T13:14:09+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_application_driver_default_takes_part_in_the_comparison` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_application_driver_default_takes_part_in_the_comparison" -q` | 2026-12-30T13:14:11+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_override_replaces_the_limit_of_the_other_levels` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_override_replaces_the_limit_of_the_other_levels" -q` | 2026-12-30T13:14:13+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_values_without_the_override_are_compared` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_values_without_the_override_are_compared" -q` | 2026-12-30T13:14:14+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_override_that_reaches_no_pod_is_left_out` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_override_that_reaches_no_pod_is_left_out" -q` | 2026-12-30T13:14:16+01:00 | macOS arm64, Python 3.14.7, no external service | `4 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_component_without_a_container_is_compared_on_the_other_levels` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_component_without_a_container_is_compared_on_the_other_levels" -q` | 2026-12-30T13:14:18+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_application_driver_without_components_is_compared_without_a_name` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_application_driver_without_components_is_compared_without_a_name" -q` | 2026-12-30T13:14:20+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_application_driver_without_components_and_injection_off` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_application_driver_without_components_and_injection_off" -q` | 2026-12-30T13:14:21+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_stored_zero_does_not_refuse_a_write` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_stored_zero_does_not_refuse_a_write" -q` | 2026-12-30T13:14:23+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_stored_value_that_cannot_be_read_is_refused_and_named` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_stored_value_that_cannot_be_read_is_refused_and_named" -q` | 2026-12-30T13:14:25+01:00 | macOS arm64, Python 3.14.7, no external service | `3 passed in 0.03s` |
| `backend/tests/unit/services/resources/test_validator.py::test_value_that_a_later_level_replaces_is_not_read` | unit | `uv run pytest "backend/tests/unit/services/resources/test_validator.py::test_value_that_a_later_level_replaces_is_not_read" -q` | 2026-12-30T13:14:27+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |

## Chunk: Phase 4: User Story 2 - Refuse invalid resource values before they are saved (Priority: P1)

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T028 | ✅ done | |
| T029 | ✅ done | |
| T033 | ✅ done | |
| T034 | ✅ done | |
| T035 | ✅ done | |
| T036 | ✅ done | |
| T037 | ✅ done | |
| T038 | ✅ done | |

Decisions worth flagging:

- **Needs a decision.** `updateEnvironment` and `updateDeployment` that run at the same time can both be accepted and store a request above its limit (T037). No lock was added ([research.md](./research.md#concurrent-environment-and-deployment-updates-can-store-a-request-above-its-limit)).
- `deploy_application` now calls `_validate_config_write`, the function that `updateDeployment` and `updateDeploymentVersion` use, instead of repeating its checks. The new checks are therefore written once. The earlier checks and their order are unchanged.
- The new parameter of `deploy_application` and of `create_environment` is `config_is_captured`, because `_create_cloned_environment` already has a variable `captured_config`, which holds the captured values.
- An environment update that is refused because a stored value of a deployment cannot be read returns `INVALID_RESOURCE_QUANTITY` with `path` and `value` only, as [data-model.md](./data-model.md#validation-rules-and-error-codes) says. The operator therefore cannot tell from the error which deployment holds the value.
- The comparisons include stopped components, which run with these values when they are started again. An environment update also includes the internal ingress controller of the environment.
- The clone test of T029 passes before and after this chunk, because it protects behavior that the new checks would otherwise break. It failed when the writes checked the values and the clone flow did not yet pass `config_is_captured`.

Lint and format: `uv run invoke format` changes no file on the final code. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file. `uv run invoke validate-graphql` (292 of 292) and `uv run invoke generate-validate` pass.

Regression runs, on the final code:

- `uv run invoke test`: 6746 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- `test_scheduling_end_to_end` and the other test of its file passed on a virtual cluster ([evidence](./e2e-evidence.md#a-refused-environment-update-on-a-cluster-t038)).
- The SDK, CLI and frontend tests were not run: this chunk changes no SDK, CLI or frontend file.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_deploy_refuses_the_override` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_deploy_refuses_the_override" -q` | 2026-12-30T13:37:03+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `4 passed in 0.23s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_deployment_refuses_the_override` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_deployment_refuses_the_override" -q` | 2026-12-30T13:37:06+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `4 passed in 0.41s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_deployment_version_refuses_the_override` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_deployment_version_refuses_the_override" -q` | 2026-12-30T13:37:09+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `4 passed in 0.44s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_deployment_names_the_environment_request_above_the_limit` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_deployment_names_the_environment_request_above_the_limit" -q` | 2026-12-30T13:37:12+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `1 passed in 0.16s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_deployment_without_a_config_checks_the_stored_values` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_deployment_without_a_config_checks_the_stored_values" -q` | 2026-12-30T13:37:14+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `1 passed in 0.13s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_version_change_compares_the_components_of_the_target_version` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_version_change_compares_the_components_of_the_target_version" -q` | 2026-12-30T13:37:17+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `1 passed in 0.16s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_create_environment_refuses_the_values` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_create_environment_refuses_the_values" -q` | 2026-12-30T13:37:20+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `2 passed in 0.14s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_environment_refuses_the_values` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_environment_refuses_the_values" -q` | 2026-12-30T13:37:23+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `2 passed in 0.19s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_environment_names_the_deployment_in_conflict` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_update_environment_names_the_deployment_in_conflict" -q` | 2026-12-30T13:37:25+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `1 passed in 0.13s` |
| `backend/tests/functional/graphql/test_resource_override_refusals.py::test_clone_environment_refused_before_any_record_or_backup` | integration | `uv run pytest "backend/tests/functional/graphql/test_resource_override_refusals.py::test_clone_environment_refused_before_any_record_or_backup" -q` | 2026-12-30T13:37:28+01:00 | macOS arm64, Python 3.14.7, functional GraphQL test on in-memory SQLite | `3 passed in 0.30s` |
| `backend/tests/unit/services/backup/test_environment_clone_service.py::test_clone_copies_the_values_that_a_write_would_refuse` | unit | `uv run pytest "backend/tests/unit/services/backup/test_environment_clone_service.py::test_clone_copies_the_values_that_a_write_would_refuse" -q` | 2026-12-30T13:37:30+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.16s` |
| `backend/tests/e2e/test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_pod_scheduling.py -v -s --pdb` | 2026-12-30T13:41:36+01:00 (end of the run) | macOS arm64, Python 3.14.7, Docker 29.9.3, vcluster 0.37.1, cluster `pytest-8fad7287-e8e6-4700-9013-2876fbf742e4` (Kubernetes v1.36.0) | `PASSED` (on its own line, after the output of the fixtures) |

## Chunk: Phase 5: User Story 3 - Fail `apply` on an unknown configuration key (Priority: P2)

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T039 | ✅ done | |
| T040 | ✅ done | |
| T041 | ✅ done | |
| T042 | ✅ done | |
| T043 | ✅ done | |
| T044 | ✅ done | |
| T045 | ✅ done | |
| T046 | ✅ done | |
| T047 | ✅ done | |

Decisions worth flagging:

- **Differs from FR-009 in one case.** The earlier checks of `services` rows and of service name override rows run before the new check, so that their messages stay. A wrong key in a `services` row, or a misspelled required key in a service name override row, is reported by the message about that row, which does not give the full path of the key. The other unknown keys of the same manifest are then reported on the next run.
- `validate_input_strict` leaves a value of the wrong shape, such as a map written where a list is expected, to the input model, and no longer reports its keys as unknown. `clusters update` calls the same function, so this applies to it too. Its message for a wrong key does not change.
- The reason of a failed manifest no longer starts with `manifest <path>:` twice. This also changes the other errors of `apply` that already started with the path.
- The 10 `spec.config` blocks of the documentation and examples that parse as YAML pass the new check. Two other blocks are Jinja templates and were not checked.
- The documentation of the `--config` check of `create`, `update` and `update-version` (FR-017) is left to T071.

Lint and format: `uv run invoke format` changes no file on the final code. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file. `uv run invoke validate-graphql` (292 of 292) and `uv run invoke generate-validate` pass.

Regression runs, on the final code:

- `uv run invoke test`: 6746 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- `uv run pytest python_sdk/tests`: 673 passed, 1 xfailed.
- `uv run pytest cli/tests`: 509 passed.
- `test_deployments_apply.py` on a virtual cluster: 6 passed, 6 skipped ([evidence](./e2e-evidence.md#apply-fails-on-an-unknown-configuration-key-t042-t047)).
- The frontend tests were not run: this chunk changes no frontend file.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `python_sdk/tests/test_input_checks.py::test_validate_input_strict_starts_every_path_with_the_given_one` | unit | `uv run pytest "python_sdk/tests/test_input_checks.py::test_validate_input_strict_starts_every_path_with_the_given_one" -q` | 2026-12-30T13:59:49+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.01s` |
| `python_sdk/tests/test_input_checks.py::test_validate_input_strict_refuses_a_field_written_under_both_names` | unit | `uv run pytest "python_sdk/tests/test_input_checks.py::test_validate_input_strict_refuses_a_field_written_under_both_names" -q` | 2026-12-30T13:59:50+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.01s` |
| `python_sdk/tests/test_input_checks.py::test_validate_input_strict_accepts_the_keys_of_free_json_fields` | unit | `uv run pytest "python_sdk/tests/test_input_checks.py::test_validate_input_strict_accepts_the_keys_of_free_json_fields" -q` | 2026-12-30T13:59:51+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.01s` |
| `python_sdk/tests/test_input_checks.py::test_validate_input_strict_leaves_a_value_of_the_wrong_shape_to_the_model` | unit | `uv run pytest "python_sdk/tests/test_input_checks.py::test_validate_input_strict_leaves_a_value_of_the_wrong_shape_to_the_model" -q` | 2026-12-30T13:59:52+01:00 | macOS arm64, Python 3.14.7, no external service | `3 passed in 0.01s` |
| `python_sdk/tests/test_deployments.py::test_apply_files_fails_only_the_manifest_with_unknown_keys` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_apply_files_fails_only_the_manifest_with_unknown_keys" -q` | 2026-12-30T13:59:53+01:00 | macOS arm64, Python 3.14.7, no external service | `2 passed in 0.04s` |
| `python_sdk/tests/test_deployments.py::test_apply_create_refuses_the_keys_that_only_an_update_takes` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_apply_create_refuses_the_keys_that_only_an_update_takes" -q` | 2026-12-30T13:59:54+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.02s` |
| `python_sdk/tests/test_deployments.py::test_apply_update_accepts_the_name_and_parameters_keys` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_apply_update_accepts_the_name_and_parameters_keys" -q` | 2026-12-30T13:59:55+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.03s` |
| `python_sdk/tests/test_deployments.py::test_apply_refuses_a_key_that_the_input_would_drop` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_apply_refuses_a_key_that_the_input_would_drop" -q` | 2026-12-30T13:59:56+01:00 | macOS arm64, Python 3.14.7, no external service | `4 passed in 0.03s` |
| `cli/tests/test_deployments.py::test_deployments_config_rejects_an_unknown_key_of_component_resources` | unit | `uv run pytest "cli/tests/test_deployments.py::test_deployments_config_rejects_an_unknown_key_of_component_resources" -q` | 2026-12-30T13:59:57+01:00 | macOS arm64, Python 3.14.7, no external service | `3 passed in 0.18s` |
| `cli/tests/test_deployments.py::test_deployments_update_reads_the_other_unknown_keys_of_config_as_before` | unit | `uv run pytest "cli/tests/test_deployments.py::test_deployments_update_reads_the_other_unknown_keys_of_config_as_before" -q` | 2026-12-30T13:59:57+01:00 | macOS arm64, Python 3.14.7, no external service | `1 passed in 0.17s` |
| `backend/tests/e2e/test_deployments_apply.py::test_apply_files_batch_continues_past_failure[api-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_deployments_apply.py -v -s --pdb` | 2026-12-30T14:15:05+01:00 (end of the run) | macOS arm64, Python 3.14.7, Docker 29.9.3, vcluster 0.37.1, cluster `pytest-771cec55-1452-4295-85ae-886f1d44d767` (Kubernetes v1.36.0) | `backend/tests/e2e/test_deployments_apply.py::test_apply_files_batch_continues_past_failure[api-chromium] PASSED` |

## Chunk: Phase 6: User Story 4 - View and edit component CPU and memory in the web UI (Priority: P3)

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T048 | ✅ done | |
| T049 | ✅ done | |
| T050 | ✅ done | |
| T051 | ✅ done | |
| T052 | ✅ done | |
| T053 | ✅ done | |
| T054 | ✅ done | |
| T055 | ✅ done | |
| T056 | ✅ done | |

Decisions worth flagging:

- The summary card marks "not applied" only the values that reach no pod. The other values show their level (`environment`, `deployment` or `component`) and no badge.
- A component without a component container still shows the values of the environment and deployment levels as applied, because the resource patch sets every container of its pods. Only its stored override is "not applied". The CLI does the same.
- The review and the summary card name ephemeral storage `ephemeral_storage`, as the stored configuration and the CLI do.
- The four resource fields of a component appear after **Add override**, like its env var, image, command and args editors.
- The edit drawer does not show the stored ephemeral storage and extended values of a component that has a component container. A save keeps them, the summary card lists them, and **Remove override** removes them with the rest of the block, which the review lists.
- The effective values come from `Deployment.resolvedScheduling`, read by a query apart from `GetDeployment`. The query key holds the driver version, the deployment configuration and the environment configuration, so a change to one of them reads the values again. When the query fails, the card says so and keeps its other lines.
- `componentResources: []` was added to the deployment fixtures of eight frontend test files, which the new field of `GetDeployment` made incomplete.
- `dev/knowledge/frontend/deployment-configuration.md` still names `FutureExtensionPlaceholder`, which this chunk removed. T075 updates the page.
- The layout of the drawer fields, the review dialog and the refused save was checked on screenshots from a temporary run of the e2e test. The read-only, orphaned and injection-off states were checked on a temporary preview page. The temporary lines and files were removed before the final runs.
- Playwright's Chromium build for version 1.64.0 was missing on this machine. The first e2e run failed for that reason, and `uv run playwright install chromium` installed it.
- Before the implementation, 19 of the 23 new or changed frontend tests failed. The other 4 assert that nothing is shown or listed, which was already true. The e2e test was not run before the implementation.

Lint and format: `uv run invoke format` changes no file on the final code. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file. `pnpm lint` reports 0 errors and 35 warnings, and `pnpm build` passes.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `frontend/src/lib/deployment-input.test.ts > componentsFormToInput > removes emptied CPU and memory values and keeps ephemeral storage and extended resources` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/lib/deployment-input.test.ts > componentsFormToInput > removes emptied CPU and memory values and keeps ephemeral storage and extended resources 0ms` |
| `frontend/src/lib/deployment-input.test.ts > componentsFormToInput > drops a requests or limits slot that holds no quantity` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/lib/deployment-input.test.ts > componentsFormToInput > drops a requests or limits slot that holds no quantity 0ms` |
| `frontend/src/lib/config-diff.test.ts > config-diff: component resource overrides > emits one entry per value that a new override sets` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/lib/config-diff.test.ts > config-diff: component resource overrides > emits one entry per value that a new override sets 0ms` |
| `frontend/src/lib/config-diff.test.ts > config-diff: component resource overrides > emits change and remove entries and skips the values that did not change` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/lib/config-diff.test.ts > config-diff: component resource overrides > emits change and remove entries and skips the values that did not change 0ms` |
| `frontend/src/lib/config-diff.test.ts > config-diff: component resource overrides > emits one remove entry per value when a block is removed` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/lib/config-diff.test.ts > config-diff: component resource overrides > emits one remove entry per value when a block is removed 0ms` |
| `frontend/src/lib/config-diff.test.ts > config-diff: component resource overrides > treats no resources like an unset override` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/lib/config-diff.test.ts > config-diff: component resource overrides > treats no resources like an unset override 0ms` |
| `frontend/src/lib/config-diff.test.ts > config-diff: component resource overrides > treats empty slots like an unset override` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/lib/config-diff.test.ts > config-diff: component resource overrides > treats empty slots like an unset override 0ms` |
| `frontend/src/lib/config-diff.test.ts > config-diff: component resource overrides > treats empty values like an unset override` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/lib/config-diff.test.ts > config-diff: component resource overrides > treats empty values like an unset override 0ms` |
| `frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > lists each effective value with the level that sets it` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > lists each effective value with the level that sets it 3ms` |
| `frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > marks every value not applied when resource injection is off` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > marks every value not applied when resource injection is off 2ms` |
| `frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > marks the stored override of a component without a container not applied` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > marks the stored override of a component without a container not applied 3ms` |
| `frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > lists the stored values of an orphaned override as not applied` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > lists the stored values of an orphaned override as not applied 1ms` |
| `frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > does not read 'no override' for a component whose only override is resources` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > does not read 'no override' for a component whose only override is resources 22ms` |
| `frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > says that the resources cannot be read and keeps the rest of the card` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx > ComponentOverridesSummary: resources > says that the resources cannot be read and keeps the rest of the card 18ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: components without a component container (FR-006) > explains the restriction instead of offering Add override` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: components without a component container (FR-006) > explains the restriction instead of offering Add override 28ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > edits the CPU and memory values of a component with a component container` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > edits the CPU and memory values of a component with a component container 22ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > creates the block and a pending change from one typed value` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > creates the block and a pending change from one typed value 32ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > leaves no pending change when a typed value is erased again` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > leaves no pending change when a typed value is erased again 40ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > keeps ephemeral storage and extended resources when the four fields are emptied` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > keeps ephemeral storage and extended resources when the four fields are emptied 69ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > offers no resource field to a component without a container and no stored override` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > offers no resource field to a component without a container and no stored override 10ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > lets a stored override on a component without a container only be removed` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > lets a stored override on a component without a container only be removed 34ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > lists the stored values of an orphaned override, which can only be removed` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > lists the stored values of an orphaned override, which can only be removed 17ms` |
| `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > keeps the unsaved resources when the replica count is cleared` | unit | `cd frontend && pnpm exec vitest run src/lib/config-diff.test.ts src/lib/deployment-input.test.ts src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx --reporter=verbose` | 2026-12-30T14:54:15+01:00 | macOS arm64, Node 26.5.0 | `✓ src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx > ComponentOverridesSection: resource fields (035) > keeps the unsaved resources when the replica count is cleared 34ms` |
| the whole frontend suite, with the eight deployment fixtures that got `componentResources: []` | unit | `cd frontend && pnpm test` | 2026-12-30T15:05:31+01:00 | macOS arm64, Node 26.5.0 | `Tests  1429 passed (1429)` |
| `backend/tests/e2e/configuration/test_drawer_scheduling_edit.py::test_drawer_scheduling_edit[ui-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/configuration/test_drawer_scheduling_edit.py -v -s --pdb` | 2026-12-30T15:04:29+01:00 | macOS arm64, Python 3.14.7, vCluster on Docker (Kubernetes v1.36.0), Playwright 1.64.0 Chromium | `PASSED` (on a line of its own, because of `-s`) |
| `backend/tests/e2e/configuration/test_drawer_scheduling_edit.py::test_drawer_scheduling_edit_keyboard_only[ui-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/configuration/test_drawer_scheduling_edit.py -v -s --pdb` | 2026-12-30T15:04:29+01:00 | macOS arm64, Python 3.14.7, vCluster on Docker (Kubernetes v1.36.0), Playwright 1.64.0 Chromium | `backend/tests/e2e/configuration/test_drawer_scheduling_edit.py::test_drawer_scheduling_edit_keyboard_only[ui-chromium] PASSED` |

## Chunk: Phase 7: User Story 5 - Keep resource overrides through upgrades, clones and restores (Priority: P3)

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T057 | ✅ done | |
| T058 | ✅ done | |
| T059 | ✅ done | |
| T060 | ✅ done | |
| T061 | ✅ done | |
| T062 | ✅ done | |
| T063 | ✅ done | |
| T064 | ✅ done | |
| T065 | ✅ done | |
| T066 | ✅ done | |
| T067 | ✅ done | |

Decisions worth flagging:

- T066 changed no code of the backend. The tests of T057 to T060 pass on the code of the earlier phases: a change of the driver version keeps a stored override, a clone copies it, an in-place restore writes it back, and an environment restore is not refused because of it. For T058, the new clone test fails when `config_is_captured=True` is changed to `False` in `workflows/templates/clone.py`.
- After an in-place restore, the stored configuration holds an empty `extended` map under `requests` and `limits`, because the restore writes the configuration from the models of the restored instance, where `extended` is an empty map by default. No value changes.
- `ApplyOutcome` has a new field, `orphaned_resource_components`. The warning of the [contract](./contracts/cli-and-sdk.md#warning-for-an-override-that-is-not-applied) gives one of two reasons, and `inapplicable_overrides` does not tell them apart.
- `apply` prints no warning for an `unchanged` outcome, as for the other kinds of override.
- The SDK reads `componentResources` only when the manifest sets a value in `resources`.
- The end-to-end tests write the override through the SDK in both the `api` and the `ui` variant, because the UI driver writes no component resources. The write is a function of `api_driver.py` and not a method of the driver, because `test_protocol_methods_match_both_drivers` requires the two drivers to have the same methods. A first version added a method, and this unit test failed on it.
- `check_server_resource_override` now waits with `wait_for_server_resources`, which the new checks use, so `test_scheduling_end_to_end` ran again.
- `CPU_LIMIT` and `ENVIRONMENT_CPU_REQUEST` are defined in `test_resource_overrides_propagation.py`, and four other test files import them from there.
- One attempt of `test_backup_and_restore_lifecycle[api-chromium]` failed on a step before the checks of the restored override, probably because of a race that does not come from this feature ([evidence](./e2e-evidence.md#one-attempt-failed-after-the-restore)). That step was not changed. A retry of `GET /count` after the restore would remove the race, and it is left for a decision.
- The command of T067 runs the `api` and the `ui` variant in one session. The `ui` variant then fails before its first test, because the `api` variant already created the one cluster that Styrmin allows. CI runs each variant in its own session, and so did the passing runs.

Lint and format: `uv run invoke format` changes no file on the final code. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file. `uv run invoke validate-graphql` (293 of 293) and `uv run invoke generate-validate` pass.

Regression runs, on the final code:

- `uv run invoke test`: 6755 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- `uv run pytest python_sdk/tests`: 679 passed, 1 xfailed.
- `uv run pytest cli/tests`: 510 passed.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_keeps_the_override_that_reaches_no_pod[component-removed-without-input]` | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_keeps_the_override_that_reaches_no_pod[component-removed-without-input] PASSED [ 11%]` |
| `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_keeps_the_override_that_reaches_no_pod[component-removed-with-the-override-again]` | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_keeps_the_override_that_reaches_no_pod[component-removed-with-the-override-again] PASSED [ 22%]` |
| `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_keeps_the_override_that_reaches_no_pod[component-container-removed-without-input]` | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_keeps_the_override_that_reaches_no_pod[component-container-removed-without-input] PASSED [ 33%]` |
| `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_keeps_the_override_that_reaches_no_pod[component-container-removed-with-the-override-again]` | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_keeps_the_override_that_reaches_no_pod[component-container-removed-with-the-override-again] PASSED [ 44%]` |
| `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_that_brings_the_component_back_applies_the_override` | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_version_change_that_brings_the_component_back_applies_the_override PASSED [ 55%]` |
| `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_override_applies_again_only_when_injection_on_passes_the_checks` | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/functional/graphql/test_resource_override_lifecycle.py::test_override_applies_again_only_when_injection_on_passes_the_checks PASSED [ 66%]` |
| `backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source` | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source PASSED [ 77%]` |
| `backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one` | unit | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one PASSED [ 88%]` |
| `backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override` | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_lifecycle.py "backend/tests/functional/graphql/test_environment_clone.py::test_each_counterpart_holds_the_resource_overrides_of_its_source" "backend/tests/unit/services/test_adopt_restored_instance.py::test_the_resource_override_of_the_backup_replaces_the_later_one" "backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override" -v -p no:cacheprovider` | 2026-12-30T16:42:15+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/functional/graphql/test_environment_backup.py::test_restore_environment_backup_is_not_refused_for_a_resource_override PASSED [100%]` |
| `test_resource_override_refusals.py` and `test_resource_overrides_propagation.py`, whose two shared constants moved | integration | `uv run pytest backend/tests/functional/graphql/test_resource_override_refusals.py backend/tests/functional/graphql/test_resource_overrides_propagation.py -q -p no:cacheprovider` | 2026-12-30T16:42:20+01:00 | macOS arm64, Python 3.14.7, no external service | `33 passed in 1.98s` |
| `python_sdk/tests/test_deployments.py::test_apply_lists_a_resource_override_that_does_not_apply` | unit | `uv run pytest python_sdk/tests/test_deployments.py -k "resource_override or both_applicability or without_resources_works or apply_sends_component_resources" -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_lists_a_resource_override_that_does_not_apply PASSED [ 11%]` |
| `python_sdk/tests/test_deployments.py::test_apply_reads_both_applicability_queries_for_resources_and_other_settings` | unit | `uv run pytest python_sdk/tests/test_deployments.py -k "resource_override or both_applicability or without_resources_works or apply_sends_component_resources" -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_reads_both_applicability_queries_for_resources_and_other_settings PASSED [ 22%]` |
| `python_sdk/tests/test_deployments.py::test_apply_reads_no_resource_applicability_without_a_resource_override[unset]` | unit | `uv run pytest python_sdk/tests/test_deployments.py -k "resource_override or both_applicability or without_resources_works or apply_sends_component_resources" -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_reads_no_resource_applicability_without_a_resource_override[unset] PASSED [ 33%]` |
| `python_sdk/tests/test_deployments.py::test_apply_reads_no_resource_applicability_without_a_resource_override[empty]` | unit | `uv run pytest python_sdk/tests/test_deployments.py -k "resource_override or both_applicability or without_resources_works or apply_sends_component_resources" -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_reads_no_resource_applicability_without_a_resource_override[empty] PASSED [ 44%]` |
| `python_sdk/tests/test_deployments.py::test_apply_reads_no_resource_applicability_without_a_resource_override[no-quantity]` | unit | `uv run pytest python_sdk/tests/test_deployments.py -k "resource_override or both_applicability or without_resources_works or apply_sends_component_resources" -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_reads_no_resource_applicability_without_a_resource_override[no-quantity] PASSED [ 55%]` |
| `python_sdk/tests/test_deployments.py::test_apply_without_resources_works_against_a_server_without_component_resources` | unit | `uv run pytest python_sdk/tests/test_deployments.py -k "resource_override or both_applicability or without_resources_works or apply_sends_component_resources" -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_without_resources_works_against_a_server_without_component_resources PASSED [ 66%]` |
| `python_sdk/tests/test_deployments.py::test_apply_sends_component_resources[create]` | unit | `uv run pytest python_sdk/tests/test_deployments.py -k "resource_override or both_applicability or without_resources_works or apply_sends_component_resources" -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_sends_component_resources[create] PASSED [ 77%]` |
| `python_sdk/tests/test_deployments.py::test_apply_sends_component_resources[update]` | unit | `uv run pytest python_sdk/tests/test_deployments.py -k "resource_override or both_applicability or without_resources_works or apply_sends_component_resources" -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_sends_component_resources[update] PASSED [ 88%]` |
| `cli/tests/test_deployments.py::test_deployments_apply_warns_about_a_resource_override_that_is_not_applied` | unit | `uv run pytest cli/tests/test_deployments.py -k warns_about_a_resource_override -v -p no:cacheprovider` | 2026-12-30T16:42:21+01:00 | macOS arm64, Python 3.14.7, no external service | `cli/tests/test_deployments.py::test_deployments_apply_warns_about_a_resource_override_that_is_not_applied PASSED [100%]` |
| `backend/tests/e2e/test_backup_restore.py::test_backup_and_restore_lifecycle[api-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_backup_restore.py -k "test_backup_and_restore_lifecycle and api-chromium" -v -s --pdb` | 2026-12-30T16:40:59+01:00 | macOS arm64, Python 3.14.7, vCluster 0.37.1 on Docker (Kubernetes v1.36.0) | `PASSED` (on a line of its own, because of `-s`) |
| `backend/tests/e2e/test_backup_restore.py::test_backup_and_restore_lifecycle[ui-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_backup_restore.py -k "(test_environment_clone_lifecycle or test_backup_and_restore_lifecycle) and ui-chromium" -v -s --pdb` | 2026-12-30T16:32:39+01:00 | macOS arm64, Python 3.14.7, vCluster 0.37.1 on Docker (Kubernetes v1.36.0), Playwright 1.64.0 Chromium | `PASSED` (on a line of its own, because of `-s`) |
| `backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[api-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_backup_restore.py backend/tests/e2e/test_pod_scheduling.py -k "test_environment_clone_lifecycle or test_backup_and_restore_lifecycle or test_scheduling_end_to_end" -v -s --pdb` | 2026-12-30T16:17:07+01:00 | macOS arm64, Python 3.14.7, vCluster 0.37.1 on Docker (Kubernetes v1.36.0) | `backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[api-chromium] PASSED` |
| `backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[ui-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_backup_restore.py -k "(test_environment_clone_lifecycle or test_backup_and_restore_lifecycle) and ui-chromium" -v -s --pdb` | 2026-12-30T16:32:39+01:00 | macOS arm64, Python 3.14.7, vCluster 0.37.1 on Docker (Kubernetes v1.36.0), Playwright 1.64.0 Chromium | `backend/tests/e2e/test_backup_restore.py::test_environment_clone_lifecycle[ui-chromium] PASSED` |
| `backend/tests/e2e/test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium]` | e2e | `STYRMIN_IMAGE_VER=local-382 KUBECONFIG=<file without a cluster> uv run pytest backend/tests/e2e/test_backup_restore.py backend/tests/e2e/test_pod_scheduling.py -k "test_environment_clone_lifecycle or test_backup_and_restore_lifecycle or test_scheduling_end_to_end" -v -s --pdb` | 2026-12-30T16:17:07+01:00 | macOS arm64, Python 3.14.7, vCluster 0.37.1 on Docker (Kubernetes v1.36.0) | `backend/tests/e2e/test_pod_scheduling.py::test_scheduling_end_to_end[api-chromium] PASSED` |

## Chunk: Phase 8: Checks on a cluster, documentation and final verification

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T068 | ✅ done | |
| T069 | ✅ done | |

Decisions worth flagging:

- Scenario 7 failed with a loaded database: the kernel stopped the database container during the backup. As T068 asks, the backup command in `hooks.py` now limits the heap of `neo4j-admin`, to a sixteenth of the memory limit. It also sets `-XX:ActiveProcessorCount=2`, because a smaller heap alone was not enough ([measurements](./research.md#a-backup-under-a-2-gib-limit-stopped-the-database-container-until-neo4j-admin-was-given-less-memory)). Without a memory limit, the command runs as before. The restore command is not changed.
- After the change, the backup under a 2 GiB limit left 58 MiB unused. A backup while clients write, and a limit other than 2 GiB, are not verified.
- No end-to-end scenario with a memory limit and a loaded database was added. The integration test runs the backup script with a fake `neo4j-admin` for each case of the limit, and scenario 7 ran it on a cluster with 3,000,000 nodes.
- Scenario 7 deploys `infrahub-enterprise`, whose chart accepts the Neo4j Enterprise license. The end-to-end test of this driver does the same.
- Scenario 8: two methods recover the pod, and T070 can describe both ([results](./research.md#both-recovery-methods-work-after-the-failed-helm-actions)). A recovery after Flux has used its 3 retries is not verified.
- During the restore of scenario 7, `styrminctl backups restore --wait` stopped with HTTP 502 after about 4.5 minutes. The restore went on and completed. The cause is not known.
- `docs/docs/concepts-and-architecture/backups-and-restores.md` says that the `neo4j` strategy runs `neo4j-admin dump`, but the code runs `neo4j-admin database backup`. This error is older than this feature and was not changed.

Lint and format: `uv run invoke format` changes no file on the final code. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001; this chunk changes no YAML file. `uv run invoke validate-graphql` (293 of 293) and `uv run invoke generate-validate` pass.

Regression runs:

- `uv run invoke test`: 6760 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- `uv run pytest backend/tests/e2e/test_infrahub_backup_restore.py -k test_infrahub_enterprise_backup_and_restore_lifecycle -v -s --pdb`, run with the changed backup command and without a memory limit: 1 passed, 1 skipped (`ui-chromium`, because the test is `api_only`), finished at 2026-12-30T18:02:30+01:00.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[2Gi-limit]` | integration | `uv run pytest backend/tests/integration/services/backup/test_strategies.py -k test_neo4j_backup_sizes -v -p no:cacheprovider` | 2026-12-30T17:59:08+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[2Gi-limit] PASSED [ 20%]` |
| `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[8Gi-limit]` | integration | `uv run pytest backend/tests/integration/services/backup/test_strategies.py -k test_neo4j_backup_sizes -v -p no:cacheprovider` | 2026-12-30T17:59:08+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[8Gi-limit] PASSED [ 40%]` |
| `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[settings-of-the-container-win]` | integration | `uv run pytest backend/tests/integration/services/backup/test_strategies.py -k test_neo4j_backup_sizes -v -p no:cacheprovider` | 2026-12-30T17:59:08+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[settings-of-the-container-win] PASSED [ 60%]` |
| `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[no-limit]` | integration | `uv run pytest backend/tests/integration/services/backup/test_strategies.py -k test_neo4j_backup_sizes -v -p no:cacheprovider` | 2026-12-30T17:59:08+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[no-limit] PASSED [ 80%]` |
| `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[no-cgroup-v2-file]` | integration | `uv run pytest backend/tests/integration/services/backup/test_strategies.py -k test_neo4j_backup_sizes -v -p no:cacheprovider` | 2026-12-30T17:59:08+01:00 | macOS arm64, Python 3.14.7, no external service | `backend/tests/integration/services/backup/test_strategies.py::test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit[no-cgroup-v2-file] PASSED [100%]` |

## Chunk: Phase 8: Checks on a cluster, documentation and final verification

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T070 | ✅ done | |
| T071 | ✅ done | |
| T072 | ✅ done | |
| T073 | ✅ done | |
| T074 | ✅ done | |
| T075 | ✅ done | |
| T076 | ✅ done | |
| T077 | ✅ done | |

Decisions worth flagging:

- This chunk holds the documentation tasks only. T078 and T079 are left for a later chunk.
- [ADR-098](../../dev/adr/0098-per-component-resource-overrides.md) has the status `Accepted`. Its open points hold the two points of the plan that the PRD reviewer has not confirmed.
- The heap and page cache sizes of Neo4j on the new page were measured with the Community edition. The page says that the Enterprise edition was checked under a 2 GiB limit only.
- The Neo4j backup under a memory limit is described on the resource overrides page only. `backups-and-restores.md` is not changed.
- Two example diff paths of `dev/knowledge/frontend/deployment-configuration.md` had the keys in the wrong order (`resources.cpu.limit` for `resources.limits.cpu`). They are corrected.
- The paragraph of `docs/docs/reference/styrminctl.md` about unchanged component config on an undeclared component now says that a block with `replicas` and `resources` only is accepted.
- The changelog fragment also says that writes with an invalid quantity or a request above its limit are now refused, because this changes what existing environments and deployments accept.

Lint and format: `uv run invoke format` changes no file. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001, all under `.specify/`; this chunk changes no YAML file. `pnpm build` in `docs/`, which fails on a broken link, passes.

No new or modified tests in this chunk.

## Chunk: Phase 8: Checks on a cluster, documentation and final verification

| Task | Outcome | Reason when not done |
|------|---------|----------------------|
| T078 | ✅ done | |
| T079 | ✅ done | |

Decisions worth flagging:

- **A defect found by the manual checks is fixed.** At 80 columns, `styrminctl deployments get` cut the resource names, so two extended resources could not be told apart. The `component` and `resource` columns are now never cut.
- **Not fixed and not investigated.** The Networking card of the web UI showed `http://:8080` as the External URL of the demo environment. This branch does not change `NetworkingSummary.tsx`.
- The demo ran an image built from the branch instead of `latest`, which other worktrees of this machine use: the steps of `uv run invoke start` ran one by one with the tag `local-382`. Every command used a temporary kubeconfig.
- Scenario 6 needs an extended resource on the node, so `example.com/dongle` was added with `kubectl patch node`.
- [Scenario 8](./quickstart.md#scenario-8-recover-a-statefulset-pod-that-kubernetes-does-not-replace) says that the chart limit of `cache` and `message-queue` is below a large request. With chart 4.19.2, these containers have no requests and no limits. The quickstart was not changed.
- `test_infrahub_backup_restore.py` was not run again: this branch does not change it, and it passed in T068 with the backup command, which has not changed since.
- With `DO_NOT_TRACK=1` in the shell, five tests that this branch does not change fail ([evidence](./e2e-evidence.md#checks-on-the-final-code-t079)).
- All the tasks of `tasks.md` are ticked. This run did not push the branch and opened no pull request.

Lint and format: `uv run invoke format` changes no file on the final code. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as in T001, all under `.specify/`; this chunk changes no YAML file. `uv run invoke validate-graphql` (293 of 293) and `uv run invoke generate-validate` pass.

Regression runs, on the final code ([evidence](./e2e-evidence.md#checks-on-the-final-code-t079)):

- `uv run invoke test`: 6760 passed, 3 skipped, 1 failed. The failed test is the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- `uv run pytest python_sdk/tests`: 679 passed, 1 xfailed. `uv run pytest cli/tests`: 511 passed.
- In `frontend/`: `pnpm test` passed with 1429 tests, `pnpm build` passed, and `pnpm lint` passed with the 35 warnings it had before. In `docs/`: `pnpm install` and `pnpm build` passed.
- The five end-to-end tests that this branch changes passed, one run at a time, in both variants for the two tests that have two.
- `git diff origin/develop -- backend/styrmin_backend/db helm driver` shows no difference.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `cli/tests/test_deployments.py::test_deployments_get_keeps_the_resource_names_whole_in_a_narrow_terminal` | unit | `uv run pytest cli/tests/test_deployments.py -k narrow_terminal -v -p no:cacheprovider` | 2026-12-30T20:01:42+01:00 | macOS arm64, Python 3.14.7, no external service | `cli/tests/test_deployments.py::test_deployments_get_keeps_the_resource_names_whole_in_a_narrow_terminal PASSED [100%]` |

## Review

Review mode: fallback (built-in reviewer, reduced depth)
Why not a full review: the agents of the `pr-review-toolkit` plugin are not available. `code-review` in this repository is the project's own [three-perspective review](../../.claude/skills/code-review/SKILL.md) and not the `/code-review` command of Claude Code. Its only argument is an issue number, so it cannot review the range `f77218fb..HEAD`.
Simplification pass: n/a in this mode

One subagent with no earlier context reviewed `f77218fb..213b919e`. The two high findings were reproduced against the server with the SDK (SQLite, temporary tests, removed). The medium and low findings were checked in the code. Line numbers are those of `213b919e`.

| Severity | File | Line | Summary | Fixed or deferred |
|----------|------|------|---------|-------------------|
| high | `python_sdk/src/styrmin_sdk/resources/deployments.py` | 1219 | An `apply` that ended `unchanged` printed no warning for a resource override that is not applied. FR-008 and the [documentation of resource overrides](../../docs/docs/concepts-and-architecture/resource-overrides.md) say that `apply` warns while the manifest still holds the override. | Fixed: an `unchanged` outcome now lists the resource overrides that are not applied, and `styrminctl` prints their warnings. The other kinds of override are still reported on an `updated` outcome only, as before this feature. |
| high | `python_sdk/src/styrmin_sdk/resources/deployments.py` | 743 | `scale` removes the deployment-level settings of the stored config, such as `env_vars` and `scheduling`, because it sends only `components` and `services`, and `updateDeployment` replaces the whole config. | Deferred: this change did not cause it. The base commit has the same `scale` and the same full replacement, and `scale` keeps every resource override, as FR-013 requires. A fix means rebuilding every other field of `UpdateDeploymentInput` from the stored config in the SDK, or adding a mutation, which changes the GraphQL schema. It needs its own issue. |
| medium | `backend/styrmin_backend/agent/service/kubernetes/velero/hooks.py` | 148 | The Neo4j backup reads the memory limit from the cgroup v2 file `/sys/fs/cgroup/memory.max` only, so on a node with cgroup v1 it runs as before this feature. The documentation says that a container with a memory limit gets the smaller settings, and names cgroup v1 only among the cases that were not checked. | Deferred: not high severity. |
| low | `docs/docs/concepts-and-architecture/resource-overrides.md` | 384 | The rollback steps do not mention backups that were taken while an override was set. The base release refuses the `resources` key, so after a restore of such a backup it cannot record the restored instance as active. The refusal was run on the base model; the restore was read in the code, not run. | Deferred: low severity. |
| low | `backend/styrmin_backend/services/context.py` | 397 | With `inject.resources: false`, the scheduling values in the driver context still include the override, so a driver template that renders them applies values that are shown as not applied. No driver under `driver/` reads them. | Deferred: low severity. FR-002 asks the context to hold the effective values. |
| low | `python_sdk/src/styrmin_sdk/resources/deployments.py` | 233 | A misspelled `resources` key in a `--config` payload, such as `resourses`, is still dropped, so the command removes the stored override and reports success. FR-017 covers only the keys under `resources`. | Deferred: low severity. |
| low | `python_sdk/src/styrmin_sdk/driver_format/context/validation/resources/quantity.py` | 71 | A fractional `extended` quantity, such as `"0.5"` for `nvidia.com/gpu`, is accepted. Kubernetes [allows only whole numbers for extended resources](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/), so the workload is refused. | Deferred: low severity. |
| low | `dev/knowledge/agent/overview.md` | 125 | The table of post-render patches does not say that `ResourcesPatch` leaves out `Deployment` and `StatefulSet` for a component with an applied override. | Deferred: low severity. |
| low | `backend/styrmin_backend/services/scheduling/patch_builder.py` | 107 | The docstring of `build_resources_patches` describes a strategic merge with a wildcard container name, but the patch is a JSON6902 `replace` on the first container. The sentence was there before this change. | Deferred: low severity. |

Tests after the fixes:

- `uv run pytest python_sdk/tests`: 680 passed, 1 xfailed. `uv run pytest cli/tests`: 511 passed.
- The backend test files that use the SDK: 241 passed. They are:
  - `test_reference.py`;
  - `cli/test_server.py`;
  - `test_sdk_scale_keeps_service_overrides.py`;
  - `test_service_ingress_manifest_apply.py`;
  - `test_deployment_noop_propagation.py`.
- A temporary test, removed afterwards, ran `apply` twice with one manifest against the server (SQLite). The second run ended `unchanged` and listed both overrides that are not applied.
- `uv run invoke test` was stopped at the 10-minute time limit of the tool that ran it, so it did not finish. Its only failure until then was the telemetry test that [already failed on macOS](./e2e-evidence.md#one-telemetry-test-fails-on-macos).
- The end-to-end tests were not run again. The fix adds a read only when a manifest that changes nothing holds a resource override, and no end-to-end test applies such a manifest.
- `uv run invoke format` changes no file. In `uv run invoke lint`, ruff, ty and rumdl pass, and yamllint fails with the same 27 errors as before any change, all under `.specify/`.

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| `python_sdk/tests/test_deployments.py::test_apply_that_changes_nothing_still_lists_a_resource_override_that_does_not_apply` | unit | `uv run pytest "python_sdk/tests/test_deployments.py::test_apply_that_changes_nothing_still_lists_a_resource_override_that_does_not_apply" -v -p no:cacheprovider` | 2026-12-30T22:07:16+01:00 | macOS arm64, Python 3.14.7, no external service | `python_sdk/tests/test_deployments.py::test_apply_that_changes_nothing_still_lists_a_resource_override_that_does_not_apply PASSED [100%]` |
