---

description: "Task list for the agent without Prefect"
---

# Tasks: Agent without Prefect

**Input**: Design documents from `specs/agent-without-prefect/`: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md), [critique](critiques/critique-20261220-1900.md).

**Prerequisites**: plan.md, spec.md, research.md, data-model.md and contracts/ are complete.

**Tests**: Required. Constitution §V requires an E2E test per user-visible flow with local PASS evidence, and a propagation test for every GraphQL change. The spec gives a verification method for every requirement.

**Organization**: Phases 1 and 2 build the transport and the identity that every journey needs, following steps 1 to 3 of the brief's delivery order. Phases 3 to 6 follow the four P1 journeys. Phase 7 removes Prefect from the agent and adds the cutover. Phase 8 holds documentation, measurements and the final verification. The release is one cutover: no phase is released alone.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependency on an incomplete task)
- **[Story]**: The user story the task belongs to (US1 to US4)
- Paths are relative to the repository root. `B/` stands for `backend/styrmin_backend/`, and `T/` stands for `backend/tests/`.

## Rules that apply to every task

- Run `uv run invoke format lint` before each commit (constitution §VI).
- After any change under `B/api/schema/` or to a `.graphql` file: run `uv run styrmin export graphql-schema schema.graphql`, `uv run invoke generate` and `uv run invoke validate-graphql`. Each new or changed field needs a propagation test ([`dev/guides/graphql-propagation-tests.md`](../../dev/guides/graphql-propagation-tests.md)).
- Write all GraphQL operations in their own `.graphql` files, one operation per file, loaded with `load_query()` ([`AGENTS.md`](../../AGENTS.md)).
- Run E2E tests with `--pdb`, prefixed with `sleep infinity |` in a non-interactive shell. Record local PASS evidence (node id, command, ISO timestamp, vCluster id and kubeconfig path, and the verbatim `PASSED` line) in `specs/agent-without-prefect/e2e-evidence.md`.
- Raise every new error as a `ServiceError` subclass with an `error_code` (constitution §IV).
- Never write a credential into an `agentoperation` row, a step, a log line or an error. Pass every agent-written message through `B/agent/redaction.py` once it exists (T040).

---

## Phase 1: Setup

**Purpose**: Dependency, shard and package skeletons.

- [X] T001 Add `pydantic-monty==1.7.0` (exact pin, research R7) to `backend/pyproject.toml` and run `uv lock`. Check that `uv sync` installs `pydantic-monty-client` and `pydantic-monty-runtime` on linux/amd64. Record the image size before and after in `specs/agent-without-prefect/benchmarks.md` (critique E12). This is a governance gate: a new dependency.
- [X] T002 [P] Add the shard `shard_agent_recovery` to `_VALID_SHARDS` in `T/e2e/conftest.py`, to the marker list in `pyproject.toml` (`[tool.pytest.ini_options]` markers), and to the E2E matrix in `.github/workflows/ci.yml`. Document it in `dev/guides/e2e-parallelism.md`. This is a governance gate: a CI change.
- [X] T003 [P] Create the empty packages `B/services/agent_operations/__init__.py`, `B/agent/runtime/__init__.py`, `B/agent/handlers/__init__.py` and `B/agent/actions/__init__.py`, and the query folder `B/agent/runtime/graphql/`.
- [ ] T004 [P] Record the "before" measurements of research R14 on `develop`: agent memory idle and during one upgrade, the agent chart values and Secrets an administrator sets, and the time from `arun_deployment` to the flow run reaching RUNNING. Write the script `tasks/benchmarks/agent_baseline.py` and the invoke task `benchmark-agent` in `tasks/__init__.py`. Write the results to `specs/agent-without-prefect/benchmarks.md`.

---

## Phase 2: Foundational (blocking prerequisites)

**Purpose**: The agent identity, the authenticated entry points (#396), agent operations with leases, the sweeper, reservations, the agent runtime loop, and the first handlers (`update_instance`, `run_job_command`, `sync_bsl`). Brief delivery steps 1 to 3, except Velero.

**⚠️ CRITICAL**: No user-story phase can start until this phase is complete.

### Data model

- [X] T005 Add the model `AgentOperation` (table `agentoperation`) to `B/db/models.py` with the columns of [data-model.md](data-model.md):
  - `kind` is an enum with the 7 kinds.
  - `status` is an enum: `pending`, `running`, `succeeded`, `failed`.
  - `recovery` is an enum: `fail`, `resume`.
  - `attempt` is an integer, "default 1", "at most 3".
  - `claim_deadline` is "`created_at + 10 min`, and reset when an operation is resumed".
  - `lease_expires_at` is "`now() + 30 s`, using the database clock".
  - A check constraint enforces "at most one of `task_id`, `backup_id`, `restore_id` is set".
  - Add the indexes `(status, counts_toward_capacity, created_at)`, `(status, lease_expires_at)`, `(task_id)`, `(backup_id)` and `(restore_id)`.
- [X] T006 Add the model `DeploymentReservation` (table `deploymentreservation`) to `B/db/models.py`, with `deployment_id` as the primary key ("FK `deployment.id` ON DELETE CASCADE"), `holder_kind` as an enum (`task`, `backup`, `restore`), `holder_id` as a UUID, and `created_at`.
- [X] T007 Add `actions_source: str | None` ("The text of `actions.py`, stored when the driver is loaded. Null when the driver declares no actions.") to `ApplicationDriverVersion` in `B/db/models.py`.
- [X] T008 Generate one Alembic revision for T005 to T007 in `B/db/migrations/versions/`, with a working `downgrade` (critique P6). Follow [`dev/guides/database-migrations.md`](../../dev/guides/database-migrations.md). Run `styrmin db migrate` against a database at the previous head. This is a governance gate: a database change.
- [X] T009 [P] Create `B/domain/agent_operations.py` with:
  - `AgentOperationKind`;
  - one Pydantic `Arguments` model and one `Result` model per kind, as in the table in [contracts/operation-kinds.md](contracts/operation-kinds.md). Arguments are ids and non-sensitive values only, and there are no context, custom resource body, source or environment-value fields (critique E2);
  - the checkpoint names per resumable kind;
  - `RecoveryObservation` and `RecoveryDecision`;
  - the fixed recovery class per kind (research R5).
- [X] T010 [P] Add the typed errors to the service error module that `B/services/` uses: `DeploymentBusyError` (`DEPLOYMENT_BUSY`, carrying `holder_kind`, `holder_id` and the holder's type of work in its message, critique P4), `AgentLeaseInvalidError` (`AGENT_LEASE_INVALID`), `AgentProtocolMismatchError` (`AGENT_PROTOCOL_MISMATCH`), `DeploymentScopeViolationError` (`DEPLOYMENT_SCOPE_VIOLATION`), `ComponentNotInVersionError` (`COMPONENT_NOT_IN_VERSION`), `RequiredSecretMissingError` (`REQUIRED_SECRET_MISSING`) and `IncompatibleDriverActionError` (`INCOMPATIBLE_DRIVER_ACTION`).
- [X] T011 Create `B/repository/agent_operation.py`. It provides:
  - `create`;
  - `claim(top_level_capacity, holder)`, using `SELECT … FOR UPDATE SKIP LOCKED` and ordering by `created_at`. Rows with `counts_toward_capacity = false` are always returned; others only up to the capacity;
  - `renew`;
  - `complete`;
  - `record_checkpoint`;
  - `list_expired`, `list_unclaimed_past_deadline` and `fail_non_terminal_for_parent`.

  Every time is computed in SQL with `now()`. Depends on T005 and T009.
- [X] T012 [P] Create `B/repository/deployment_reservation.py` with `acquire` (an INSERT whose duplicate key is turned into `DeploymentBusyError`), `release_if_settled(deployment_id)` and `list_releasable`. Depends on T006 and T010.

### Agent identity and authenticated entry points (#396)

- [X] T013 In `B/services/auth/bootstrap.py`, add `AGENT_SERVICE_ACCOUNT = "styrmin-agent"` and `ensure_agent_service_account()`, with role `READ_ONLY` and password hash `"!"`, following `ensure_actions_service_account`. Add `ensure_agent_token(token)`: hash the token, upsert one session with `expires_at = now + 365 days`, and delete every other `styrmin-agent` session (research R2). Call both at server startup when `STYRMIN_AGENT_TOKEN` is set, from the startup path in `B/server/app.py`.
- [X] T014 Refuse `styrmin-agent` in `login` (`B/services/auth/login.py`), `createUser` and `resetUserPassword` (`B/services/auth/users.py`), and `changePassword` (`B/services/auth/password_change.py`), as each already refuses `styrmin-actions`.
- [X] T015 Add `IsAgentServiceAccount` to `B/api/auth/permissions.py`, modelled on `IsActionsServiceAccount`. Add a request check for the header `X-Styrmin-Agent-Protocol: 1` on agent requests, which raises `AgentProtocolMismatchError` (HTTP 426) (research R12).
- [X] T016 Gate the existing entry points (research R11):
  - `reportPodStatuses` and `reportDeploymentStatuses` require `[RequiresRole(READ_ONLY), IsAgentServiceAccount()]`.
  - `callback` requires `IsActionsServiceAccount`.
  - `environments` requires `READ_ONLY`.
  - Remove these from `B/api/auth/allowlist.py`, so the allow-list holds only `login`, `logout`, `currentUser` and `ok`. Remove the `TODO(#396)` comments.

  Edit `B/api/schema/mutation.py` and `B/api/schema/query.py`, and update `T/unit/api/test_mutation_authz_coverage.py`. This is a governance gate: an authentication change.
- [X] T017 Wrap the post of `orchestration_callback` in `B/agent/tasks/orchestration.py` in `action_api_token()` and send the bearer token, so that the gated `callback` keeps working from the task-worker.
- [X] T018 Add an authentication dependency to `GET /deployments/{id}/context` in `B/api/rest/deployments.py`. It reuses `_resolve_current_user` from `B/api/dependency.py` and returns 401 without a session, and 403 unless the caller is `styrmin-agent` or has at least `READ_WRITE`.
- [X] T019 [P] Unit tests in `T/unit/services/auth/test_agent_service_account.py` for:
  - the bootstrap is idempotent;
  - rotation deletes the old session;
  - login, password reset and creation are refused for the name;
  - the protocol header is enforced.
- [X] T020 [P] Functional tests in `T/functional/graphql/test_agent_entry_points_auth.py`:
  - anonymous calls to `reportPodStatuses`, `reportDeploymentStatuses`, `environments` and `callback`, and to the REST context route, are rejected (FR-005, SC-005);
  - a `READ_WRITE` user calling `reportPodStatuses` is rejected;
  - the agent token cannot call `createUser`, `updateDeploymentVersion` or `stopComponents` (FR-006).

### Agent API (server side)

- [X] T021 Create `B/services/agent_operations/leases.py` with the claim, renew, complete, checkpoint, observe, step, child-task, input and credentials rules of [contracts/agent-api.graphql](contracts/agent-api.graphql). Every lease-scoped call checks that the status is `running`, the lease id matches and `lease_expires_at > now()`, and raises `AgentLeaseInvalidError` otherwise (FR-018). The step parent comes from the row and never from the input. A child task always targets the row's `deployment_id`. Depends on T011.
- [X] T022 Create `B/services/agent_operations/inputs.py`. It builds `AgentOperationInput` on each request from existing records and never stores it (critique E2):
  - the instance and the previous instance, from `ApplicationInstance.context`;
  - `actionsSource`, from `ApplicationDriverVersion.actions_source`;
  - the Velero Backup and Restore bodies, with the builders currently called in `B/workflows/templates/backup.py`;
  - the counterpart custom resource body, with `_build_counterpart_crd_body`.
- [X] T023 Create `B/services/agent_operations/credentials.py`. It returns the storage location keys for a running `sync_bsl` operation from the server-side Prefect Secret block ([ADR-074](../../dev/adr/0074-bsl-keys-passed-to-flows-in-prefect-secret-block.md)). It returns the `runJob` environment values for a running `run_job_command` operation from the block `styrmin-job-<task_id>-env`. It refuses every other kind, and any operation that is not running or whose lease does not match.
- [X] T024 Create `B/api/schema/agent.py` with the types, queries and mutations of [contracts/agent-api.graphql](contracts/agent-api.graphql): `agentDeployments`, `agentTask`, `agentOperationCredentials`, `agentOperationInput`, `claimAgentOperations`, `renewAgentOperationLease`, `completeAgentOperation`, `recordAgentOperationCheckpoint`, `observeAgentOperation`, `recordAgentOperationStep` and `startAgentChildTask`. Each requires `[RequiresRole(READ_ONLY), IsAgentServiceAccount()]`. Wire them into `B/api/schema/query.py` and `B/api/schema/mutation.py`, then regenerate `schema.graphql` and the SDK types. This is a governance gate: a GraphQL change.
- [X] T025 [P] Propagation tests for every field of T024 in `T/unit/api/graphql/test_agent_api_propagation.py`. Cover the claim (`SKIP LOCKED` with two concurrent claims), renew, complete, checkpoint, step, child task, input, credentials and `agentDeployments`.
- [X] T026 [P] Unit tests for the lease rules in `T/unit/services/agent_operations/test_leases.py`. Requests under an expired, a wrong, or a completed lease are rejected for each lease-scoped call, credentials included (FR-018). A child task cannot target another deployment (FR-008). The step parent cannot be chosen.

### Dispatch, sweeper and reservations

- [X] T027 Create `B/services/agent_operations/dispatch.py` with `run_agent_operation(kind, arguments, parent, deployment_id, wait: bool)`:
  - It creates the row with `counts_toward_capacity = False` when the parent task has `started_by_step_id` (research R6), and sets `claim_deadline`.
  - When `wait` is true, it polls every 1 s for 30 s and then every 5 s (critique E9).
  - It returns the result, or raises `RuntimeError` with the redacted `error` and `error_code`, as `run_deployment_or_fail` does today.
- [X] T028 Create `B/services/agent_operations/sweeper.py`. It runs every 10 s and does the following:
  1. It handles expired leases by recovery class (research R5): fail with `AGENT_LOST`, or return to `pending` with `attempt + 1` and a reset `claim_deadline` until attempt 3.
  2. It fails pending operations past `claim_deadline` with `AGENT_UNAVAILABLE` (critique E4).
  3. It releases reservations whose holder is terminal and has no `running` operation (critique E1).
  4. It logs one structured line per action, and warns when operations have been pending with no claim for 5 minutes (critique E11).

  Use `SKIP LOCKED` so several server replicas do not collide. Start it in the application lifespan in `B/server/app.py`.
- [X] T029 In the services that move a task, backup or restore to a terminal state, call `fail_non_terminal_for_parent` with `PARENT_ENDED` and then `release_if_settled`, in the same unit of work (critique E1). These are `update_task_state` in `B/services/tasks.py` and the backup and restore status updates in `B/services/backup/service.py`.
- [X] T030 Create `B/services/reservations.py` with `acquire_for(holder_kind, holder_id, deployment_id, uow)` and `is_child_of_holder(started_by_step_id, deployment_id)`. Call `acquire_for` in the same transaction that creates each holder:
  - the deployment create, update, upgrade and delete paths in `B/services/deployment.py`;
  - `stop_components`, `start_components` and `run_job` in `B/services/primitives.py`, skipped when `started_by_step_id` belongs to the holder's task;
  - `create_backup` and `create_restore` in `B/services/backup/service.py`.

  Environment backup, restore and clone reserve each constituent. A busy constituent is recorded as a constituent error, in `B/services/backup/environment.py` and `B/services/backup/clone.py` (research R4).
- [X] T031 [P] Unit tests in `T/unit/services/test_deployment_reservation.py`:
  - an upgrade and a restore raced on one deployment produce exactly one winner and one `DEPLOYMENT_BUSY` naming the winner, and the loser changes nothing (FR-022, FR-024);
  - a child task with `started_by_step_id` passes;
  - read-only queries are unaffected;
  - the reservation is kept while a `PARENT_ENDED` operation still runs (critique E10).
- [X] T032 [P] Unit tests in `T/unit/services/agent_operations/test_sweeper.py`. An expired lease is reflected within 40 s of the last renewal (SC-007). Resume stops after 3 attempts. `AGENT_UNAVAILABLE` is set after the deadline. Reservation repair works.

### Agent runtime (agent side)

- [X] T033 Create `B/agent/runtime/client.py`, the authenticated agent API client.
  - It reads the token from the file named by `STYRMIN_AGENT_TOKEN_FILE` and never from the environment.
  - It sends `Authorization: Bearer` and `X-Styrmin-Agent-Protocol: 1` on every request.
  - It loads one `.graphql` file per operation from `B/agent/runtime/graphql/`, for example `claim_agent_operations.graphql` and `renew_agent_operation_lease.graphql`.
  - It raises a dedicated `LeaseLost` exception on `AGENT_LEASE_INVALID`.
- [X] T034 Create `B/agent/runtime/loop.py`.
  - It claims with `topLevelCapacity = agent.maxConcurrentOperations - running top-level`.
  - It runs each claimed operation as an asyncio task with a sibling renewal task that renews every 10 s.
  - It cancels the handler on `LeaseLost` and leaves cluster objects in place (critique E1).
  - It completes the operation with a redacted outcome and keeps no state on disk (FR-028).
- [X] T035 Add the settings `max_concurrent_operations` (default 8), `actions_max_memory_mb` (64), `actions_max_cpu_seconds` (30), `actions_timeout_seconds` (3600) and `agent_token_file` to `AgentSettings` in `B/config.py`. Remove the use of `api_token` / `STYRMIN_TOKEN` for agent work.
- [X] T036 Rewrite `B/agent/steps/reporter.py` so that `StepReporter` is built from `(client, operation_id, lease_id)` and records through `recordAgentOperationStep`. Remove `from_env`, the import of `prefect.states.format_exception` and the parent-from-environment code.
- [X] T037 Update `B/agent/status/reporter.py`. It uses `agentDeployments` through a new `B/agent/status/list_agent_deployments.graphql`, which replaces `list_deployments_for_status.graphql`, and sends the agent token and protocol header on all three calls.
- [X] T038 Update `B/operator/state.py` so that `fetch_context` sends the agent token and protocol header.
- [X] T039 Run the operation loop next to kopf and the status reporter in `B/entrypoint/combined.py`. Keep the Prefect worker until T091, so intermediate commits still run the existing E2E tests.
- [X] T040 [P] Create `B/agent/redaction.py`. It has one function that removes the running operation's known credential values and the patterns already handled by `redact_secrets`. Use it in the loop, `StepReporter`, handler errors and the Monty output capture (FR-019).
- [X] T041 [P] Unit tests in `T/unit/agent/runtime/test_loop.py`:
  - capacity counts only top-level operations;
  - renewal happens every 10 s;
  - `LeaseLost` cancels the handler and writes nothing more;
  - no file is written.

  Also add `T/unit/agent/test_redaction.py`: with test credentials, none appears in completed rows, steps or log records (FR-017, FR-019, SC-006).

### First handlers: `update_instance`, `run_job_command`, `sync_bsl`

- [X] T042 Create `B/agent/handlers/update_instance.py` from the body of `update_instance_crd` (`B/agent/tasks/orchestration.py:983-1014`). It writes the `StyrminDeployment` and the service aliases, records steps through the new `StepReporter`, and fetches the instance with `agentOperationInput`.
- [X] T043 Create `B/agent/handlers/run_job_command.py` from `run_job_command` (`orchestration.py:486-589`):
  - the Job name is `job-run-<task_id>`, labelled `styrmin.io/task-id`;
  - it fails if that Job already exists (FR-027);
  - it takes the environment values from `agentOperationCredentials`.

  In the server-side `run_job` (`orchestration.py:450-483`), store the environment values in the Prefect Secret block `styrmin-job-<task_id>-env`, keep only `env_names` in the arguments, call `run_agent_operation`, and delete the block when the operation ends (critique E2).
- [X] T044 Create `B/agent/handlers/sync_bsl.py` from `B/workflows/templates/bsl_sync.py`, taking the keys from `agentOperationCredentials`. `create` updates an existing credentials Secret instead of failing on 409 (in `B/agent/service/kubernetes/velero/client.py`). In `B/api/schema/mutation.py`, the three storage location mutations call `run_agent_operation(..., wait=False)` instead of `run_action`.
- [X] T045 Switch `Remediation.apply` (`B/services/reconciliation/remediation.py:67`) to `run_agent_operation` for `update_instance`, keeping the Prefect path for `create_instance` and `upgrade_instance` until US1. Pass `instance_id` only (critique E2).
- [X] T046 [P] Unit tests in `T/unit/agent/handlers/test_run_job_command.py` (fixed name, refusal of an existing Job, values only from credentials) and `T/unit/agent/handlers/test_sync_bsl.py` (create converges after a partial failure).
- [ ] T047 Run the existing E2E tests that use these paths on the new transport: `T/e2e/test_backup_restore.py::test_renamed_bsl_cluster_objects_follow_the_location_id` (`sync_bsl`), `T/e2e/test_deploy_app.py` (`update_instance`), and the component start and stop tests in `T/e2e/test_task_steps.py`. Record the evidence.

**Checkpoint**: Agents authenticate. Agent operations, leases, the sweeper and reservations work. Jobs, storage location operations and instance updates run without Prefect on the agent.

---

## Phase 3: User Story 1 — Upgrade with a migration against the right version (Priority: P1) 🎯 MVP

**Goal**: A user upgrades Infrahub from A to B. The hook prepares with A, migrates with B and restarts components, and every step outcome is visible. Brief delivery steps 4 and 5.

**Independent Test**: [quickstart.md](quickstart.md) section 2, `test_agent_upgrade_previous_target.py`.

### Tests for User Story 1

- [X] T048 [P] [US1] Unit tests in `T/unit/agent/actions/test_monty_host.py` with real Monty and stub primitives. All five bundled actions in the new format run with the expected call sequence. Print output reaches the step. A raised `RuntimeError` fails the step with its message.
- [X] T049 [P] [US1] Unit tests in `T/unit/agent/actions/test_component_profiles.py`:
  - `previous` and `target` select the right image, env, envFrom and labels for A and B (FR-010, FR-012);
  - the selection stays the same after the live workload changes (FR-013);
  - a component that exists only in B fails with `previous` and names the component and the version (FR-014);
  - `valueFrom` stays a reference (FR-015);
  - a missing Secret or key fails before the Job is created, with no fallback (FR-016);
  - tagged, digest-pinned and overridden images resolve (FR-011);
  - a named image or an undeclared component is refused (FR-009).
- [X] T050 [P] [US1] Unit tests in `T/unit/services/driver/test_action_load_checks.py`. Each is rejected with `INCOMPATIBLE_DRIVER_ACTION`, naming the action, the file and the line, and linking to the migration page (FR-031, critique P3):
  - an old-format driver (`from prefect import`, `@flow`);
  - an action importing `requests`;
  - a call with a wrong argument;
  - an unknown primitive.
- [X] T051 [P] [US1] Unit tests in `T/unit/agent/handlers/test_upgrade_order.py` for the order of research R8:
  - with a core hook: pre hook, then core hook, then target write only if not yet applied, then aliases, then post hook;
  - both the stop-then-upgrade and the upgrade-then-stop orders (critique E3);
  - without a core hook, the current order.

### Implementation for User Story 1

- [X] T052 [US1] Read and test the assumption recorded at `B/agent/tasks/orchestration.py:1032-1038`, which explains why the target is written before the hooks. Record the finding in [research.md](research.md) R8 before changing the order. If the assumption still holds, stop and raise it for review (plan, Risks).
- [X] T053 [US1] Store the action source. In `B/services/driver/loaders.py` and `B/services/applications.py`, store the text of `actions.py` in `ApplicationDriverVersion.actions_source` when `spec.actions` is not empty.
- [X] T054 [US1] Create `B/services/driver/action_checks.py`, the load-time checks:
  - an AST check rejects `prefect` imports, decorators and any import other than `styrmin_backend.actions` and the Monty standard modules;
  - a Monty type check with the stub from [contracts/action-primitives.pyi](contracts/action-primitives.pyi), shipped as `B/agent/actions/sandbox_actions.pyi` (renamed from `primitives.pyi` in T058: a stub next to `primitives.py` hides that module from type checkers).

  Call it from `UserActionsValidator` in `python_sdk/src/styrmin_sdk/driver_format/checks.py`, or from the driver load path in `B/services/driver/`, whichever runs on the server. Raise `IncompatibleDriverActionError`.
- [X] T055 [US1] Create `B/agent/profiles.py`, the component profiles (research R8 and [data-model.md](data-model.md)):
  - `capture_profile(instance_id, namespace, components)` reads the rendered Deployment or StatefulSet templates and writes the Secret `styrmin-profile-<instance_id>`, with labels `styrmin.io/instance` and `styrmin.io/component-profile=true`, using create-only semantics;
  - `read_profile(instance_id)`;
  - `wait_for_profile(instance_id, timeout=600)`.

  Keep `valueFrom` and `envFrom` as references.
- [X] T056 [US1] Trigger profile capture in the operator when the `HelmRelease` becomes Ready for an instance sequence (`B/operator/handlers/helmrelease.py`). Give the agent ClusterRole the permission to create Secrets in deployment namespaces, if it does not have it, in `helm/agent/templates/roles.yaml`.
- [X] T057 [US1] Create `B/agent/actions/monty_host.py`:
  - one `AsyncMonty` pool with `max_processes = max_concurrent_operations`;
  - per hook, `checkout(limits=…)` with `max_memory`, `max_feed_duration_secs`, `max_total_sleep_secs = 60`, `max_suspensions = 500` and `request_timeout = actions_timeout_seconds`;
  - the nested `ExternalModule` `styrmin_backend.actions`, exporting `GlobalContext`;
  - the context as a recursive read-only `ClassInstance` wrapper over `model_dump(mode="json")`;
  - output collected to 64 KiB, then redacted and written to the hook step;
  - host exceptions mapped to built-in types;
  - limit errors mapped to `ACTION_LIMIT_EXCEEDED`, and refusals to `ACTION_REFUSED`.
- [X] T058 [US1] Create `B/agent/actions/primitives.py`, the primitives of [contracts/action-primitives.pyi](contracts/action-primitives.pyi), bound to the running operation:
  - `stop_components`, `start_components` and `upgrade_deployment_version` call `startAgentChildTask` and wait through `agentTask` for up to 900 s (critique E5);
  - `execute_commands(component, commands, version)` builds the Job from the profile, checks Secrets, names it `<release_reference>-job`, and writes the output to the step;
  - `get_component_images` and `get_component_labels` read the profile.

  None of them takes a context, an image, a namespace or a deployment (FR-008, FR-009).
- [X] T059 [US1] Implement the `APPLY_TARGET_VERSION`, `STOP_COMPONENTS` and `START_COMPONENTS` child requests in `B/services/agent_operations/leases.py`. They call the existing `stop_components`, `start_components` and `update_deployment_version` services with `started_by_step_id` and the operation's `deployment_id`. `APPLY_TARGET_VERSION` returns `started=false` when the target is already applied.
- [X] T060 [US1] Create `B/agent/handlers/create_instance.py` from `create_instance_crd` (`orchestration.py:908-980`), running the pre and post setup hooks in Monty with source from `agentOperationInput`.
- [X] T061 [US1] Create `B/agent/handlers/upgrade_instance.py` from `upgrade_instance_crd` (`orchestration.py:1017-1101`), with the order of research R8. Before any write, ensure the profile of `previous_instance_id` exists, capturing it from the live workload if it is missing.
- [X] T062 [US1] Switch `create_instance` and `upgrade_instance` in `Remediation.apply` (`B/services/reconciliation/remediation.py`) to `run_agent_operation`, with arguments `instance_id`, `previous_instance_id`, `target_version` and hook names only. Replace the hook resolution in `B/services/driver/hooks.py` so that it reads `Action` rows and `actions_source` instead of Prefect deployments, and remove `ActionNotRegisteredError` from `update_deployment_version` (`B/services/deployment.py:1164-1188`).
- [X] T063 [P] [US1] Convert `driver/examples/infrahub/actions.py` and `driver/examples/infrahub-enterprise/actions.py` to the new format. The upgrade hook stops `server` and `task-worker`, calls `upgrade_deployment_version`, then runs `execute_commands(component="server", version="target", commands=[...])`, then starts the components. Remove the image-tag logic. Update `T/unit/test_driver_example_upgrade_actions.py`.
- [X] T064 [P] [US1] Convert `driver/examples/simple-app/actions.py`, `driver/examples/semaphore/actions.py` and `driver/examples/slurpit/actions.py` to the new format.
- [X] T065 [P] [US1] Convert the fixture drivers to the new format, or to deliberate old-format negative cases: `T/e2e/fixtures/drivers/` (including `failing-actions`, `local-actions` and `hook-job`) and `T/functional/fixtures/legacy_drivers/`.
- [X] T066 [US1] Add a fixture driver version pair under `T/e2e/fixtures/drivers/` whose upgrade core hook runs `execute_commands(component="server", version="previous", ...)` before `stop_components`, and `version="target"` after `upgrade_deployment_version`. Each command prints the image, so the test can assert both.
- [X] T067 [US1] E2E `T/e2e/test_agent_upgrade_previous_target.py` (`ci`, `shard_infrahub`):
  - upgrade from A to B with the fixture of T066;
  - assert the `previous` output shows A's image and the `target` output shows B's image;
  - assert the pre, core and post hook steps succeed and the components run at B.

  Extend `T/e2e/test_infrahub_local_driver_actions.py` to cover the bundled Infrahub upgrade on the new format. Record the evidence.
- [X] T068 [US1] Run the existing upgrade E2E tests on the new transport and record the evidence: `T/e2e/test_deploy_app.py::test_upgrade_simple_app`, `T/e2e/test_deployment_image_override.py` (both upgrade tests), `T/e2e/test_task_steps.py` (hook error and command output), `T/e2e/test_local_driver_actions.py` and `T/e2e/test_driver_version_reselection.py`.

**Checkpoint**: Upgrades with hooks run in Monty against fixed `previous` and `target` contexts. All five bundled drivers run in the new format.

---

## Phase 4: User Story 2 — Back up, upgrade and restore without affecting another deployment (Priority: P1)

**Goal**: Backups and restores run as agent operations with checkpoints written ahead of the work. The combined backup, upgrade and restore journey returns the data and the version and leaves a second deployment unchanged.

**Independent Test**: `test_backup_upgrade_restore_isolation.py`.

### Tests for User Story 2

- [X] T069 [P] [US2] Unit tests in `T/unit/agent/handlers/test_velero_handlers.py`. Checkpoints are recorded before each destructive or creating call and after each confirmation, in the order of [contracts/operation-kinds.md](contracts/operation-kinds.md). Results are returned as the operation result.

### Implementation for User Story 2

- [X] T070 [US2] Add the labels `styrmin.io/backup-id` and `styrmin.io/restore-id` to the Velero Backup and Restore built in `B/agent/service/kubernetes/resources/builders/backup.py` ([ADR-073](../../dev/adr/0073-kubernetes-objects-named-and-found-by-record-id.md)). Add a lookup by label in `B/agent/service/kubernetes/velero/client.py`.
- [X] T071 [US2] Create `B/agent/handlers/velero_backup.py` from `execute_velero_backup_flow` (`B/workflows/templates/backup.py:168-278`), with the checkpoints `backup_create_requested`, `backup_created` and `backup_terminal`, and the stages `create`, `monitor` and `collect_result`. It fetches the body with `agentOperationInput` and keeps the per-component steps.
- [X] T072 [US2] Create `B/agent/handlers/velero_restore.py` from `execute_velero_restore_flow` (`backup.py:281-526`), with the checkpoints `namespace_delete_requested`, `namespace_deleted`, `restore_create_requested`, `restore_created`, `restore_terminal`, `finalize_requested` and `finalized`, and one function per stage so that a resume can start at any stage.
- [X] T073 [US2] Switch `execute_backup_workflow` (`backup.py:725`) and `execute_restore_workflow` (`backup.py:1054`) to `run_agent_operation`, reading the result from the operation instead of the Prefect Variable `velero-result-*`. Keep `fail_open_steps`, the status updates and `adopt_restored_instance` ([ADR-087](../../dev/adr/0087-restore-of-earlier-instance-backup-activates-that-instance.md)). Remove `_step_token` usage for agent steps.
- [X] T074 [US2] E2E `T/e2e/test_backup_upgrade_restore_isolation.py` (`ci`, `shard_backup`):
  1. Deploy two deployments in one environment, and write known data to deployment 1 at A.
  2. Back up deployment 1, upgrade it to B, and restore the backup.
  3. Assert the data reads back, the version is A, and the active instance is the backup's instance.
  4. Assert that deployment 2's workload resource versions and its instance are unchanged.

  Reuse the session fixture of `T/e2e/test_backup_restore.py` where it already deploys the stack ([`dev/guides/e2e-deployment-sharing.md`](../../dev/guides/e2e-deployment-sharing.md)). Record the evidence.
- [X] T075 [US2] Run the existing backup E2E tests on the new transport and record the evidence: `T/e2e/test_backup_restore.py` (all `shard_backup` and `shard_env_backup` tests, including the environment backup and clone) and `T/e2e/test_backup_restore_databases.py`.

**Checkpoint**: Backups, restores, environment backup and clone run without Prefect on the agent.

---

## Phase 5: User Story 3 — A malicious driver action is contained (Priority: P1)

**Goal**: Hostile actions cannot reach the agent runtime, Styrmin credentials or another deployment. Each attempt fails the hook step.

**Independent Test**: `test_malicious_action_contained.py`.

- [X] T076 [US3] Add the fixture driver `T/e2e/fixtures/drivers/hostile-actions/`. Its setup and upgrade hooks each try one prohibited access:
  - read `os.environ`;
  - open the token file path;
  - import `socket`, `subprocess` or `httpx`;
  - reach `__globals__` of a primitive;
  - pass another deployment's id or context to a primitive;
  - call `execute_commands` with an unknown component;
  - loop forever;
  - allocate 1 GB;
  - print a test credential.

  Old-format cases are covered in T050, not here. The driver must pass the load-time check, so prohibited imports are tried through `eval`/`exec` strings, which run inside the same sandbox.
- [X] T077 [US3] Add `agent.networkPolicy.enabled` (default `true`) to `helm/agent/values.yaml`, and a NetworkPolicy template in `helm/agent/templates/` that allows the agent pod egress only to the Styrmin API, DNS and the Kubernetes API (research R7).
- [X] T078 [US3] E2E `T/e2e/test_malicious_action_contained.py` (`ci`, `shard_task_steps`):
  - deploy deployment 2 first, then run each hostile hook on deployment 1;
  - assert each hook step fails with a refusal or limit message;
  - assert no test credential and no agent token appears in any step output (SC-006);
  - assert deployment 2's resources and instance are unchanged (FR-003, FR-007, FR-008, SC-004).

  Add one assertion that records the network reach of an action Job to deployment 2's service port, matching the known limit in the spec (critique E8). Record the evidence.
- [X] T079 [P] [US3] Unit test in `T/unit/agent/actions/test_monty_hostile.py`: the same probes, run without a cluster, with the limits of T057 (FR-030).

**Checkpoint**: The isolation journey passes, and every prohibited scenario is denied.

---

## Phase 6: User Story 4 — Replace the agent while work is in progress (Priority: P1)

**Goal**: A fresh agent replaces a stopped one with no state transfer. Interrupted hooks fail. Unambiguous backups and restores resume without repeated work.

**Independent Test**: `test_agent_replacement_recovery.py`.

### Tests for User Story 4

- [X] T080 [P] [US4] Unit tests in `T/unit/services/agent_operations/test_recovery_decisions.py`, with one case per row of the `velero_backup` and `velero_restore` tables in [contracts/operation-kinds.md](contracts/operation-kinds.md) (FR-026, FR-027). Include "namespace absent and Restore absent with no checkpoint, in place", which must fail with `RECOVERY_AMBIGUOUS`.
- [X] T081 [P] [US4] Unit test in `T/unit/agent/handlers/test_resume.py`. A resumed Velero handler calls `observeAgentOperation` first, follows the decision, and never calls `delete_namespace` when the decision continues from `create_restore` or later.

### Implementation for User Story 4

- [X] T082 [US4] Create `B/services/agent_operations/recovery.py`. It implements the decision tables of [contracts/operation-kinds.md](contracts/operation-kinds.md) as a pure function `decide(kind, checkpoint, observation, in_place) -> RecoveryDecision`, and wires it into `observeAgentOperation`. A `fail` decision sets the operation to `failed` with `RECOVERY_AMBIGUOUS` and a message that says manual recovery is required.
- [X] T083 [US4] Add the observation step to `B/agent/handlers/velero_backup.py` and `B/agent/handlers/velero_restore.py`. When `attempt > 1`, the handler collects the facts: the Velero object by id label and its phase, the namespace existence and `deletionTimestamp`, and the restored `StyrminDeployment` status. It calls `observeAgentOperation` and continues from the returned stage.
- [X] T084 [US4] Make sure an interrupted hook fails without replay (FR-025). The sweeper fails `create_instance` and `upgrade_instance` with `AGENT_LOST`. The waiting `apply_state` raises, `fail_open_steps` fails the open steps, and completed steps and the running Job remain. Add a unit test in `T/unit/services/agent_operations/test_hook_interruption.py`.
- [X] T085 [US4] E2E `T/e2e/test_agent_replacement_recovery.py` (`ci`, `shard_agent_recovery`). Deploy three deployments, then:
  - delete the agent pod during a migration Job of an upgrade on deployment 1. Assert the task and hook step fail within 60 s, completed steps stay, the Job keeps running, and the hook does not run again (SC-007);
  - for a backup on deployment 2, delete the pod while the Velero Backup runs. Assert one Backup object and a completed backup (SC-008);
  - for a restore on deployment 3, delete the pod at each of these stages in separate runs: after `namespace_deleted`, while the Restore runs, and after the Restore completes. Assert one deletion of the namespace, one Restore object, and the correct active instance (SC-008, FR-027);
  - assert the new agent pod started with no volume or state from the old one (SC-002, FR-028);
  - kill the task-worker while an operation runs. Assert `PARENT_ENDED` and that the reservation is kept until the operation stops (critique E10). Extend `T/e2e/test_worker_death_recovery.py` if it already deploys the stack.

  Record the evidence.

**Checkpoint**: All four journeys pass on their own.

---

## Phase 7: Removal, cutover and the remaining success criteria

**Purpose**: Brief delivery steps 6 and 7. After this phase, no released agent depends on Prefect.

- [ ] T086 Delete the agent-side Prefect flows and Prefect imports listed in research R13 and in the findings section of [research.md](research.md), together with their unit tests:
  - In `B/agent/tasks/orchestration.py`: `create_instance_crd`, `update_instance_crd`, `upgrade_instance_crd`, `run_job_command` and the unused old flows. Keep `apply_state`, `run_job` and `orchestration_callback`, which run on the task-worker.
  - Under `B/agent/tasks/`: the unused files `application.py` and `extra.py`, and the unused `get_context` task in `shared.py`.
  - In `B/agent/tasks/service_aliases.py`: the `@flow` / `@task` decorators.
  - In `B/agent/tasks/utils.py`: `run_driver_action_or_fail`, `action_job_variables` and `_first_error_log`.
  - The Prefect `@task` in `B/agent/service/kubernetes/resources/builders/application.py`.
- [ ] T087 Delete the Prefect-based primitives in `B/actions/primitives.py` and their `.graphql` files, and `log_in_run`. Keep `B/actions/__init__.py` only if the stub or the load check still needs the `GlobalContext` re-export. Delete `T/unit/agent/test_action_primitives_started_by.py` and the other unit tests that test the removed code, and move their still-valid cases to the new primitives' tests.
- [ ] T088 Remove the agent-run Velero flows and the Prefect `Variable` use from `B/workflows/templates/backup.py`. Delete `B/workflows/templates/bsl_sync.py`, `B/workflows/local_driver.py` and `B/workflows/connectivity.py`. In `B/workflows/bsl_credentials.py`, keep only the server-side save, load and delete.
- [ ] T089 Remove the USER entries and `user-work-pool` from `B/workflows/catalogue.py`, and the git and local action definitions from `B/workflows/models.py`. Remove `register_user_action`, `get_user_action_deployment_id`, `user_action_clones_with_credentials` and `register_token` from `B/workflows/manager.py`, and `ensure_action_registrations` and `ActionsWorkflowBuilder` from `B/services/applications.py` and `B/services/user.py`. Delete `T/functional/test_user_action_registration.py`, `T/unit/services/test_local_action_registration.py` and `T/unit/services/test_update_version_hook_check.py`, or rewrite them for the load-time checks.
- [ ] T090 Add the cutover to the server's Prefect initialization in `B/workflows/manager.py` (research R12). It deletes `user-work-pool`, its deployments and the action deployments. It marks tasks still `RUNNING` whose flow waits on a `user-work-pool` run as `FAILED` with `AGENT_CUTOVER`. It is idempotent.
- [ ] T091 Remove `run_prefect_worker` and the Prefect imports from `B/entrypoint/combined.py`, and the `--work-pool` option from `B/cli/agent.py`. Check that `python -c "import styrmin_backend.entrypoint.combined"` in the agent image does not import `prefect` (`sys.modules` check in `T/unit/agent/test_no_prefect_import.py`).
- [ ] T092 Update `helm/agent` per [contracts/helm-values.md](contracts/helm-values.md):
  - remove `agent.workPool`, `agent.prefectApiUrl`, `PREFECT_API_URL` and the `prefect-worker` ClusterRoleBinding in `templates/roles.yaml`;
  - add `agent.token.existingSecret` and `agent.token.key`, mounted read-only at `/var/run/styrmin/agent-token`, with `STYRMIN_AGENT_TOKEN_FILE`;
  - add `agent.maxConcurrentOperations`, `agent.actions.maxMemoryMb`, `agent.actions.maxCpuSeconds` and `agent.actions.timeoutSeconds`.

  Keep `resources.requests` only; never `limits` (`T/unit/test_helm_resource_limits.py`).
- [ ] T093 Update `helm/styrmin`:
  - add the `agent-token` key to `templates/secrets.yaml`, random on install and kept with `lookup`, and honouring `secrets.existingSecret`;
  - give `STYRMIN_AGENT_TOKEN` to the API server only (critique E7);
  - update the `styrmin-agent` subchart values in `values.yaml`.

  Update the E2E chart values used by `T/e2e/conftest.py`.
- [ ] T094 E2E `T/e2e/test_agent_without_prefect_access.py` (`ci`, `shard_general`). Install a NetworkPolicy that denies the agent pod egress to the Prefect server. Run create, update, upgrade with hooks, runJob, backup, restore and a storage location change, and assert each succeeds (FR-001, FR-002, SC-001). Record the evidence.
- [ ] T095 E2E `T/e2e/test_agent_auth.py` (`ci`, `api_only` with a reason, `shard_general`). From inside the cluster, send anonymous and wrong-token requests to every agent API field, `reportPodStatuses`, `reportDeploymentStatuses`, `environments`, `callback` and the REST context route. Assert each is rejected (SC-005). Send a valid token with a wrong protocol header and assert 426. Record the evidence.
- [ ] T096 E2E `T/e2e/test_concurrent_upgrades_full_capacity.py` (`ci`, `shard_apply`). Set `agent.maxConcurrentOperations=1`, start upgrades on two deployments whose hooks stop and start components, and assert both complete (FR-021, FR-023, SC-009). In the same test, start a restore on a deployment while its upgrade runs, and assert `DEPLOYMENT_BUSY` naming the upgrade task, with no change (FR-022, FR-024). Record the evidence.
- [ ] T097 Check that the deployment dialogs show the `DEPLOYMENT_BUSY` message, which names the blocking work: upgrade, restore, stop, start and delete in `frontend/src/`. If they show only a generic error, change them to show the message, and add a Vitest test next to each changed component (critique P4).
- [ ] T098 Run the complete existing E2E suite on this branch, all shards, and record the evidence for every new and modified E2E test in `specs/agent-without-prefect/e2e-evidence.md` (constitution §V, SC-003).

---

## Phase 8: Documentation, decision records and measurements

**Purpose**: Constitution §VII. Every item is in research R16. Documentation changes ship with the implementation.

- [ ] T099 [P] Write the ADRs in `dev/adr/`, numbered from 0091:
  - agent operations and leases;
  - the `styrmin-agent` identity and token;
  - driver actions in Monty;
  - component profiles and `previous` / `target`;
  - the per-deployment reservation;
  - server-decided recovery with checkpoints written ahead of the work.

  Mark ADR-002, ADR-006, ADR-059, ADR-079, ADR-080 and ADR-081 superseded, and amend ADR-074, each with a link to the new record. Use the `opsmill-dev-creating-adrs` conventions.
- [ ] T100 [P] Update `dev/knowledge/architecture.md`, `dev/knowledge/agent/overview.md`, `dev/knowledge/backend/orchestration-flows.md`, `dev/knowledge/backend/hooks-and-actions.md`, `dev/knowledge/backend/backup-restore.md` and `dev/knowledge/backend/dead-code.md` to describe the new state.
- [ ] T101 [P] Update `CONTEXT.md`:
  - remove "(planned)" from agent operation and lease;
  - add component profile and deployment reservation;
  - remove the Prefect worker from the agent entry and the `user-work-pool` sentence from the Prefect entry;
  - correct the restore entry that ADR-087 made out of date.
- [ ] T102 [P] Update `driver/DRIVERS.md` and `docs/docs/drivers/creating-a-driver.md` for the new action format, primitives, limits and unsupported Python features (research R7). Add `docs/docs/drivers/migrating-driver-actions.md` with a before-and-after example per changed primitive (critique P3).
- [ ] T103 [P] Update `docs/docs/installation/quickstart.md`, `docs/docs/installation/digitalocean.md` and `docs/docs/installation/vcluster-local.md` for the agent token, the removed Prefect values, the drain-before-upgrade instruction and the rollback section (research R12, critique P6). Update `docs/docs/concepts-and-architecture/` pages that describe the agent and Prefect. Remove the #396 limitation from `docs/docs/beta-status.md`.
- [ ] T104 [P] Add an operations page, "Recover after an interrupted hook or restore", under `docs/docs/` (critique P2). It explains how to read the failed step, find a Job left running, and retry. Add `styrmin-agent` to `dev/guides/users-and-groups.md`, with the rotation and revocation of research R2.
- [ ] T105 [P] Add towncrier fragments in `changelog/`: one breaking change for the driver action format, one for the installation change (agent token, Prefect values removed), and one fix for #396 (`396.fixed.md`). Follow [`dev/guidelines/changelog.md`](../../dev/guidelines/changelog.md).
- [ ] T106 Record the "after" measurements of research R14 with `uv run invoke benchmark-agent` on this branch, next to the "before" values and the image size of T001, in `specs/agent-without-prefect/benchmarks.md`.
- [ ] T107 Run every check in [quickstart.md](quickstart.md), and run `uv run invoke format lint`, `uv run invoke validate-graphql` and `uv run invoke test`. Fix failures.

---

## Dependencies and execution order

### Phase dependencies

- **Phase 1 (Setup)**: none.
- **Phase 2 (Foundational)**: depends on Phase 1. It blocks every user story.
- **Phase 3 (US1)**: depends on Phase 2.
- **Phase 4 (US2)**: depends on Phase 2. It is independent of US1 for backup and restore. The combined journey (T074) needs upgrades with hooks from US1.
- **Phase 5 (US3)**: depends on US1, which provides the Monty host and the primitives.
- **Phase 6 (US4)**: depends on US2 (the Velero handlers) and US1 (hook interruption).
- **Phase 7**: depends on Phases 3 to 6. T091 removes the Prefect worker only once every kind runs as an agent operation.
- **Phase 8**: documentation tasks can start once the behaviour they describe is merged on the branch. T106 and T107 come last.

### Order inside phases

- Models (T005 to T008), then repositories (T011, T012), then services (T021 to T030), then the API (T024), then the agent runtime (T033 to T039), then the handlers.
- In US1: T052 before T061. T053 and T054 before T062. T055 and T056 before T058. T057 and T058 before T060 and T061.
- Each E2E task comes after the implementation it tests, and its evidence is recorded when it passes.

### Parallel opportunities

- Phase 1: T002, T003 and T004.
- Phase 2: T009 and T010 together. T019, T020, T025, T026, T031, T032, T040 and T041 once their subjects exist. T046 with T047's preparation.
- US1: the tests T048 to T051 together, and the driver conversions T063, T064 and T065 together.
- US2 and the US1 implementation can proceed in parallel after Phase 2, by different people.
- Phase 8: T099 to T105 together.

### Parallel example: User Story 1

```text
Start together: T048 (Monty host tests), T049 (profile tests), T050 (load checks tests), T051 (upgrade order tests)
Then together:  T063 (Infrahub drivers), T064 (other bundled drivers), T065 (fixture drivers)
```

## Implementation strategy

1. **First increment (MVP)**: Phases 1 and 2, then User Story 1. The upgrade journey is the main reason driver actions exist, and it exercises the Monty host, profiles, child tasks and the new upgrade order. Stop and validate with `test_agent_upgrade_previous_target.py`.
2. **Then** User Story 2 (backup and restore), User Story 3 (isolation) and User Story 4 (recovery), each validated by its own E2E test.
3. **Then** Phase 7 removes Prefect from the agent and runs the full suite. Only after Phase 7 can the branch be released: the brief requires one cutover.
4. **Open for human review before implementation** (from the critique): whether `runJob` should take the reservation (P5), and whether the network reach of action Jobs within an environment is an accepted limit (E8).
