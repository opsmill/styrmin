# Alignment of the resource override specification with its PRD

## Sources

- PRD: [comment on issue #382](https://github.com/opsmill/styrmin/issues/382#issuecomment-8215428242), read with `gh api` on 2026-12-30.
- Specification: [spec.md](./spec.md), read in full.

## Verdict

MINOR DRIFT

## Summary of the differences

The PRD asks for CPU and memory requests and limits that a platform operator sets per component, and for invalid values and unknown manifest keys to be refused. Every goal, requirement (FR-001 to FR-012), edge case and out-of-scope item of the PRD is in the specification. The differences are limits that the specification changes, additions, and two details that it leaves out.

It is not known whether the PRD author accepts these three differences:

- `styrminctl deployments apply` may read from the server before it refuses an unknown key (difference 1).
- Clearing an override does not revert a `StatefulSet` pod that Kubernetes does not replace (difference 2).
- A memory value copied from a Kubernetes object can be refused (difference 3).

## Differences from the PRD

A "Minor" difference means that a platform operator or a developer gets something other than what the PRD describes, and the goals of the PRD are still met. A "Note" is an addition that follows from the PRD, or that covers a case the PRD does not mention.

| # | Severity | Category | PRD reference | Spec reference | Description |
|---|----------|----------|---------------|----------------|-------------|
| 1 | Minor | changed | Journey P2, acceptance scenario 1 and independent test; FR-009 | User Story 3, scenarios 1 and 3; decision 14 | The PRD requires `styrminctl deployments apply` to fail before any server call. The specification requires only that nothing changes on the server for the manifest with the unknown key: the command can read from the server first, and it applies the other manifests of the run. This meets FR-009 ("before making any server mutation"), which is less strict than the scenario. [research.md](./research.md) and [tasks.md](./tasks.md) (T044) place the check where the SDK builds the input, which is after it reads the environment and the deployment ([deployments.py](../../python_sdk/src/styrmin_sdk/resources/deployments.py)). A key that neither a creation nor an update accepts, such as `resources.limts`, could be refused before any server call, because only `name` and `parameters` are accepted by an update and refused by a creation ([input_types.py](../../python_sdk/src/styrmin_sdk/graphql/_generated/input_types.py)). |
| 2 | Minor | changed | SC-003; user story 4 | SC-005; decision 19; Edge Cases | The PRD requires a cleared override to revert 100 % of the affected pods at the next reconciliation. The specification excepts a `StatefulSet` pod that is not Ready and that Kubernetes does not replace, and the platform operator has to recover it. Kubernetes documents this behavior ([forced rollback](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/#forced-rollback)). |
| 3 | Minor | added | FR-006; user story 5 | FR-006; decision 18; User Story 2, scenario 3 | The specification refuses `memory` and `ephemeral_storage` quantities with the suffix `n`, `u` or `m`. The PRD asks to refuse malformed, negative and zero quantities, and Kubernetes accepts these suffixes ([research.md](./research.md), [resource units](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)). `kubectl` 1.36.1 also writes some values this way: `kubectl set resources --local` turns `1.2Gi` into `1288490188800m`. A platform operator who copies such a value from a Kubernetes object into a manifest is refused. The specification, the plan and the research notes do not mention this case. |
| 4 | Minor | changed | Implementation decision on the post-render patch builder; FR-003; FR-004 | FR-003; FR-004; FR-012; decision 1 | The PRD stops the existing resource injection for every component that has a component container. The specification stops it only for components that have a resource override. The PRD's decision would change pods of existing deployments that set `scheduling.resources`, which the assumptions of the PRD do not allow: the existing patch replaces the whole `resources` block of the first container ([patches.py](../../backend/styrmin_backend/agent/service/kubernetes/resources/blocks/patches.py)) in every workload with the component label, `Job` workloads included ([patch_builder.py](../../backend/styrmin_backend/services/scheduling/patch_builder.py)). |
| 5 | Minor | changed | FR-007; SC-002 | FR-007; decisions 4 and 8 | The comparison of requests with limits differs from the PRD. It also runs when an environment is created. For a component with an override, it also runs on the values without the override, which the `Job` workloads of the component get, so it can refuse a write that the PRD accepts. It leaves out values that are applied to no pod, for example when resource injection is turned off. |
| 6 | Minor | added | FR-007; SC-002 | FR-016; SC-003; User Story 5, scenario 5; decision 10 | An environment restore is not refused when the restored environment values conflict with a resource override, and the deployment reports a failed rollout. The restore writes the environment configuration and sends it to the deployments, as an environment update does ([environment.py](../../backend/styrmin_backend/services/backup/environment.py)). FR-007 of the PRD does not mention environment restores. SC-003 of the specification says that 100 % of writes with a request above a limit are refused and does not name this exception. |
| 7 | Minor | changed | Assumption that existing deployments see no behavior change | Decision 5; Edge Cases | A deployment or environment that already holds a request of `"0"`, or a request above a limit, can have a later write refused after the upgrade, even when the write changes something else and the deployment has no resource override. The specification follows FR-006 and FR-007 of the PRD, which cover every write. |
| 8 | Minor | added | Not covered by the PRD | Decision 17; SC-006 | The specification adds an upgrade order: the platform operator upgrades the server, the agents, the SDK and `styrminctl` before setting the first override. Before going back to an earlier release, the platform operator clears the overrides and waits until the new instances are active. The `scale` and `apply` commands of an earlier SDK or `styrminctl` remove stored overrides and report success. |
| 9 | Minor | dropped | FR-002 | FR-002 | The PRD requires the merged values and the source of each value in `GlobalContext`. FR-002 of the specification requires the same effective values in the context that application driver templates read, and does not name their sources. [data-model.md](./data-model.md) keeps the sources in `components.<name>.scheduling.provenance`. |
| 10 | Minor | dropped | Testing decisions, end-to-end scenario | "Tests and documents required before the feature is complete" | The specification requires an end-to-end test and lists no checks for it. The PRD requires the test to set only a limit on a component whose chart sets a request, to check that sibling pods and `Job` workloads do not change, and to check the revert after the override is cleared. [tasks.md](./tasks.md) T016 names the hook `Job`, the `database` pods and the revert, and does not name the case with only a limit. T011 plans an integration test in which chart values that the patch does not name are kept. |
| 11 | Note | added | FR-009; user story 6 | FR-017; decisions 20 and 21 | `styrminctl deployments create`, `update` and `update-version` refuse an unknown key under `components[].resources` in `--config`, so that a misspelled key does not remove a stored override. `apply` refuses a field written under both of its names, such as `env_vars` and `envVars`. |
| 12 | Note | added | SC-002; SC-003; SC-004 | FR-013; FR-014; FR-015; decisions 9, 12 and 13 | `styrminctl deployments scale` keeps stored overrides, while SC-004 of the PRD names only the edit drawer. `styrminctl deployments get` shows the effective values and their sources, which SC-003 asks for without naming a command. An environment clone that would put a request above a limit is refused before anything is created, as SC-002 asks. |
| 13 | Note | added | Out of Scope; FR-004; FR-010 | Out of Scope; decisions 3 and 16 | The specification also puts resource fields in the deploy form of the web UI out of scope, while the PRD names only the edit drawer and the configuration summary. The specification reports an override as not applied when resource injection is turned off. The PRD does not say how such an override is reported. |

## How the differences were checked

- The related parts of [research.md](./research.md), [tasks.md](./tasks.md), [data-model.md](./data-model.md) and [contracts/cli-and-sdk.md](./contracts/cli-and-sdk.md) were read, to see how the differences affect the implementation. [plan.md](./plan.md) was searched, not read in full.
- The code facts in differences 1, 4 and 6 were checked in the linked files.
- The `1.2Gi` conversion in difference 3 was run locally, without a cluster.
- The background facts in the Problem section of the specification, such as the sandbox CPU report, were not checked, because they are not requirements.
