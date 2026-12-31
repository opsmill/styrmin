# Contract: manifest, `styrminctl` and Python SDK

## Manifest

A resource override is set per component under `spec.config.components[]`, with the field names of the stored configuration:

```yaml
apiVersion: styrmin/v1
kind: Deployment
metadata:
  name: infrahub
spec:
  driver: infrahub-enterprise
  environment: production
  config:
    components:
      - name: database
        resources:
          requests:
            cpu: "16"
            memory: 32Gi
          limits:
            memory: 32Gi
      - name: task-worker
        resources:
          limits:
            cpu: 500m
```

`ephemeral_storage` and `ephemeralStorage` are both accepted, one at a time. A component sent without `resources` has no override after the apply.

## `styrminctl deployments apply` and the SDK manifest loader

### Unknown keys under `spec.config`

For each manifest, before any change on the server:

- an unknown key at any depth fails that manifest;
- the failure lists the full path of every unknown key;
- the other manifests of the run are applied;
- the command exits non-zero.

```text
failed infrahub: manifest deploy.yaml: spec.config has unknown keys: spec.config.components[0].resources.limts, spec.config.components[0].scheduling
```

- Accepted as they are: the keys of `extended`, ingress `annotations`, `matchLabels` and parameter values.
- `spec.config.name` and `spec.config.parameters` are refused when the deployment is created, because they are dropped today. An update still accepts them.
- A field written under both of its names fails with `spec.config.env_vars and spec.config.envVars are both set: keep one`.

### `--config` of `create`, `update` and `update-version`

These commands refuse an unknown key under `components[].resources`, before any change on the server, and name its path (FR-017). Other keys of the payload are read as today.

### Warning for an override that is not applied

When the manifest of an existing deployment sets `resources` on a component where the override changes no pod, `apply` succeeds, also when nothing changes, and prints one of these warnings on stderr. A creation refuses an override on a component that is not declared or has no component container.

```text
warning: infrahub: resource override is stored on legacy but not applied: the driver version does not declare legacy
warning: infrahub: resource override is stored on cache but not applied: cache has no component container, or resource injection is off
```

The SDK returns these components in `ApplyOutcome.inapplicable_overrides` with the kind `resources`.

## `styrminctl deployments get`

After the Components table, a Resources table lists the effective resources and the stored overrides that are not applied:

```text
Resources
component    resource  request              limit             note
database     cpu       16 (component)       -
database     memory    256Mi (environment)  32Gi (component)
server       memory    256Mi (environment)  -
legacy       cpu       -                    1 (component)     not applied: not declared by the driver version
```

- `ephemeral_storage` and each `extended` name have their own rows.
- The note gives the reason: resource injection off, no component container, or not declared by the driver version.
- A component without any value set by Styrmin has no row. Its pods use the chart values.
- Against a server of an earlier release, the command prints the rest of the output and a note that it cannot read the resources.

## `styrminctl deployments scale`

The command sends the stored component list again with every `resources` block unchanged (FR-013).

A `styrminctl` or an SDK of an earlier release does not send `resources`, so its `scale` and `apply` remove the stored overrides. Upgrade them before the first override is set (decision 17 of the [spec](../spec.md#decisions-on-points-that-the-prd-did-not-settle)).
