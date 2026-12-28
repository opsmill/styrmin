# Backend Dead Code Analysis

## Summary

This document tracks dead, unused, and deprecated code in the backend. Items are resolved as they get cleaned up.

## Remaining Items

### 1. Repository FIXME Comments — Domain Model Refactoring

Four files contain FIXME comments indicating incomplete domain model refactoring for ApplicationDriver:

| File | Line | Comment |
|------|------|---------|
| `repository/application_driver.py` | 16 | `# FIXME: Update repository for ApplicationDriver to support domain models` |
| `repository/application_driver_version.py` | 30 | `# FIXME: Update repository for ApplicationDriverVersion to support domain models` |
| `domain/models.py` | 13 | `# FIXME: Add domain model for application driver and application driver version` |
| `api/definitions/application_driver/model.py` | 88 | `# FIXME: Support domain models serialization instead` |

**Action:** Either complete the domain model refactoring or update comments to reflect current architecture.

### 2. `domain/payloads.py` — Obsolete Docstring

**Location:** `domain/payloads.py:1`

```python
"""Obsolete payloads models. To be removed when extracted properly."""
```

The module is actively used by `services/instances.py` and `services/applications.py`. The docstring is misleading.

**Action:** Update the docstring to reflect current usage.

### 3. `styrmin_backend/__init__.py` — Commented Version

**Location:** `styrmin_backend/__init__.py:6`

```python
# __version__ = importlib.metadata.version("styrmin-backend")
```

**Action:** Minor — remove if hardcoded version is intentional.

### 4. Driver-action code left without callers

<!-- Extracted from specs/agent-without-prefect on 2026-12-21 -->

The agent runs driver actions from the `actions.py` text stored with the driver version, so the code that registered actions with the workflow engine and checked local driver files at run time is gone. These definitions remain and nothing outside their own module calls them:

| Definition | Location |
|------------|----------|
| `action_directory_of` | `services/driver/labels.py` |
| `driver_directory_digest` | `services/driver/driver_directory.py` |

The `image` field of an action (`ActionDefinition.image`, column `action.image`) is still read and stored at load time, and no code uses it.

**Action:** Delete the definitions, and decide whether to remove the `image` field from the driver format.

### 5. Definitions left without callers by the replacement of Prefect

| Definition | Location | Why it stays |
|------------|----------|--------------|
| `task.prefect_flow_run_id`, `backupschedule.prefect_deployment_id` | `db/models.py` | A revision only adds database objects, because the server of the previous release keeps answering while the new one starts |
| The `styrmin-actions` service account and `services/auth/action_token.py` | `services/auth/` | No process of Styrmin uses the account any more. Its removal changes the API and is a separate change |
| The `recordStep` mutation and the `startedByStepId` arguments | `api/schema/mutation.py` | Only `styrmin-actions` can use them |

**Action:** In the release after the one that replaced Prefect, add an Alembic revision that drops the two columns, and decide whether to remove the account, the mutation and the arguments.

## Resolved Items

The following items from the original analysis have been cleaned up:

- `workflows/initialization.py` — deleted
- `agent/tasks/shared.py` commented functions — removed
- `services/instances.py` commented functions — removed
- `api/schema/mutation.py` commented upgrade mutation — removed
- `ApplicationInstantiationInProgress` / `ApplicationInstantiationFailed` response types — removed
- `InstantiateApplicationResponse` union — removed
- `UpgradeApplicationInstanceResponse` types — removed
- `context/models/contexts.py` commented ingress property — removed
- `create_helm_release`, `update_helm_release`, `apply_utility_resources`, `install_utility`, `update_utility` and the rendering tasks (`agent/tasks/application.py`, `core.py`, `extra.py`, `shared.py`) — deleted with the agent without Prefect
- `validate_kubernetes_connectivity` (`workflows/connectivity.py`) — deleted
- The legacy `create_instance`, `update_instance` and `upgrade_instance` flows and the CRD flows `create_instance_crd`, `update_instance_crd`, `upgrade_instance_crd`, `run_job_command` — replaced by agent operation handlers in `agent/handlers/`
- `register_user_action`, `get_user_action_deployment_id`, `user_action_clones_with_credentials`, `register_token` (`workflows/manager.py`), `workflows/local_driver.py`, `ensure_action_registrations`, `ActionsWorkflowBuilder` and `GitSourceWorkflowDefinition` — deleted; driver actions are no longer Prefect deployments
- `action_job_variables`, `run_deployment_or_fail`, `run_driver_action_or_fail`, `_first_error_log` (`agent/tasks/utils.py`) — deleted; the redaction of agent-written text is `agent/redaction.py::redact`
- `workflows/manager.py` (`PrefectManager`), `workflows/catalogue.py`, `workflows/models.py`, `services/workflow/`, `services/agent_operations/dispatch.py`, `services/agent_operations/recovery.py` and the `callback` mutation — deleted with the replacement of Prefect by Stafett ([ADR-097](../../adr/0097-stafett-replaces-prefect.md))
