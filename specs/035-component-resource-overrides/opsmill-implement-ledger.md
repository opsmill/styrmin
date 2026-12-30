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
