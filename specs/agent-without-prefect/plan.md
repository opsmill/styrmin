# Implementation Plan: Agent without Prefect

**Branch**: `dgarros/brain-prefect` | **Date**: 2026-12-20 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/agent-without-prefect/spec.md`, based on the Notion brief [Styrmin — Agent without Prefect](https://app.notion.com/p/opsmill/Styrmin-Agent-without-Prefect-Idea-brief-43c228b8302581edb20bdb6f90feb895).

## Summary

The Styrmin agent stops running a Prefect worker. The server records each piece of cluster work as an **agent operation** in its database. The agent authenticates as the built-in user `styrmin-agent`, claims operations under a 30-second **lease**, runs them, and reports checkpoints, steps and outcomes through a new agent GraphQL API. Server-side Prefect flows keep orchestrating, and wait on the operation row instead of a Prefect flow run.

Driver actions run in the Monty sandbox inside the agent. The action source is stored with the driver version. The primitives are bound to the operation's deployment and take no context, image or namespace. Commands run as a declared component, selected at the `previous` or `target` version through component profiles that the agent captures from the rendered workload.

A primary-key reservation allows one top-level state-changing operation per deployment. Child tasks run under their parent's reservation and outside the agent's capacity limit. A sweeper on the server fails operations whose lease expired within 40 s, and resumes backups and restores. A server-side recovery function decides each resumed step from checkpoints written ahead of the work, combined with the cluster facts that the agent observes.

The work also closes the unauthenticated entry points of [issue #396](https://github.com/opsmill/styrmin/issues/396). The decisions and their evidence are in [research.md](research.md).

## Technical Context

**Language/Version**: Python 3.14+ (backend, agent, operator, SDK, CLI)

**Primary Dependencies**:

- Strawberry GraphQL, SQLModel and SQLAlchemy (async), Pydantic v2.
- Prefect, server side only.
- kopf and kubernetes-asyncio.
- New: `pydantic-monty`, pinned to an exact version (1.7.0 at the time of the trial). This is a governance gate: a new dependency.

**Storage**: PostgreSQL. One Alembic revision adds two tables, `agentoperation` and `deploymentreservation`, and the column `applicationdriverversion.actions_source` ([data-model.md](data-model.md)). Component profiles are Kubernetes Secrets in each deployment namespace.

**Testing**: pytest unit, functional and propagation tests. E2E tests on a disposable vCluster, with a new shard `shard_agent_recovery` for the tests that restart the agent pod.

**Target Platform**: Linux containers on amd64 and arm64 ([ADR-042](../../dev/adr/0042-multiarch-via-native-runner-matrix.md)). Monty publishes manylinux_2_28 wheels for both.

**Project Type**: Web service with an in-cluster agent, plus Helm charts, a Python SDK, a CLI and a React frontend. The only frontend work is to check that the deployment dialogs show the `DEPLOYMENT_BUSY` message, and to change them if they do not (critique P4).

**Performance Goals**:

- The server reflects a lost agent in the operation status within 60 s (SC-007). The design gives at most 40 s: a 30 s lease plus a 10 s sweep.
- The agent's event loop is not blocked by actions. The trial measured a worst stall of 5.3 ms.

**Constraints**:

- The agent keeps no durable state.
- No credentials appear in operation rows, steps or logs.
- Single cluster.
- One release cutover, with no backward compatibility for drivers or installations.

**Scale/Scope**:

- 7 operation kinds and 6 primitives.
- 5 bundled drivers and the test fixture drivers.
- About 40 modules touched in `backend/styrmin_backend`, plus 2 charts, `docs/` and `dev/`.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-checked after Phase 1 design.*

| Principle | Status | Evidence |
| --- | --- | --- |
| I. Declarative reconciliation | Pass | The operator still owns Kubernetes resources from the `StyrminDeployment` ([ADR-006](../../dev/adr/0006-prefect-crd-intent-declaration.md)). `update_instance` remains safe to repeat. Profiles are create-only. |
| II. Driver-based deployment | Pass | Behaviour still comes from the driver. Actions remain driver code, run in a sandbox. The breaking format change is required by the brief. |
| III. Layered architecture, server-owned orchestration (1.5.0) | Pass | Agent operations are durable. The server grants leases, enforces concurrency and decides recovery (R1, R3 to R5). The agent authenticates every request (R2, R11) and holds no state. The operator keeps reconciliation. New code follows GraphQL, then service, then repository, inside the UnitOfWork. |
| IV. Typed errors | Pass | `DeploymentBusyError`, `AgentLeaseInvalidError`, `AgentProtocolMismatchError`, `ComponentNotInVersionError`, `RequiredSecretMissingError` and `IncompatibleDriverActionError` are `ServiceError` subclasses. No union error types. |
| V. Test-first, E2E and propagation | Pass, planned | E2E tests for the four journeys, propagation tests for every new field, and local PASS evidence recorded per test (R15). Existing E2E tests are reused where they already deploy the stack. |
| VI. Format and lint | Pass, planned | `uv run invoke format lint` runs before every commit. |
| VII. Documentation accuracy | Pass, planned | ADRs, `dev/knowledge`, `docs/`, `driver/DRIVERS.md`, `CONTEXT.md` and changelog fragments are listed in R16 and in the tasks. |

**Governance gates triggered**. Each needs explicit review before merge, as the brief requires:

- Database schema change: one Alembic revision.
- GraphQL schema change: the agent API, auth changes on existing fields, and the removal of `environments` from the allow-list.
- New dependency: `pydantic-monty`.
- Authentication and authorization: the `styrmin-agent` identity, the REST context route, and `callback`.
- CI/CD: a new E2E shard `shard_agent_recovery` in the matrix.

**Post-design re-check (after Phase 1)**: no violation was found. The upgrade-order change in R8 is a behaviour change inside the driver-based model, not a principle violation. It is listed under Risks.

## Project Structure

### Documentation (this feature)

```text
specs/agent-without-prefect/
├── spec.md
├── design.md            # Earlier draft, kept as technical research
├── plan.md              # This file
├── research.md          # Decisions R1–R16 and evidence
├── data-model.md
├── quickstart.md
├── contracts/
│   ├── agent-api.graphql
│   ├── action-primitives.pyi
│   ├── operation-kinds.md
│   └── helm-values.md
├── checklists/requirements.md
└── tasks.md             # Created by /speckit-tasks
```

### Source code (repository root)

```text
backend/styrmin_backend/
├── db/models.py                       # AgentOperation, DeploymentReservation, actions_source
├── db/migrations/versions/            # one new revision
├── domain/agent_operations.py         # kinds, Arguments/Result models, RecoveryObservation/Decision (new)
├── repository/agent_operation.py      # claim (SKIP LOCKED), renew, complete, expire (new)
├── repository/deployment_reservation.py   # (new)
├── services/agent_operations/         # (new package)
│   ├── dispatch.py                    # run_agent_operation: create + wait (replaces arun_deployment callers)
│   ├── leases.py                      # claim/renew/complete rules, lease checks
│   ├── sweeper.py                     # expiry sweep, reservation repair (started in server lifespan)
│   ├── recovery.py                    # checkpoint tables → RecoveryDecision
│   └── credentials.py                 # lease-scoped credential retrieval (BSL keys from server-side Prefect block)
├── services/reservations.py           # acquire/release; DeploymentBusyError
├── services/auth/bootstrap.py         # ensure styrmin-agent user and token session
├── services/driver/                   # store actions_source; load-time AST + Monty type check
├── services/reconciliation/remediation.py   # Remediation.apply → run_agent_operation
├── services/primitives.py, services/deployment.py   # acquire reservations; child tasks
├── api/auth/permissions.py, allowlist.py    # IsAgentServiceAccount; allow-list shrinks
├── api/schema/agent.py                # agent API fields (new), wired into query.py/mutation.py
├── api/rest/deployments.py            # authenticated context route
├── server/app.py                      # start the sweeper in the lifespan
├── agent/
│   ├── runtime/loop.py                # claim/renew/complete loop (new)
│   ├── runtime/client.py              # authenticated agent API client, token from file, protocol header (new)
│   ├── handlers/                      # one handler per kind (bodies of today's *_crd, velero, bsl, job flows) (new)
│   ├── actions/monty_host.py          # pool, limits, context wrapper, output capture (new)
│   ├── actions/primitives.py          # sandbox-facing primitives bound to the operation (new)
│   ├── profiles.py                    # component profile capture/read (new)
│   ├── redaction.py                   # one redaction function (new)
│   ├── steps/reporter.py              # StepReporter built from the operation, no env, no Prefect
│   ├── status/reporter.py             # authenticated, agentDeployments
│   └── tasks/                         # Prefect flows removed; dead code removed
├── actions/                           # old Prefect primitives removed; GlobalContext re-export kept for stubs
├── operator/                          # authenticated context fetch; profile capture trigger on HelmRelease Ready
├── workflows/                         # USER pool, action registration, bsl_credentials agent path, local_driver removed
└── entrypoint/combined.py             # kopf + status reporter + operation loop; no Prefect worker

helm/agent/                            # values and templates per contracts/helm-values.md; NetworkPolicy
helm/styrmin/                          # agent-token Secret key; server env; subchart values
driver/examples/{infrahub,infrahub-enterprise,semaphore,simple-app,slurpit}/actions.py   # new format
backend/tests/{unit,functional,e2e}/   # see quickstart.md
tasks/benchmarks/agent_baseline.py     # R14 (new) + invoke task
docs/, dev/, driver/DRIVERS.md, CONTEXT.md, changelog/   # R16
```

**Structure Decision**: The existing web-service layout stays. Agent runtime code moves out of Prefect flows into `agent/runtime`, `agent/handlers` and `agent/actions`. Server-side delegation is in `services/agent_operations`. Server-side Prefect flows stay in `agent/tasks/orchestration.py` (`apply_state`, `run_job`) and `workflows/templates/*.py`, and call `run_agent_operation`.

## Delivery phases

The phases follow the brief's order. Development is incremental. The release is one cutover: every released agent runs without Prefect.

1. **Authenticated agent communication and exclusive ownership.** The `styrmin-agent` identity and token, the agent API client, protocol header and lease rules, the #396 fixes, and the `agentoperation` table with claim, renew and complete.
2. **Operations, concurrency and server-directed recovery.** `run_agent_operation`, the sweeper, reservations, `DeploymentBusyError`, checkpoints, observe and the recovery function, and capacity exemption for child operations.
3. **Migration of Jobs, backups, restores and storage locations.** Handlers `run_job_command`, `velero_backup`, `velero_restore` and `sync_bsl`. Velero id labels. The Prefect Variable and Secret block removed from the agent path.
4. **Sandboxed actions and component-based commands.** The Monty host, primitives bound to the operation, component profiles, `previous` / `target`, Secret checks, the stored `actions_source`, and load-time checks.
5. **Migration of instance operations and bundled drivers.** The `create_instance`, `update_instance` and `upgrade_instance` handlers, the new upgrade order, the five drivers and the fixture drivers, and explicit rejection of old-format code.
6. **Removal.** The agent-side Prefect worker, imports, action registrations, the USER work pool, dead code and chart values. The cutover step at server startup.
7. **Verification.** The E2E journeys, the existing suites on the new transport, the Prefect-blocked run, benchmarks and documentation.

## Risks

| Risk | Mitigation |
| --- | --- |
| Monty is young (first release 2026-01) and behaviour may change between versions | Exact pin, load-time type check, unit tests with real Monty on the five drivers, and a documented fallback to a Job per action (R7) |
| Moving the target write after the core hook (R8) may break the assumption recorded at `orchestration.py:1032-1038` | A dedicated task reads and tests that assumption first. The current order is kept when no core hook is declared. |
| One event loop shared by kopf, the status reporter and the operation loop | Handlers stay async. Monty runs in worker processes. Kubernetes calls use kubernetes-asyncio. |
| A cutover with running work loses that work | Drain instructions, and the startup cutover marks waiting tasks `FAILED` with `AGENT_CUTOVER` (R12) |
| Component profiles hold literal env values in a cluster Secret | The values already exist in the workload and the HelmRelease in the same namespace. The profile adds no new location outside the cluster. |
| Recovery mistakes repeat destructive work | Checkpoints written ahead of the work, id-labelled Velero objects, and one unit test per recovery table row plus E2E interruption at each stage |
| An operation outlives the server-side flow waiting on it (critique E1) | `PARENT_ENDED` fails the operation with its parent, the agent stops a handler on lease loss, and the reservation is held until no operation of the holder runs |
| Operation rows become a store of user-entered secrets (critique E2) | Arguments hold ids only; material is fetched under the lease with `agentOperationInput`; `runJob` env values go in a server-side Secret block |
| No rollback after the cutover | Documented database restore and an Alembic `downgrade` (critique P6) |

## Complexity Tracking

No constitution violations. The new dependency is justified in R7: no other option gives in-process isolation of untrusted Python with limits, and the alternative of a Job per action is kept as a fallback.
