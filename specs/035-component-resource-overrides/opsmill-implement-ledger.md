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
