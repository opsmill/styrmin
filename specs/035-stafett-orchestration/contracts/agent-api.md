# Contract between the server and the agent

## Work

The agent uses the worker API of Stafett at `<server>/stafett/worker/v1`, with the token of `styrmin-agent`.

| Permission | Value |
|---|---|
| Name of the worker identity | `styrmin-agent` |
| Queues | `agent-v2` |
| Tasks that it executes | `create_instance`, `update_instance`, `upgrade_instance`, `run_job_command`, `sync_bsl`, `velero_backup`, `velero_restore` |
| Other tasks that it starts | `run_hook_primitive` |
| Events that it publishes | none |

The user API of Stafett (`/stafett/api/v1`) refuses each request.

## GraphQL

Each operation takes `runId` and `attempt`. The server refuses it with `AGENT_LEASE_INVALID` when the agent does not hold that attempt.

| Operation | Purpose |
|---|---|
| `agentOperationInput` | Instance contexts, `actions.py` and Velero bodies |
| `agentOperationCredentials` | Keys of a storage location, environment values of a job |
| `recordAgentOperationStep` | Steps of the task, backup or restore of the run |
| `agentDeployments`, `reportPodStatuses`, `reportDeploymentStatuses` | Status reports, no change |

Removed from pull request 661: `claimAgentOperations`, `renewAgentOperationLease`, `completeAgentOperation`, `recordAgentOperationCheckpoint`, `observeAgentOperation`, `startAgentChildTask`, `agentTask`. Removed from Styrmin: `callback`.

## Error codes of agent work

| Code | Cause |
|---|---|
| `AGENT_LOST` | The agent stopped during work that cannot be repeated |
| `AGENT_UNAVAILABLE` | No agent took the work in 10 minutes |
| `RECOVERY_AMBIGUOUS` | The cluster state after a restart matches no recorded stage |
| `HANDLER_ERROR` and the codes of `ServiceError` classes | The work failed |
