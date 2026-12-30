# Implementation Plan: Per-component CPU and memory resource overrides

**Branch**: `035-component-resource-overrides` | **Date**: 2026-12-30 | **Spec**: [spec.md](./spec.md)

**Input**: [spec.md](./spec.md), from the [PRD](https://github.com/opsmill/styrmin/issues/382#issuecomment-8215428242) on issue [#382](https://github.com/opsmill/styrmin/issues/382)

## Summary

A platform operator sets requests and limits for one component of a deployment, `components.<name>.resources`, so that a large deployment can be sized component by component and one component cannot take the memory or CPU of others.

- The server merges the override over the values of the application driver, the deployment and the environment, and refuses invalid quantities and requests above limits before anything is saved.
- The agent applies the effective values to the component container of the `Deployment` and `StatefulSet` workloads, through the post-render patch that env vars and image overrides already use.
- A component without an override keeps today's behavior, and its pods do not restart.
- `styrminctl deployments apply` fails a manifest with an unknown key under `spec.config`, instead of reporting success.

No application driver, Helm chart or database schema changes. The reasons for each technical decision are in [research.md](./research.md).

## Technical Context

**Language/Version**: Python 3.14+ (server, agent, SDK, CLI); TypeScript 5.9.3 with React 19 and Node 22 (web UI)

**Primary Dependencies**: Strawberry GraphQL, Pydantic v2, SQLModel, Prefect, FluxCD helm-controller post-renderers (kustomize patches), ariadne-codegen, Cyclopts, TanStack Query and TanStack Form. No new dependency.

**Storage**: PostgreSQL. The override is stored in the existing JSON configuration column of the deployment. No Alembic revision.

**Testing**: pytest (unit, functional, integration, end-to-end on vCluster) and Vitest

**Target Platform**: Styrmin server and web UI, and one agent in each Kubernetes cluster

**Project Type**: Web service with a web UI, a cluster agent, a Python SDK and a CLI

**Performance Goals**: None specific. The new check of an environment update reads each deployment of the environment once.

**Constraints**:

- The driver context of a deployment without an override does not change, so that no pod restarts (SC-007).
- A server or an agent of an earlier release cannot read a configuration that holds an override, and an SDK or a `styrminctl` of an earlier release removes stored overrides. Platform operators upgrade all four before they set the first override ([decision 17](./spec.md#decisions-on-points-that-the-prd-did-not-settle)).

**Scale/Scope**: `infrahub-enterprise` has 7 components. The change spans the SDK, server, agent, CLI and web UI.

## Constitution Check

*Gate: checked before the research and again after the design. No change between the two.*

| Principle ([constitution](../../dev/constitution.md)) | How the plan meets it | Result |
|---|---|---|
| I. Declarative reconciliation | The override is part of the desired state. Each reconciliation rebuilds the patches, so clearing an override removes them. | Pass |
| II. Driver-based deployment | No driver change. The override applies to the component container that the driver declares. | Pass |
| III. Layered architecture | The write checks are in the service layer. GraphQL only converts the input. | Pass |
| IV. Type safety and typed errors | Three new `ServiceError` subclasses with error codes. No union types for errors. | Pass |
| V. Test-first development | Unit, functional, integration and end-to-end tests are planned, with propagation tests for each GraphQL change. | Pass, the evidence is recorded at implementation |
| VI. Format and lint before commit | `uv run invoke format lint` before each commit. | Pass |
| VII. Documentation accuracy | Public pages, developer pages, an ADR, `CONTEXT.md` and changelog fragments are in the same change. | Pass |

**Governance gates**:

- GraphQL schema: changed. The PRD names the new input field and reads, and records that Fatih Acar approved it on 2026-12-29.
- Database, dependencies, CI/CD, authentication: not changed.

## Project Structure

### Documentation (this feature)

```text
specs/035-component-resource-overrides/
├── spec.md
├── plan.md                        # this file
├── research.md                    # technical decisions and what was verified
├── data-model.md                  # stored shape, effective resources, validation rules
├── quickstart.md                  # how to validate the implementation
├── contracts/
│   ├── graphql.md
│   ├── post-render-patch.md
│   ├── cli-and-sdk.md
│   └── web-ui.md
├── checklists/requirements.md
└── tasks.md                       # created by /speckit-tasks
```

### Source code (repository root)

```text
python_sdk/src/styrmin_sdk/
├── driver_format/context/
│   ├── models/config.py                      # ComponentConfigBlock.resources
│   ├── models/components.py                  # ComponentContext.resource_override
│   ├── resolvers.py                          # merge with the override
│   └── validation/resources/                 # new: quantity parser, comparisons, errors
├── _input_checks.py                          # field written under both names (proposed)
├── models/deployment_manifest.py             # override kind "resources"
├── resources/deployments.py                  # strict key check, scale round trip, warnings
└── graphql/                                  # new read queries, regenerated types

backend/styrmin_backend/
├── api/definitions/deployment/               # input field, componentResources, resolvedScheduling
├── services/
│   ├── resources/                            # new: write checks
│   ├── deployment.py                         # create, update, version change
│   ├── environments.py                       # environment create and update
│   ├── backup/clone.py                       # environment clone, check before any record
│   ├── context.py                            # override in the driver context, one merge for this and the GraphQL read
│   ├── scheduling/patch_builder.py           # workload kinds of the resources patch
│   └── component_container/                  # resources on the component container
├── workflows/templates/clone.py              # a counterpart keeps the overrides of its source
└── agent/service/kubernetes/resources/       # ContainerMergePatch.resources

cli/src/styrminctl/commands/deployments.py    # Resources table, warnings, key check of --config

frontend/src/
├── graphql/get_deployment.graphql            # new reads
├── lib/deployment-input.ts                   # keep overrides on save
├── lib/config-diff.ts                        # resource changes in the review before apply
└── components/deployment/configuration/      # summary and edit drawer

schema.graphql                                # regenerated

docs/docs/
├── concepts-and-architecture/resource-overrides.md   # new, added to docs/sidebars.ts
├── reference/styrminctl.md, reference/python-sdk-errors.md
└── drivers/context.md, drivers/creating-a-driver.md

dev/adr/                                      # new ADR, next free number
dev/guides/pod-scheduling.md
dev/knowledge/                                # backend services and frontend configuration pages
CONTEXT.md                                    # "Resource override"
changelog/                                    # 382.added.md and 382.changed.md
```

Tests sit next to the code they cover: `backend/tests/`, `python_sdk/tests/`, `cli/tests/` and `frontend/src/`.

**Structure Decision**: The feature follows the existing override features (env vars, image, `command` and `args`, replicas): shared models and validators in the SDK, write checks in the server services, patches in the agent. It adds two packages, `validation/resources` in the SDK and `services/resources` in the server, as the replica override did.

## Order of delivery

1. User Story 1 with FR-013: store, merge, apply and read the override, and keep it on save and scale.
2. User Story 2: the write checks. Release with User Story 1.
3. User Story 3: unknown keys in `apply`. It does not depend on the other stories.
4. User Story 4: view and edit in the web UI.
5. User Story 5: version change, clone and restore.

## Points to confirm

| Point | Proposed default |
|---|---|
| The PRD stops today's injection for every component with a component container; the spec and this plan stop it only for components with an override ([research](./research.md#workloads-that-the-override-does-not-change-keep-todays-injection)) | Keep the spec, and ask the PRD reviewer to confirm |
| A request below the limit of an extended resource is accepted, and the rollout fails | Keep the spec, and ask the PRD reviewer to confirm |
| A backup of Neo4j under a database memory limit was not verified | Check it during implementation ([quickstart](./quickstart.md#scenario-7-back-up-infrahub-enterprise-with-a-database-memory-limit)) |
| The recovery of a `StatefulSet` pod that Kubernetes does not replace was not verified | Check it during implementation ([quickstart](./quickstart.md#scenario-8-recover-a-statefulset-pod-that-kubernetes-does-not-replace)) |

## Complexity Tracking

The Constitution Check has no violation.
