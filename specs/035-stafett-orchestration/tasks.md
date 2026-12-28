# Tasks: Orchestration with Stafett

**Input**: [spec.md](spec.md), [plan.md](plan.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/agent-api.md](contracts/agent-api.md)

## Phase 1: Preparation

- [x] T001 Merge the branch of [pull request 661](https://github.com/opsmill/styrmin/pull/661) as the base (D1)
- [x] T002 Add `vendor/stafett` as a submodule and as a uv path dependency (D17)

## Phase 2: Features that Stafett did not have

On the branch `claude/styrmin-orchestration` of [opsmill/stafett](https://github.com/opsmill/stafett).

- [x] T003 Checkpoints of a run (D18)
- [x] T004 `check_lease`, so that Styrmin can refuse a request of an agent that lost its run (D18)
- [x] T005 A remote worker that runs inside another program (D18)
- [x] T006 A time limit for the start of a child run (D18)
- [x] T007 The creation of the tables in an existing database (D18)
- [x] T008 The start of a child run in the transaction of the caller (D20)

## Phase 3: User Story 1, deploy and upgrade without Prefect

- [x] T009 Declare the workflows and the agent operations in `orchestration/tasks.py` (D2)
- [x] T010 Start the workflows in the transaction of the request (D10, D11)
- [x] T011 Run `apply_state` and `run_job` as Stafett tasks
- [x] T012 Run the agent as a remote Stafett worker, with Monty unchanged (D5, D6)
- [x] T013 Run the primitives of hooks as child runs (D8)
- [x] T014 Serve inputs, credentials and steps to the agent with GraphQL (D7, D14)

## Phase 4: User Story 2, continue after a restart of the server

- [x] T015 Make each workflow repeatable, with a fixed key for each child run (D4)
- [x] T016 End the records of a run that failed or was cancelled: `settle_run`, `repair_orphans` (D12, D21)

## Phase 5: User Story 3, recover after the loss of the agent

- [x] T017 Continue Velero backups and restores from a checkpoint (D5, D6)
- [x] T018 Fail every other operation with `AGENT_LOST`, and never repeat a hook

## Phase 6: User Story 4, fewer components to operate

- [x] T019 Alembic revision that adds the tables and fails unfinished work (D16, D19, D23)
- [x] T020 Remove Prefect and the task worker from the Helm charts, Compose, the image and CI
- [x] T021 Authenticate the agent and give administrators read access to the runs (D15, D22)

## Phase 7: Tests

- [x] T022 Move the unit, integration and functional tests to Stafett
- [x] T023 Integration tests of restart, cancellation, lost agent, trigger and repair in `backend/tests/integration/orchestration/`
- [x] T024 Rewrite the E2E tests that read Prefect, and add `test_server_restart_recovery.py`
- [ ] T025 Run the whole E2E suite on vCluster. See [local-validation.md](local-validation.md) for the tests that ran and the cluster they ran on

## Phase 8: Documentation

- [x] T026 User documentation, knowledge pages, guides, guidelines, `CONTEXT.md`, constitution 1.6.0
- [x] T027 [ADR-097](../../dev/adr/0097-stafett-replaces-prefect.md) and the status of the ADRs that it changes
- [x] T028 Changelog fragments

## After the next release

- [ ] T029 Drop `task.prefect_flow_run_id` and `backupschedule.prefect_deployment_id` (D23)
- [ ] T030 Decide whether to remove the `styrmin-actions` account, `recordStep` and `startedByStepId` (D24)
