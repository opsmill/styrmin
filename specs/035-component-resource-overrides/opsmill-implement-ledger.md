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
