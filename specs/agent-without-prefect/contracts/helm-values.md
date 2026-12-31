# Contract: Helm values and agent settings

**Feature**: [spec.md](../spec.md) · **Decisions**: [research.md](../research.md) R2, R6, R7, R12, R13

## `helm/agent`

| Value | Change | Default | Purpose |
| --- | --- | --- | --- |
| `agent.workPool` | removed | — | The Prefect worker is gone. |
| `agent.prefectApiUrl` | removed | — | The agent does not connect to Prefect (FR-001). |
| `agent.styrminApiUrl` | kept | `http://styrmin-server:8000` | |
| `agent.token.existingSecret` | new | `styrmin-secrets` when installed by the `styrmin` chart | Secret holding the agent token. |
| `agent.token.key` | new | `agent-token` | Key in that Secret. Mounted read-only at `/var/run/styrmin/agent-token`, never placed in the environment (research R2). |
| `agent.maxConcurrentOperations` | new | `8` | Limit on top-level operations; child operations are not limited (research R6). Also the Monty pool size. |
| `agent.actions.maxMemoryMb` | new | `64` | Monty memory limit per hook. |
| `agent.actions.maxCpuSeconds` | new | `30` | Monty interpreter-time limit per hook. |
| `agent.actions.timeoutSeconds` | new | `3600` | Wall-clock limit per hook, including waits on primitives. |
| `agent.networkPolicy.enabled` | new | `true` | Egress only to the Styrmin API, DNS and the Kubernetes API (research R7). |
| `templates/roles.yaml` `prefect-worker` binding | removed | — | No chart creates that service account. |

Agent container environment: `STYRMIN_URL_API` and `STYRMIN_AGENT_TOKEN_FILE=/var/run/styrmin/agent-token`. The variables `PREFECT_API_URL` and `STYRMIN_TOKEN` are no longer set.

## `helm/styrmin`

| Value or template | Change | Purpose |
| --- | --- | --- |
| `templates/secrets.yaml` key `agent-token` | new | A random 43-character value on first install, kept on upgrade through `lookup`. With `secrets.existingSecret`, the administrator provides the key. |
| API server env `STYRMIN_AGENT_TOKEN` | new | From the key above. Not given to the task-worker. The server ensures the matching `styrmin-agent` session at startup. |
| `styrmin-agent` subchart values | updated | Removes `prefectApiUrl` and `workPool`, and passes `agent.token.*`. |

Rotation: change the `agent-token` value, then restart the server and the agent. Sessions with the old value are deleted when the server starts.

## Agent request header

Every agent request carries `X-Styrmin-Agent-Protocol: 1`. The server refuses a missing or different value with HTTP 426 and `AGENT_PROTOCOL_MISMATCH` (research R12).
