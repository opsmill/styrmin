# Tasks: Per-component CPU and memory resource overrides

**Input**: design documents in `specs/035-component-resource-overrides/`

**Documents**: [plan.md](./plan.md), [spec.md](./spec.md), [research.md](./research.md), [data-model.md](./data-model.md), [contracts/](./contracts/), [quickstart.md](./quickstart.md), [critique](./critiques/critique-20261230-093815.md)

**Tests**: required. [Constitution §V](../../dev/constitution.md) asks for test-first development, a propagation test for each GraphQL change and an end-to-end test observed to pass. In each phase, write the tests first, and confirm that the tests of new behavior fail before writing the implementation.

**Organization**: one phase for each user story of the spec, in the [order of delivery](./plan.md#order-of-delivery) of the plan.

## Format of a task

`- [ ] T000 [P] [US1] Description with the file path`

- `[P]`: the task can run at the same time as the other `[P]` tasks of the same list, because it changes other files and waits for no unfinished task of that list.
- `[US1]` to `[US5]`: the user story of [spec.md](./spec.md) that the task serves.

## Rules for every task

- The implementation does not push the branch and does not open, edit or comment on a pull request.
- Run `uv run invoke format lint` before any commit.
- Review new code with the `deslop` skill, when it is available.
- Do not edit generated files by hand: `schema.graphql`, `python_sdk/src/styrmin_sdk/graphql/_generated/` and `frontend/src/generated/graphql.ts`.
- Change no application driver, Helm chart or database schema.
- Unit tests use no database, network or other process ([AGENTS.md](../../AGENTS.md)).
- Field rules, error details and messages are in [data-model.md](./data-model.md) and [contracts/](./contracts/). Tasks point to them and do not repeat them.

## Phase 1: State of the branch before any change

- [ ] T001 Install the dependencies (`uv sync`, then `pnpm install` in `frontend/`), run `uv run invoke lint`, `uv run invoke test`, `uv run pytest python_sdk/tests cli/tests` and `pnpm test` in `frontend/`, and record each failure that exists before the change in `specs/035-component-resource-overrides/e2e-evidence.md`

## Phase 2: Stored override and GraphQL input that every user story needs

Purpose: the server can store `components.<name>.resources`, and the SDK can send it.

### Tests first

- [ ] T002 [P] Write tests of the stored shape in `backend/tests/unit/context/test_component_config_block_resources.py`:
  - a component block with `resources` loads and serializes with the same values;
  - a block without `resources`, or with empty `requests` and `limits`, serializes without the key, so that the driver context of a deployment without an override stays the same (SC-007);
  - an unknown key in the block, in `resources`, in `requests` or in `limits` is refused.
- [ ] T003 [P] Write tests of the new context field in `backend/tests/unit/context/test_component_context_resources.py`:
  - a component context without an applied override serializes without `resource_override`;
  - with an applied override and no value from another level, `resource_override` is still serialized, because the agent reads its presence.

### Implementation

- [ ] T004 [P] Add `resources: ResourceRequirements | None` to `ComponentConfigBlock` in `python_sdk/src/styrmin_sdk/driver_format/context/models/config.py`, and leave the key out of the serialization when it holds no value, as is done for an unset `replicas`
  - Change neither `ResourceSpec` nor its quantity pattern, which loads stored configurations.
  - Fields from [data-model.md](./data-model.md#resource-override-stored-with-the-deployment): `Deployment.config.components.<name>.resources`, `resources.requests`, `resources.limits`, and `cpu`, `memory`, `ephemeral_storage` and `extended` in each of the two.
- [ ] T005 [P] Add the model `ResolvedComponentResourceOverride` and the field `ComponentContext.resource_override` in `python_sdk/src/styrmin_sdk/driver_format/context/models/components.py`, and export the model again from `backend/styrmin_backend/context/models/components.py`
  - Leave `resource_override` out of the serialization only when it is `None`.
  - Field from [data-model.md](./data-model.md#driver-context-read-by-driver-templates-and-by-the-agent): `components.<name>.resource_override.values_without_override`.
- [ ] T006 Add `resources: ResourceRequirementsInput | None = None` to `ComponentConfigInput` in `backend/styrmin_backend/api/definitions/deployment/inputs.py`, with the description of [contracts/graphql.md](./contracts/graphql.md#write-a-resource-override) (FR-001)
  - In `_flatten_components`, drop a `resources` value that holds no quantity, an empty `extended` map included, because the server stores this dictionary.
- [ ] T007 Regenerate `schema.graphql` (`uv run styrmin export graphql-schema schema.graphql`), then the SDK and frontend types (`uv run invoke generate`)

Check at the end of the phase: the tests of T002 and T003 pass, and `uv run invoke lint` reports no new error.

## Phase 3: User Story 1 - Size one component without changing the others (Priority: P1)

Goal: a platform operator sets, views and clears the CPU and memory requests and limits of one component through the GraphQL API, the SDK or a manifest, and the pods of that component get them.

Independent test: in an environment that sets `scheduling.resources.requests`, deploy an application with several components, set overrides on two of them, check the pods and the read views, clear the overrides and check the pods again.

### Tests first

- [ ] T008 [P] [US1] Add merge cases to `TestPopulateComponentScheduling` in `backend/tests/unit/services/test_services_context.py`:
  - the order of FR-002, key by key, with `extended` merged by resource name;
  - the source `component` for values of the override and of the application driver default;
  - a component whose only scheduling value is the override;
  - no merge for a component without a component container;
  - resource injection off: the values are reported and `resource_override` is absent;
  - `values_without_override` holds levels 1 to 3 of [data-model.md](./data-model.md#effective-resources-computed-for-each-component).
- [ ] T009 [P] [US1] Add resources patch cases to `backend/tests/unit/services/test_scheduling_patch_builder.py` and `backend/tests/unit/agent/test_application_builder_scheduling.py` for [contracts/post-render-patch.md](./contracts/post-render-patch.md):
  - a component with an applied override gets no resources patch for its `Deployment` and `StatefulSet` workloads;
  - its `Job`, `CronJob`, `DaemonSet` and `ReplicaSet` workloads get today's patch with `values_without_override`, and no resources patch when it holds no value;
  - a component without an applied override gets the same patches as before the change (FR-012, SC-007).
- [ ] T010 [P] [US1] Add component container patch cases to `backend/tests/unit/agent/test_container_merge_patch.py` and `backend/tests/unit/services/component_container/test_patch_builder.py`:
  - `ephemeral_storage` is written as `ephemeral-storage`, and `extended` names sit next to `cpu` and `memory`;
  - a component whose only override is `resources` gets the merge patch and the guard that fails with `COMPONENT_CONTAINER_NOT_FOUND`.
- [ ] T011 [P] [US1] Add a kustomize case to `backend/tests/integration/test_component_container_kustomize.py`: chart keys that the patch does not name stay, and the sidecar, the init container and the `Job` do not change (FR-003, FR-004)
- [ ] T012 [P] [US1] Write propagation tests in `backend/tests/functional/graphql/test_resource_overrides_propagation.py`, with operations in `backend/tests/functional/graphql/operations/`, on the model of `test_replica_overrides_propagation.py`:
  - `deploy`, `updateDeployment` and `updateDeploymentVersion` store the override;
  - `resources` left out or `null`, or with empty `requests` and `limits`, stores nothing;
  - `componentResources` returns rows sorted by component, with one orphaned and one not applicable;
  - `resolvedScheduling` holds the values of the override with the source `component`.
- [ ] T013 [P] [US1] Add SDK cases to `python_sdk/tests/test_deployments.py`:
  - `scale` sends every stored `resources` again, `ephemeral_storage` and `extended` included (FR-013);
  - `apply` of a manifest sends `resources`;
  - `get_component_resources` returns the stored overrides and the effective values.
- [ ] T014 [P] [US1] Add cases to `cli/tests/test_deployments.py` for the [Resources table](./contracts/cli-and-sdk.md#styrminctl-deployments-get): rows for `ephemeral_storage` and `extended` names, the three notes, and a server of an earlier release
- [ ] T015 [P] [US1] Add a case to `frontend/src/lib/deployment-input.test.ts`: `componentsDictToList` keeps `resources`, `ephemeral_storage` and `extended` included (FR-013)
- [ ] T016 [P] [US1] Extend `test_scheduling_end_to_end` in `backend/tests/e2e/test_pod_scheduling.py`:
  - set an override on `server` and check that its component container has the effective values;
  - check that the hook `Job` of `server` is unchanged and that the `database` pods are not restarted;
  - with no `scheduling.resources` on the environment or the deployment, set only `limits.memory` on `server`, and check that its component container has this limit and still has the CPU and memory requests of the chart (FR-004);
  - remove the override and check that no value of it remains.

### Implementation

- [ ] T017 [P] [US1] Merge the override in `resolve_component_scheduling` in `backend/styrmin_backend/services/context.py`, above the default of the application driver, with the source `component`, only when the driver declares a component container
  - In `_populate_component_scheduling`, handle a component whose only value is the override.
  - Set `resource_override` when the override holds a value, the component container is declared and resource injection is on.
  - Reuse `_merge_resource_requirements` of `python_sdk/src/styrmin_sdk/driver_format/context/resolvers.py`.
  - Fields from [data-model.md](./data-model.md#driver-context-read-by-driver-templates-and-by-the-agent): `deployment.config.components.<name>.resources`, `components.<name>.scheduling.config.resources`, `components.<name>.scheduling.provenance`, `components.<name>.resource_override.values_without_override`.
- [ ] T018 [P] [US1] Select the workload kinds of the resources patch in `build_resources_patches` (`backend/styrmin_backend/services/scheduling/patch_builder.py`) and in `backend/styrmin_backend/agent/service/kubernetes/resources/builders/application.py`, as in [contracts/post-render-patch.md](./contracts/post-render-patch.md#scheduling-patches)
- [ ] T019 [P] [US1] Add `resources` to `ContainerMergePatch` in `backend/styrmin_backend/agent/service/kubernetes/resources/blocks/patches.py`, converted with `_resource_spec_to_k8s`
- [ ] T020 [US1] Add `resources` to `ApplicableOverrides` and to its `is_empty` in `backend/styrmin_backend/services/component_container/overrides.py`, with the effective values when `resource_override` is present, and pass it to the merge patch in `backend/styrmin_backend/services/component_container/patch_builder.py`
- [ ] T021 [US1] Add `Deployment.componentResources` and the types of [contracts/graphql.md](./contracts/graphql.md#read-the-stored-overrides) in `backend/styrmin_backend/api/definitions/deployment/model.py`, make `resolved_scheduling` use the same merge as T017, and regenerate `schema.graphql`
  - Give the Strawberry classes Python names that do not collide with the Pydantic models `ResourceSpec` and `ResourceRequirements`.
  - Fields from [data-model.md](./data-model.md#stored-override-read-through-graphql): `Deployment.componentResources.component`, `Deployment.componentResources.resources`, `Deployment.componentResources.isOrphaned`, `Deployment.componentResources.isApplicable`.
- [ ] T022 [US1] Change `python_sdk/src/styrmin_sdk/resources/deployments.py`:
  - add the query `python_sdk/src/styrmin_sdk/graphql/get_deployment_component_resources.graphql`, which reads `componentResources` and `resolvedScheduling`, then run `uv run invoke generate` and `uv run invoke validate-graphql`;
  - add the method `get_component_resources`;
  - include `resources` in `_stored_component_inputs`, validating the stored dictionary with `ResourceRequirementsInput`.
- [ ] T023 [US1] Show the Resources table after the Components table in `get` of `cli/src/styrminctl/commands/deployments.py`, and print a note instead against a server of an earlier release (FR-014)
- [ ] T024 [P] [US1] Keep `resources` in `componentsDictToList` and add it to `ReadComponentBlock` in `frontend/src/lib/deployment-input.ts`, converted with `normalizeResourceRequirements` (FR-013)
- [ ] T025 [US1] Run `uv run pytest backend/tests/e2e/test_pod_scheduling.py -v -s --pdb` until it passes (put `sleep infinity |` first in a shell without a terminal), and record the evidence of Constitution §V in `specs/035-component-resource-overrides/e2e-evidence.md`

Check at the end of the phase: an operator can size one component through the API, the SDK or a manifest, and view the result. Release it only together with User Story 2.

## Phase 4: User Story 2 - Refuse invalid resource values before they are saved (Priority: P1)

Goal: a write with an invalid quantity, a request above a limit, or an override on a component that cannot take one returns an error and saves nothing.

Independent test: submit each invalid case through the GraphQL API, and check the error code, that the stored configuration is unchanged and that no reconciliation starts.

### Tests first

- [ ] T026 [P] [US2] Write quantity parser tests in `backend/tests/unit/services/resources/test_quantity.py` (new folder, with `__init__.py`): every accepted and refused value of [research.md](./research.md#quantities-are-checked-when-written-with-the-kubernetes-grammar), `1000m` equal to `1`, and `1Gi` above `1G` (FR-007)
- [ ] T027 [P] [US2] Write tests of the write checks in `backend/tests/unit/services/resources/test_validator.py`:
  - each rule and error code of [data-model.md](./data-model.md#validation-rules-and-error-codes);
  - the order of the codes: component, then quantity, then request above limit;
  - an unchanged override and a removed override are accepted;
  - values that reach no pod are left out of the comparison, and the values without the override are compared;
  - a driver without components is compared without a component name;
  - a stored value that the parser cannot read returns `INVALID_RESOURCE_QUANTITY`.
- [ ] T028 [P] [US2] Write refusal tests in `backend/tests/functional/graphql/test_resource_override_refusals.py` for `deploy`, `updateDeployment`, `updateDeploymentVersion`, `createEnvironment`, `updateEnvironment` and `cloneEnvironment`:
  - the error code and its details;
  - nothing is saved and no reconciliation starts;
  - a refused clone creates no record and no backup (FR-015).
- [ ] T029 [P] [US2] Add a case to `backend/tests/unit/services/backup/test_environment_clone_service.py`: a clone creates the counterpart of a source that holds an orphaned override, an override that is not applicable, and a quantity that the strict parser refuses, stored in the source deployment or in its environment (FR-011)

### Implementation

- [ ] T030 [US2] Create the package `python_sdk/src/styrmin_sdk/driver_format/context/validation/resources/` on the model of `python_sdk/src/styrmin_sdk/driver_format/context/validation/replicas/` (FR-006)
  - A strict quantity parser, the quantity rules and the comparisons.
  - The errors `UnknownComponentResourceOverrideError`, `InvalidResourceQuantityError` and `ResourceRequestExceedsLimitError`, with the details of [data-model.md](./data-model.md#validation-rules-and-error-codes).
  - Fields with rules of their own, from [data-model.md](./data-model.md#resource-override-stored-with-the-deployment): `Deployment.config.components.<name>.resources.requests.memory`, `resources.limits.memory`, `resources.requests.ephemeral_storage`, `resources.limits.ephemeral_storage`, `resources.requests.extended`, `resources.limits.extended`.
- [ ] T031 [P] [US2] Add `"resources"` to `ComponentContainerSlot`, and its message to `ComponentContainerNotDeclaredError`, in `python_sdk/src/styrmin_sdk/driver_format/context/validation/env_vars/exceptions.py`
- [ ] T032 [US2] Write the server checks in `backend/styrmin_backend/services/resources/validator.py`, and export the errors again from `backend/styrmin_backend/services/resources/exceptions.py` (FR-005)
  - Check the component, then the quantities, then requests against limits.
  - A component takes an override only with a component container, the field `components.<name>.container` of [data-model.md](./data-model.md#component-container-declared-by-the-application-driver).
  - "Unchanged" compares the parsed `ResourceRequirements` field by field, so `1` and `1000m` differ.
- [ ] T033 [US2] Call the checks from the deployment writes in `backend/styrmin_backend/services/deployment.py`:
  - in `_validate_config_write`, before the Pydantic validation, so that a malformed quantity returns `INVALID_RESOURCE_QUANTITY`;
  - in `update_deployment`, compare the effective values with the configuration that will be in effect, also when the write sends no configuration (FR-007);
  - in `update_deployment_version`, for every component of the target version;
  - in `deploy_application`, after the environment is loaded and before `_ensure_ingress_controller`;
  - add a parameter to `deploy_application` by which a clone states that the configuration is a captured one, so that the component rules and the quantity rules accept it.
- [ ] T034 [US2] Call the checks from `create_environment` and `update_environment` in `backend/styrmin_backend/services/environments.py`
  - An update compares every deployment of the environment that is not deleted or being deleted, before it saves.
  - Give `create_environment` a parameter so that a clone does not apply the quantity rules to captured values.
- [ ] T035 [US2] Check a clone in `backend/styrmin_backend/services/backup/clone.py`, before any record or backup ([write checks](./research.md#write-checks-run-before-anything-is-saved), FR-015):
  - the quantities of the config override, before `_canonicalise_environment_config`;
  - the requests and limits of the environment values of the clone;
  - the effective values of each deployment that the clone would create, next to `_refuse_uncloned_references`.
- [ ] T036 [US2] Pass the two new parameters from `_create_counterpart` and `_create_cloned_environment` in `backend/styrmin_backend/workflows/templates/clone.py`
- [ ] T037 [P] [US2] Check whether `updateEnvironment` and `updateDeployment` can run at the same time and together break FR-007 ([critique E6](./critiques/critique-20261230-093815.md)), and record the result in `specs/035-component-resource-overrides/research.md`. Add no lock without a decision of the user
- [ ] T038 [US2] Add a refusal step to `test_scheduling_end_to_end` in `backend/tests/e2e/test_pod_scheduling.py`: an environment update with a CPU request above the CPU limit of the override is refused with `RESOURCE_REQUEST_EXCEEDS_LIMIT`, and the pods do not change. Run the test and record the evidence in `specs/035-component-resource-overrides/e2e-evidence.md`

Check at the end of the phase: User Stories 1 and 2 can be released together.

## Phase 5: User Story 3 - Fail `apply` on an unknown configuration key (Priority: P2)

Goal: a manifest with an unknown key under `spec.config` fails, and the failure names the key.

Independent test: apply manifests with unknown keys under `spec.config`, `spec.config.components[]` and `spec.config.components[].resources`, and check the report, the exit code and that nothing changed on the server.

### Tests first

- [ ] T039 [P] [US3] Add cases to `python_sdk/tests/test_input_checks.py`: a field written under both of its names is refused when the caller asks for it, keys of free JSON fields are accepted, and paths carry list indexes
- [ ] T040 [P] [US3] Add cases to `python_sdk/tests/test_deployments.py` for [unknown keys](./contracts/cli-and-sdk.md#unknown-keys-under-specconfig):
  - the manifest fails with every path, the other manifests are applied, and nothing changes for the failed one;
  - `name` and `parameters` are refused on creation and accepted on update;
  - service name override rows are checked.
- [ ] T041 [P] [US3] Add cases to `cli/tests/test_deployments.py`: `create`, `update` and `update-version` refuse an unknown key under `components[].resources` and name its path (FR-017)
- [ ] T042 [P] [US3] Add a manifest with `spec.config.components[0].resources.limts` to `test_apply_files_batch_continues_past_failure` in `backend/tests/e2e/test_deployments_apply.py`

### Implementation

- [ ] T043 [US3] Add an option to `validate_input_strict` in `python_sdk/src/styrmin_sdk/_input_checks.py` that refuses a field written under both of its names, and keep the current behavior for `python_sdk/src/styrmin_sdk/resources/clusters.py`
- [ ] T044 [US3] Run the strict check in `_build_config_input` and `_build_update_input` of `python_sdk/src/styrmin_sdk/resources/deployments.py`, before any change on the server, with paths that start with `spec.config.` and the messages of [contracts/cli-and-sdk.md](./contracts/cli-and-sdk.md#unknown-keys-under-specconfig) (FR-009)
- [ ] T045 [US3] Check `components[].resources` of the `--config` payload of `create`, `update` and `update-version` in `cli/src/styrminctl/commands/deployments.py`
- [ ] T046 [P] [US3] Describe the new failure in `docs/docs/reference/styrminctl.md`, and add the fragment `changelog/382.changed.md` with `uv run towncrier create`, as a change of behavior (decision 15 of the spec)
- [ ] T047 [US3] Run `uv run pytest backend/tests/e2e/test_deployments_apply.py -v -s --pdb` until it passes, and record the evidence in `specs/035-component-resource-overrides/e2e-evidence.md`

## Phase 6: User Story 4 - View and edit component CPU and memory in the web UI (Priority: P3)

Goal: an operator views the effective resources of each component in the configuration summary, and sets or clears CPU and memory requests and limits in the edit drawer.

Independent test: open a deployment where one component has `ephemeral_storage` and `extended` values, change CPU and memory on another component, save, and check the summary and the stored configuration.

### Tests first

- [ ] T048 [P] [US4] Add cases to `frontend/src/lib/config-diff.test.ts`: each changed value of `resources` is one entry, `components[<name>].resources.requests.<key>` or `limits.<key>`, ephemeral storage and extended resources included
- [ ] T049 [P] [US4] Add cases to `frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.test.tsx` for the [configuration summary](./contracts/web-ui.md#configuration-summary-of-a-deployment)
- [ ] T050 [P] [US4] Add cases to `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.test.tsx` and `frontend/src/lib/deployment-input.test.ts`:
  - the fields that each kind of component gets, as in the [edit drawer contract](./contracts/web-ui.md#edit-drawer);
  - emptying the four fields keeps `ephemeral_storage` and `extended`;
  - a read-only override can be removed.
- [ ] T051 [P] [US4] Extend `test_drawer_scheduling_edit` in `backend/tests/e2e/configuration/test_drawer_scheduling_edit.py`, with the page object `backend/tests/e2e/pages/deployment_detail.py`:
  - start from an override on `database` that holds only `ephemeral_storage`, because an extended resource that no node has would keep the pod `Pending`;
  - set a CPU limit on `server`, check that the review lists it, and apply;
  - check that the summary shows the values with their sources, and that the stored override of `database` is unchanged;
  - submit a request above a limit, and check that the drawer shows the error and that nothing is saved.

### Implementation

- [ ] T052 [US4] Add `componentResources` to `frontend/src/graphql/get_deployment.graphql`, read the effective values with `frontend/src/graphql/get_deployment_resolved_scheduling.graphql` as a separate query, so that a scheduling error does not empty the deployment page, and run `pnpm codegen` in `frontend/`
- [ ] T053 [US4] Show the resources in `frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.tsx`, with the data passed from `frontend/src/components/deployment/configuration/ConfigurationTab.tsx`
- [ ] T054 [US4] Add the fields of the [edit drawer contract](./contracts/web-ui.md#edit-drawer) in `frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.tsx`, and remove the emptied CPU and memory values in `componentsFormToInput` (`frontend/src/lib/deployment-input.ts`), keeping `ephemeralStorage` and `extended` (FR-010)
- [ ] T055 [P] [US4] List the resource changes in `diffComponents` of `frontend/src/lib/config-diff.ts`, in the component overrides section
- [ ] T056 [US4] Run `pnpm test`, `pnpm lint` and `pnpm build` in `frontend/`, then `uv run pytest backend/tests/e2e/configuration/test_drawer_scheduling_edit.py -v -s --pdb` until it passes, and record the evidence in `specs/035-component-resource-overrides/e2e-evidence.md`

## Phase 7: User Story 5 - Keep resource overrides through upgrades, clones and restores (Priority: P3)

Goal: an operator upgrades the application driver version, clones an environment or restores a backup without entering the resource values again.

Independent test: run each operation on a deployment with an override, then check the stored configuration and the pods.

### Tests first

The plan lists functional tests only for this story. T063 adds end-to-end checks, because [AGENTS.md](../../AGENTS.md) asks for end-to-end coverage of every new feature.

- [ ] T057 [P] [US5] Write version change tests in `backend/tests/functional/graphql/test_resource_override_lifecycle.py` for the [changes of a stored override](./data-model.md#changes-of-a-stored-override) (FR-008):
  - a version that removes the component or its component container keeps the override, reports it and changes no pod;
  - that override can be removed, and causes no other change to be refused;
  - a version that brings the component back applies the override again, and the version change is checked;
  - resource injection turned off, then on.
- [ ] T058 [P] [US5] Add cases to `backend/tests/functional/graphql/test_environment_clone.py`: each counterpart holds the overrides of its source, orphaned ones included (FR-011)
- [ ] T059 [P] [US5] Add a case to `backend/tests/unit/services/test_adopt_restored_instance.py`: an in-place restore returns the override that the deployment had when the backup was taken (FR-011)
- [ ] T060 [P] [US5] Add a case to `backend/tests/functional/graphql/test_environment_backup.py`: an environment restore whose values conflict with an override is not refused (FR-016)
- [ ] T061 [P] [US5] Add cases to `python_sdk/tests/test_deployments.py`:
  - `apply` returns the kind `resources` for an override that is not applied;
  - `apply` reads `componentResources` in a separate query, only when the manifest sets `resources`;
  - `apply` still works against a server of an earlier release.
- [ ] T062 [P] [US5] Add cases to `cli/tests/test_deployments.py` for the two [warnings](./contracts/cli-and-sdk.md#warning-for-an-override-that-is-not-applied)
- [ ] T063 [P] [US5] Add override checks to two existing tests in `backend/tests/e2e/test_backup_restore.py`, which deploy no further application:
  - `test_environment_clone_lifecycle`: set an override on `server` of the source deployment before the clone, and check that the counterpart holds it (FR-011);
  - `test_backup_and_restore_lifecycle`: set an override before the backup, change it after the backup, and check that the restore returns the first values in the configuration and in the pods (FR-011);
  - remove the override at the end of each test, because other tests of the session use the deployment.

### Implementation

- [ ] T064 [US5] Add the kind `resources` to `OverrideKind` in `python_sdk/src/styrmin_sdk/models/deployment_manifest.py`, and report it from `_override_kinds` and `_inapplicable_overrides` of `python_sdk/src/styrmin_sdk/resources/deployments.py`
- [ ] T065 [US5] Print the two warnings in `_print_inapplicable_warning` and add the label to `_OVERRIDE_KIND_LABELS` in `cli/src/styrminctl/commands/deployments.py`
- [ ] T066 [US5] Make the tests of T057 to T060 pass, changing where needed `backend/styrmin_backend/services/deployment.py` (`update_deployment_version`, `adopt_restored_instance`) and `backend/styrmin_backend/workflows/templates/clone.py`. Add no check to `restore_environment_backup` in `backend/styrmin_backend/services/backup/environment.py` (FR-016)
- [ ] T067 [US5] Run `uv run pytest backend/tests/e2e/test_backup_restore.py -k "test_environment_clone_lifecycle or test_backup_and_restore_lifecycle" -v -s --pdb` until both tests pass, and record the evidence in `specs/035-component-resource-overrides/e2e-evidence.md`

Check at the end of the phase: the override is kept through a version change, a clone and a restore.

## Phase 8: Checks on a cluster, documentation and final verification

- [ ] T068 Run [quickstart scenario 7](./quickstart.md#scenario-7-back-up-infrahub-enterprise-with-a-database-memory-limit) and record the result in `specs/035-component-resource-overrides/research.md`
  - If a container is stopped for lack of memory, limit the heap of `neo4j-admin` in `backend/styrmin_backend/agent/service/kubernetes/velero/hooks.py`, not in the application driver. How to set this limit is not verified.
- [ ] T069 Run [quickstart scenario 8](./quickstart.md#scenario-8-recover-a-statefulset-pod-that-kubernetes-does-not-replace), and record in `specs/035-component-resource-overrides/research.md` which recovery steps work, before T070 describes them
- [ ] T070 [P] Write `docs/docs/concepts-and-architecture/resource-overrides.md` and add it to `docs/sidebars.ts`. The page covers:
  - the order of the levels, and when the chart value stays;
  - the refusals of a write;
  - the chart values that come back with a first override, and the effect of a memory limit on Neo4j;
  - the upgrade order and the steps to go back (decision 17 of the spec);
  - the recovery of a `StatefulSet` pod, resource injection off, and `Job` workloads that do not change.
- [ ] T071 [P] Describe the Resources table, the warnings, `scale` and the `--config` check in `docs/docs/reference/styrminctl.md`
- [ ] T072 [P] Add the three new error codes and `override: "resources"` to `docs/docs/reference/python-sdk-errors.md`
- [ ] T073 [P] Describe `resource_override` and the effective values in `docs/docs/drivers/context.md`, and in `docs/docs/drivers/creating-a-driver.md` that a component takes an override only with a component container
  - `context.md` also says that a template that reads `scheduling.config.resources` now reads override values ([critique E9](./critiques/critique-20261230-093815.md)).
- [ ] T074 [P] Write the ADR `dev/adr/<number>-per-component-resource-overrides.md`, with the next free number after checking every remote branch (0098 was free on 2026-12-30)
- [ ] T075 [P] Update `dev/guides/pod-scheduling.md`, `dev/knowledge/backend/services.md` and `dev/knowledge/frontend/deployment-configuration.md`
- [ ] T076 [P] Add "Resource override" to `CONTEXT.md`, update "Component overrides" and "Component container" there, and do the same in `docs/docs/concepts-and-architecture/glossary.md`
- [ ] T077 [P] Add the fragment `changelog/382.added.md` with `uv run towncrier create`
- [ ] T078 Run scenarios 1 to 6 of the [manual checks](./quickstart.md#manual-checks-on-the-local-demo) on the local demo, and record the results in `specs/035-component-resource-overrides/e2e-evidence.md`
- [ ] T079 Verify the final code, and record the results in `specs/035-component-resource-overrides/e2e-evidence.md`:
  - the [automated checks](./quickstart.md#automated-checks), `pnpm lint` and `pnpm build` in `frontend/`, and `pnpm install` and `pnpm build` in `docs/`;
  - every new or changed end-to-end test, one at a time;
  - `git diff origin/develop -- backend/styrmin_backend/db helm driver` is empty;
  - remove the local demo that this work started (`uv run invoke destroy`).

## Dependencies

### Order of the phases and user stories

```text
Phase 1 -> Phase 2 -> US1 -> US2 -> US4 and US5
              |
              +-----> US3
```

- US2 adds checks on the values that US1 stores and merges.
- US3 needs only Phase 2, which makes `resources` a known key.
- US4 needs US1, and US2 for the refusal in the edit drawer.
- US5 needs US1 and US2.
- Phase 8 follows the user stories that are delivered.

US1, US3 and US5 change `python_sdk/src/styrmin_sdk/resources/deployments.py`, `cli/src/styrminctl/commands/deployments.py` and their tests. US1 and US4 both change `frontend/src/lib/deployment-input.ts`. Do not work at the same time on two stories that change the same file.

### Order inside a phase

Write the tests first, then the implementation in the order of the list. Tasks marked `[P]` in the same list can run together.

## Parallel examples

| Phase | Tasks that can run together | Then |
|---|---|---|
| Phase 2 | T002 and T003, then T004 and T005 | T006, T007 |
| US1 | T008 to T016 | T017, T018, T019 and T024 together, then T020 to T023, then T025 |
| US2 | T026 to T029, then T030 and T031 | T032 to T036 in order, T037 at any time, then T038 |
| US3 | T039 to T042 | T046 next to T043 to T045, then T047 |
| US4 | T048 to T051 | T055 next to T052 to T054, then T056 |
| US5 | T057 to T063 | T064 to T067 in order |
| Phase 8 | T070 to T077, after T068 and T069 | T078, T079 |

## Implementation strategy

1. Smallest release: Phase 1, Phase 2, User Story 1 and User Story 2. The plan releases the two stories together, because without the checks an invalid value is saved and the rollout fails.
2. User Story 3, which is useful without the others.
3. User Story 4, then User Story 5.
4. Every release includes the documentation and the changelog of the stories it delivers ([Constitution §VII](../../dev/constitution.md)), so write the Phase 8 pages for a story before releasing it.

## What these tasks do not settle

- The PRD reviewer has not confirmed two [points of the plan](./plan.md#points-to-confirm): today's injection stops only for components with an override, and a request below the limit of an extended resource is accepted.
- The Neo4j Enterprise edition, APOC procedures and concurrent clients are [not verified](./research.md#neo4j-sizes-its-heap-and-page-cache-within-a-container-memory-limit).
- The kustomize library of the Flux helm-controller is not verified until T025 passes.
- The [critique](./critiques/critique-20261230-093815.md) points P8 (no warning when `apply` removes an override), P10 (extended resource name without a domain prefix) and P12 (no measure after the release) are not tasks.
- A clone may refuse an env var or replica override that the source holds on a removed component, because the clone creates the counterpart as a new deployment. This was read in the code and not tested, and this feature does not change it.
