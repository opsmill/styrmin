# Contract: configuration and chart values

## Setting

| Name | `STYRMIN_DB_MIGRATE_ON_START` |
| --- | --- |
| Settings field | `DatabaseSettings.db_migrate_on_start` |
| Type | Boolean (Pydantic parsing: `true`, `false`, `1`, `0`, `yes`, `no`, case-insensitive) |
| Default | `true` |
| Read by | The server start and `styrmin server start` only |
| Ignored by | `styrmin db migrate`, `styrmin db init`, the task worker, the agent |
| When `true` | The server applies the pending revisions at start ([server-start.md](server-start.md)) |
| When `false` | The server applies nothing, starts only on a database at the latest revision or at a revision unknown to the code, and otherwise exits with a message that names `styrmin db migrate` |

## Chart values (`helm/styrmin/values.yaml`)

### `styrmin.database.migrateOnStart`

| Default | `true` |
| --- | --- |
| Rendered as | `STYRMIN_DB_MIGRATE_ON_START` in the Styrmin ConfigMap (`templates/configmap.yaml`), quoted, next to `STYRMIN_DB_TYPE` |
| Effect | As the setting above |

### `startupProbe`

Default:

```yaml
# Startup probe for styrmin-server. The server answers /health only after it has applied the
# pending database revisions. Kubernetes runs the liveness and readiness probes only after this
# probe succeeds, so the default gives the start periodSeconds × failureThreshold = 600 seconds.
startupProbe:
  httpGet:
    path: /health
    port: http
  periodSeconds: 10
  timeoutSeconds: 5
  failureThreshold: 60
```

| Rendered on | The `styrmin-server` container of `templates/styrmin-server/deployment.yaml`, next to `livenessProbe` and `readinessProbe` |
| --- | --- |
| When the value is `null` (`startupProbe: null` in a values file, or `--set startupProbe=null`) | No startup probe is rendered |
| When the value is `{}` | The default probe is still rendered: Helm merges an empty map with the chart's default map (checked with `helm template` v4.3.0 on 2026-12-16) |
| Custom values | Rendered as given (`toYaml`) |

`livenessProbe` and `readinessProbe` keep their values.

The chart ships no resource limits (AGENTS.md "Never Do"); this change adds none.
