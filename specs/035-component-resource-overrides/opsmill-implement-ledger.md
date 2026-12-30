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
