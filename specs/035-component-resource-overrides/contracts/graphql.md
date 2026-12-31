# Contract: GraphQL changes for resource overrides

Current schema: [schema.graphql](../../../schema.graphql). All changes add fields or types. Rules and error details: [data model](../data-model.md).

## Write a resource override

```graphql
input ComponentConfigInput {
  # name, envVars, command, args, image and replicas are unchanged

  """
  Requests and limits of the component container, scoped to this deployment. A key left out
  keeps the value of the application driver default, the deployment, the environment or the
  chart. Omitting it or `null` clears the override. Adding or changing it on a component that
  the driver version does not declare raises UNKNOWN_COMPONENT_RESOURCE_OVERRIDE, and on a
  component without a component container raises COMPONENT_CONTAINER_NOT_DECLARED.
  """
  resources: ResourceRequirementsInput = null
}
```

`ResourceRequirementsInput` and `ResourceSpecInput` exist today. The field applies to `deploy`, `updateDeployment` and `updateDeploymentVersion`.

`updateDeployment` replaces the whole component list, as for the other component settings. A client that sends components must send each stored override again.

Example:

```graphql
mutation {
  updateDeployment(
    deploymentId: "<deployment-id>"
    input: {
      components: [
        { name: "database", resources: { requests: { cpu: "16" }, limits: { memory: "32Gi" } } }
        { name: "task-worker", resources: { limits: { cpu: "500m" } } }
      ]
    }
  ) { id status }
}
```

## Read the stored overrides

```graphql
type Deployment {
  """One row for each stored resource override, sorted by component name."""
  componentResources: [ComponentResources!]!
}

type ComponentResources {
  component: String!
  """The stored requests and limits."""
  resources: ResourceRequirements!
  """The driver version of the deployment does not declare this component."""
  isOrphaned: Boolean!
  """False when the override changes no pod: orphaned, no component container, or resource injection off."""
  isApplicable: Boolean!
}

type ResourceRequirements {
  requests: ResourceSpec
  limits: ResourceSpec
}

type ResourceSpec {
  cpu: String
  memory: String
  ephemeralStorage: String
  extended: JSON!
}
```

## Read the effective resources

`Deployment.resolvedScheduling` keeps its type. Its content changes for a component with a resource override and a component container:

- `config.resources` holds the effective values, the override included;
- `provenance` reports `component` for each key that the override or the application driver default sets.

```json
{
  "componentName": "database",
  "config": {
    "resources": {
      "requests": { "cpu": "16", "memory": "256Mi", "extended": {} },
      "limits": { "memory": "32Gi", "extended": {} }
    }
  },
  "provenance": {
    "resources.requests.cpu": "component",
    "resources.requests.memory": "environment",
    "resources.limits.memory": "component"
  }
}
```

When `config.inject.resources` is `false`, the values are listed and are applied to no pod.

## Errors of the writes

| `extensions.code` | Returned by |
|---|---|
| `UNKNOWN_COMPONENT_RESOURCE_OVERRIDE` | `deploy`, `updateDeployment`, `updateDeploymentVersion` |
| `COMPONENT_CONTAINER_NOT_DECLARED` | the same three |
| `INVALID_RESOURCE_QUANTITY` | the same three, `createEnvironment`, `updateEnvironment`, `cloneEnvironment` |
| `RESOURCE_REQUEST_EXCEEDS_LIMIT` | the same six |

A refused write saves nothing and starts no reconciliation.

## Propagation tests

Constitution §V requires a functional test from GraphQL to the database for each new input and field:

- `ComponentConfigInput.resources` on `deploy`, `updateDeployment` and `updateDeploymentVersion`;
- `Deployment.componentResources`, with an orphaned and a not applicable row;
- `Deployment.resolvedScheduling` with an override;
- the refusals of `updateEnvironment` and `cloneEnvironment`.
