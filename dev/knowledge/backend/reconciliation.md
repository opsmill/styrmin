# Reconciliation Engine

## Overview

The reconciliation engine implements declarative state management. It compares the **desired state** (a new `Instance` generated from a `Deployment`) with the **current state** (the existing active `Instance`) and produces a remediation plan to converge them.

```text
Deployment (desired state)
      |
      v
generate_instance_from_deployment()
      |
      v
New Instance ──┐
               ├── Comparator.compare() ──> DiffReport
Current Instance ─┘                            |
                                               v
                                     Remediator.generate_remediation()
                                               |
                                               v
                                         Remediation
                                               |
                                               v
                                     PrefectManager.run_action(APPLY_STATE)
                                               |
                                               v
                                     apply_state flow -> remediation.apply()
                                               |
                                               v
                                     Agent operation (create/update/upgrade_instance)
```

## Entry Point: `apply_state`

The reconciliation entry point is split across a FastAPI/server side and a Prefect side.

### Server-side: `services/reconciliation/__init__.py::apply_state`

```python
@inject(cast_result=False)  # type: ignore[arg-type]
async def apply_state(
    deployment: Deployment,
    current_instance: Instance | None,
    uow: UnitOfWork,
    prefect_manager: PrefectManager = Depends(get_manager),
) -> Task
```

Called by service functions in `services/deployment.py`:

- `deploy_application()` - First deployment (current_instance is None)
- `update_deployment()` - Config change (uses a two-UoW pattern — see below)
- `update_deployment_version()` - Version change

Server-side responsibility (post-#237 boundary):

1. Read `deployment.active_instance` as the new instance.
2. Create a `Task` with `type=TaskType.NOOP` (the Prefect flow refines the type once it computes the diff).
3. Submit `PrefectAction.APPLY_STATE` to Prefect with parameters `{task_id, deployment_id, new_instance_id, current_instance_id}` — **IDs only, no pre-built `Remediation`**.
4. Set `task.prefect_flow_run_id = flow_info.id` and return the task.

The diff and remediation are no longer built server-side. Pre-#237 we computed both here and serialized the `Remediation` pydantic model as a Prefect parameter — that froze the plan against a snapshot of the world and produced staleness bugs whenever DB writes landed between scheduling and the flow start (issue #237). The boundary now carries IDs, not plans.

### Prefect-side: `agent/tasks/orchestration.py::apply_state`

```python
@flow(...)
async def apply_state(
    task_id: UUID,
    deployment_id: UUID,
    new_instance_id: UUID,
    current_instance_id: UUID | None,
) -> State | None
```

Flow-side responsibility:

1. Open a fresh `UnitOfWork` with `async with get_unit_of_work() as uow:`; the session closes when the block ends.
2. Load the deployment by id; load both instances by id (converting DB models to domain `Instance` entities via the in-file `_build_instance_entity` helper, which mirrors the conversion already in `repository/deployment.py`).
3. Create a `Comparator(current_instance, new_instance)` and call `comparator.compare()` to get a `DiffReport`.
4. Create a `Remediator(uow)` and call `generate_remediation(diff_report)`.
5. If no remediation is needed, return `Completed("No remediation needed")`.
6. After the `get_unit_of_work()` block ends, call `remediation.apply(task_id=task_id)` and return its state. `apply` queues an agent operation of the matching kind (`create_instance`, `update_instance` or `upgrade_instance`) with `run_agent_operation` and waits until the agent ends it. The remediation holds only domain models and IDs, so it does not need the session, and the session's connection is released while the agent operation runs. When the operation fails, the flow fails the steps it left open and raises the error again.

Because the flow re-reads from the DB at run time, retries see fresh state — DB writes that landed between scheduling and the flow start are picked up rather than silently ignored. This is what closes the #237 bug class structurally.

### Two-UoW pattern in `update_deployment`

For mutations that affect the desired-state context (notably `service_name_overrides`), the server-side `update_deployment` splits its work into two UoW phases:

- **Phase 1** commits the user's intent: validation, name/config/parameter updates, `_ensure_ingress_controller`, and `reconcile_services_on_upgrade`. The DB is then in the post-rename state.
- **Phase 2** (a fresh `async with uow:` re-entry on the same request-scoped session) reloads the deployment, regenerates the instance via `generate_instance_from_deployment`, then runs a **server-side no-op guard** before persisting anything realised: it builds a `Comparator(current_instance, new_instance)` and calls `compare()`. If `report.diff is None` (the regenerated instance resolves to the current one), it logs and returns `None` — **no new active instance, no `apply_state`, no status change**. Only when the diff is non-empty does it set the new instance active, schedule `apply_state`, and commit. `update_deployment` therefore returns `Task | None`. This is what makes `apply` idempotent: re-applying an unchanged manifest creates no instance and dispatches no reconcile task.

The phase boundary is enforced by `commit()` between the two blocks. Phase 2's `find()` is a real DB round-trip on the same session and picks up phase-1's committed rows. `SqlModelUnitOfWork` is **not nest-safe** in the sense of opening a new session — the re-entry rebuilds repository handles on the same `AsyncSession`. The phase separation is a logical boundary that relies on the intervening `commit()`, not on session isolation.

The companion function `generate_instance_from_deployment()` creates a new `Instance` by resolving the deployment context and tagging the context with the instance id so the CRD can carry it for status correlation:

```python
async def generate_instance_from_deployment(deployment: Deployment, uow: UnitOfWork) -> Instance:
    context = await generate_context_from_deployment(deployment=deployment, uow=uow)
    instance = Instance.create(
        application_version=deployment.application_version,
        deployment_id=deployment.id,
        application_driver_version_id=deployment.application_driver_version_id,
        context=context,
    )
    # Tag the context with the instance id so the CRD carries it and the server
    # can correlate agent status reports to the active instance.
    instance.context.instance.id = instance.id
    return instance
```

## Diff Computation

### Comparator (`diffs/comparison.py`)

Compares two `Instance` objects using `deepdiff.DeepDiff`.

```python
class Comparator:
    def __init__(self, current_instance: Instance | None, new_instance: Instance | None)
    def compare(self) -> DiffReport
```

**Decision matrix:**

| current_instance | new_instance | Result |
|:---:|:---:|---|
| None | None | No diff |
| None | Present | `InstanceCreation` |
| Present | None | `InstanceDeletion` |
| Present | Present | `InstanceUpdate` (with diff entries) |

When both instances exist, DeepDiff compares their `model_dump()` output:

- Excludes `id`, `name`, `status` from comparison
- Collapses all context sub-changes into a single `ContextChange` entry
- The raw diff is serialized into typed `DiffEntry` objects

### Diff Types (`diffs/diffs.py`)

**Top-level diff types** (one per comparison):

```python
class Diff(BaseModel):
    instance: Instance  # Always the NEW instance

class InstanceCreation(Diff): ...
class InstanceDeletion(Diff): ...
class InstanceUpdate(Diff):
    diffs: list[DiffEntry]  # What changed
```

**Diff entries** (within `InstanceUpdate`):

```python
class ApplicationVersionChange(DiffEntry):
    current_value: str   # e.g., "1.5.0"
    new_value: str       # e.g., "1.6.0"

class ApplicationDriverVersionChange(DiffEntry):
    current_value: UUID  # Old driver version ID
    new_value: UUID      # New driver version ID

class ContextChange(DiffEntry):
    current_value: dict  # Old context dump
    new_value: dict      # New context dump
```

### Diff Serializer (`diffs/serializer.py`)

Maps DeepDiff paths to typed `DiffEntry` objects:

```python
class DiffSerializer:
    SERIALIZERS = {
        DiffEntrySerializer(
            paths=[ValuePath(path=["application_version"])],
            diff_class=ApplicationVersionChange,
        ),
        DiffEntrySerializer(
            paths=[ValuePath(path=["context"])],
            diff_class=ContextChange,
        ),
        DiffEntrySerializer(
            paths=[ValuePath(path=["application_driver_version_id"])],
            diff_class=ApplicationDriverVersionChange,
        ),
    }
```

The serializer builds an index of DeepDiff paths (e.g., `root['application_version']`) to serializer instances. When processing raw diffs, it looks up each changed path and creates the corresponding `DiffEntry`.

Unknown paths are silently ignored.

## Remediation Strategies

### Strategy Pattern (`remediation.py`)

```text
                    Remediator
                        |
                        v
                DiffReport.diff
                   /    |     \
                  /     |      \
InstanceCreation  InstanceUpdate  InstanceDeletion
       |                |               |
       v                v               v
InstanceCreation   InstanceUpdate   InstanceDeletion
   Strategy          Strategy         Strategy
       |                |               |
       v                v               v
  Remediation      Remediation       NotImplemented
(CREATE_INSTANCE) (UPDATE_INSTANCE
                   or UPGRADE_INSTANCE)
```

### Remediator

```python
class Remediator:
    def __init__(self, uow: UnitOfWork):
        self.strategies = {
            InstanceCreation: InstanceCreationStrategy(uow=self.uow),
            InstanceDeletion: InstanceDeletionStrategy(uow=self.uow),
            InstanceUpdate: InstanceUpdateStrategy(uow=self.uow),
        }

    async def generate_remediation(self, diff_report: DiffReport) -> Remediation | None
```

Maps diff TYPE to strategy. Only one strategy per diff type.

### Remediation Model

```python
class Remediation(BaseModel):
    instance: Instance
    type: RemediationType  # CREATE_INSTANCE, UPDATE_INSTANCE, UPGRADE_INSTANCE, etc.
    # Arguments of the agent operation: ids, hook names and flags only
    arguments: CreateInstanceArguments | UpdateInstanceArguments | UpgradeInstanceArguments | None

    async def apply(self, task_id: UUID | None = None) -> State:
        """Queue the agent operation of self.type with run_agent_operation and wait for it"""
```

### RemediationType Enum

```python
class RemediationType(str, Enum):
    CREATE_INSTANCE = "create_instance"
    DELETE_INSTANCE = "delete_instance"
    UPDATE_INSTANCE = "update_instance"
    UPGRADE_INSTANCE = "upgrade_instance"
    DOWNGRADE_INSTANCE = "downgrade_instance"
```

### Strategy interface

All concrete strategies implement `RemediationStrategy.execute(diff, prefect_manager) -> Remediation | None` (decorated with `@inject` to bind the manager). `Remediator._handle_diff` looks up the strategy for the diff type and calls `execute`. Strategies that don't apply to the given diff return `None`.

### InstanceCreationStrategy

Handles `InstanceCreation` diffs. The CRD flow only needs setup hooks — the operator handles HelmRelease creation and utility resource management — so no "core" HelmRelease hook is resolved here.

1. Gets the driver version from `diff.instance.application_driver_version_id`
2. Gets the application from the driver version
3. Resolves the setup hooks with `resolve_setup_hooks` (`services/driver/hooks.py`): a `HookCall` (action name and function) for the `pre` and the `post` mode, or `None` when the driver version declares no action for that mode. A declared action without a stored `actions_source` raises `ActionSourceMissingError`.
4. Reads the parent deployment's `internal` flag (e.g., for ingress controller deployments)
5. Returns `Remediation(type=CREATE_INSTANCE, instance=…, arguments=CreateInstanceArguments(instance_id, prehook, posthook, internal))`

### InstanceUpdateStrategy

Handles `InstanceUpdate` diffs. Routes version changes to the upgrade path when upgrade hooks are defined:

1. Checks if any diff entry is an `ApplicationVersionChange`
2. If yes, calls `_handle_upgrade()`:
   - Resolves the upgrade hooks of the new driver version with `resolve_upgrade_hooks` (`services/driver/hooks.py`)
   - If the driver version declares no `upgrade`/`core` action: returns `None` and the strategy falls back to `_handle_update()`
   - Otherwise returns `Remediation(type=UPGRADE_INSTANCE, arguments=UpgradeInstanceArguments(instance_id, previous_instance_id, target_version, prehook, corehook, posthook))`. A declared upgrade action without a stored `actions_source` raises `ActionSourceMissingError`, and the strategy does not fall back.
3. If no version change (or upgrade fallback), calls `_handle_update()`:
   - Iterates the diff entries; for any actionable entry (`ApplicationVersionChange`, `ApplicationDriverVersionChange`, or `ContextChange`), returns `Remediation(type=UPDATE_INSTANCE, arguments=UpdateInstanceArguments(instance_id))`. The `update_instance` agent operation only needs the instance — the operator handles HelmRelease and utility resource reconciliation.

Drivers with upgrade hooks get the lifecycle pre → driver core hook → post; drivers without upgrade hooks fall back to a regular update where the CRD spec is updated and the operator reconciles the HelmRelease.

### InstanceDeletionStrategy

Not implemented. `execute` raises `NotImplementedError`.

## Version Change Scenarios

When `update_deployment_version()` is called:

**Same driver version** (new version within same specifier):

- `deployment.application_version` changes
- `deployment.application_driver_version_id` stays the same
- Diff: `ApplicationVersionChange` + `ContextChange`

**Different driver version** (new version requires different driver):

- `deployment.application_version` changes
- `deployment.application_driver_version_id` changes
- Components are recreated from the new driver version
- Diff: `ApplicationVersionChange` + `ApplicationDriverVersionChange` + `ContextChange`

In both cases, `ApplicationVersionChange` is always present when the version changes.

**Same version (no-op):** requesting the deployment's current version applies the same server-side no-op guard as `update_deployment` — the regenerated instance resolves to the current one, `Comparator.compare()` returns no diff, and `update_deployment_version` returns `None` without creating an instance or dispatching a reconcile. The function's return type is `Task | None`.

## Key Files

| File | Purpose |
|------|---------|
| [services/reconciliation/**init**.py](backend/styrmin_backend/services/reconciliation/__init__.py) | `apply_state`, `generate_instance_from_deployment` |
| [services/reconciliation/diffs/comparison.py](backend/styrmin_backend/services/reconciliation/diffs/comparison.py) | `Comparator` - diff computation |
| [services/reconciliation/diffs/diffs.py](backend/styrmin_backend/services/reconciliation/diffs/diffs.py) | Diff types and entry types |
| [services/reconciliation/diffs/serializer.py](backend/styrmin_backend/services/reconciliation/diffs/serializer.py) | `DiffSerializer` - maps DeepDiff paths to typed entries |
| [services/reconciliation/remediation.py](backend/styrmin_backend/services/reconciliation/remediation.py) | Remediation strategies and `Remediator` |
| [services/deployment.py](backend/styrmin_backend/services/deployment.py) | Service functions that call `apply_state` |
