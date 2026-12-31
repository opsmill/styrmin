# Critique of the specification and the plan

**Date**: 2026-12-28. Written by Claude before the implementation. Each finding has its result.

## Product

| Id | Severity | Finding | Result |
|---|---|---|---|
| P1 | High | A person outside OpsMill cannot build Styrmin, because Stafett is private. | Not solved by code. It is an open question in the specification and in the report. |
| P2 | High | An upgrade of Styrmin restarts the process that executes workflows. | User Story 2 has priority P1, and D4 describes the rule. |
| P3 | Medium | Operators lose the Prefect web interface. | Recorded. The user API of Stafett stays closed, so no new access rules are needed. |
| P4 | Medium | An operator can start the upgrade during a backup. | The upgrade guide says to wait for running work, and the revision fails what remains. |

## Engineering

| Id | Severity | Finding | Result |
|---|---|---|---|
| E1 | High | Stafett repeats a failed child when its parent is executed again, so a hook could run twice. | D5: the agent refuses a second attempt. |
| E2 | High | A step parent in the context would be wrong for a child task of a hook. | D9: the parent record is an input. |
| E3 | High | With SQLite, a second connection cannot write while the service has an open transaction. | D10: the starter always uses the connection of the unit of work. `cancel` runs only in `settle_run`, outside a transaction. |
| E4 | High | An agent could start agent work with another deployment, because Stafett lets a worker start each task that it executes. | The deployment comes from the context, which the worker cannot set. The server compares the record in the inputs with it. |
| E5 | Medium | A clone waits up to two hours and uses a worker slot. | Server workflows are coroutines that wait. The worker has 50 slots. |
| E6 | Medium | A token of the agent that changes during work makes the agent lose requests. | The identity has a constant name, so the new token keeps the runs. The agent reads the token file for each request. |
| E7 | Medium | Retention deletes runs after 30 days. | Styrmin copies the result and the error to its own records. |
| E8 | Low | `test_migrations_match_models` would report the Stafett tables. | D16: the comparison ignores them. |
