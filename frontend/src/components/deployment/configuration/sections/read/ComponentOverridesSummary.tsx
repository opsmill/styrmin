import type {
  GetDeploymentQuery,
  GetDeploymentResolvedSchedulingQuery,
} from "@/generated/graphql";
import { Badge } from "@/components/ui/badge";
import { replicaPlaceholder } from "@/lib/replicas";
import { listResourceValues, type ResourceValue } from "@/lib/resources";
import { ConfigSummaryCard } from "../../ConfigSummaryCard";

type Deployment = NonNullable<GetDeploymentQuery["deployment"]>;
type DeploymentComponent = Deployment["components"][number];
type ImageOverride = Deployment["componentImageOverrides"][number];
type ContainerOverride = Deployment["componentContainerOverrides"][number];
type ComponentReplicas = Deployment["componentReplicas"][number];
type ComponentResources = Deployment["componentResources"][number];
type ResolvedScheduling = NonNullable<
  GetDeploymentResolvedSchedulingQuery["deployment"]
>["resolvedScheduling"][number];

/** A quantity with the level that sets it, and whether it reaches a pod. */
type ResourceLine = ResourceValue & { source: string; applied: boolean };

interface Props {
  /** Raw `Deployment.config` JSON blob (snake_case). */
  deploymentConfig: Record<string, unknown> | null | undefined;
  /**
   * Raw `Environment.config` JSON blob (snake_case). Accepted for API
   * parity with the other read summaries; components are deployment-only
   * today, so this isn't used to drive behaviour.
   */
  environmentConfig: Record<string, unknown> | null | undefined;
  /**
   * Raw `Cluster.config` JSON blob (snake_case). Accepted for API
   * parity — not used today.
   */
  clusterConfig: Record<string, unknown> | null | undefined;
  components: readonly DeploymentComponent[];
  /** `Deployment.componentImageOverrides` (018): stored, resolved, applied. */
  imageOverrides?: readonly ImageOverride[];
  /** `Deployment.componentContainerOverrides` (022): stored `command`/`args`, applied. */
  containerOverrides?: readonly ContainerOverride[];
  /** `Deployment.componentReplicas` (023): each count, its source and the stored override. */
  replicas?: readonly ComponentReplicas[];
  /** `Deployment.componentResources` (035): the stored resource overrides. */
  componentResources?: readonly ComponentResources[];
  /** `Deployment.resolvedScheduling`: the effective resources of each component. */
  resolvedScheduling?: readonly ResolvedScheduling[];
  /** Why the effective resources cannot be read. */
  resourcesError?: string;
}

interface ComponentOverrideBlock {
  env_vars?: Record<string, unknown> | null;
  /** Container-override slots (014-component-container-overrides). */
  command?: string[] | null;
  args?: string[] | null;
  /** Image override (018-component-image-overrides). */
  image?: string | null;
  /** Replica override (023-per-component-replicas). */
  replicas?: number | null;
  /** Resource override (035-component-resource-overrides). */
  resources?: Record<string, unknown> | null;
  [key: string]: unknown;
}

/**
 * One-line override summary for a component override block. Each scope
 * the block carries is rendered as a small token; the persisted
 * `components` shape carries env vars, the `command`/`args` container
 * overrides (014-component-container-overrides), the image override
 * (018), the replica override (023) and the resource override (035).
 */
function summariseOverride(block: ComponentOverrideBlock): string {
  const parts: string[] = [];
  const envVars = block.env_vars;
  const envVarCount =
    envVars && typeof envVars === "object" && !Array.isArray(envVars)
      ? Object.keys(envVars).length
      : 0;
  if (envVarCount > 0) {
    parts.push(`env_vars: ${envVarCount} key${envVarCount === 1 ? "" : "s"}`);
  }
  if (Array.isArray(block.command) && block.command.length > 0) {
    parts.push("command");
  }
  if (Array.isArray(block.args) && block.args.length > 0) {
    parts.push("args");
  }
  if (typeof block.image === "string" && block.image !== "") {
    parts.push("image");
  }
  if (typeof block.replicas === "number") {
    parts.push("replicas");
  }
  if (listResourceValues(block.resources).length > 0) {
    parts.push("resources");
  }
  if (parts.length === 0) return "override (empty)";
  return parts.join(" · ");
}

function readComponentBlocks(
  deploymentConfig: Record<string, unknown> | null | undefined,
): Record<string, unknown> | null {
  const components = deploymentConfig?.components;
  if (components == null || typeof components !== "object") return null;
  if (Array.isArray(components)) return null;
  // `components` is persisted as a dict keyed by component name.
  return components as Record<string, unknown>;
}

function readComponentBlock(
  deploymentConfig: Record<string, unknown> | null | undefined,
  componentName: string,
): ComponentOverrideBlock | null {
  const components = readComponentBlocks(deploymentConfig);
  if (components == null) return null;
  const block = components[componentName];
  if (block == null || typeof block !== "object" || Array.isArray(block)) {
    return null;
  }
  return block as ComponentOverrideBlock;
}

/**
 * Image override line under a component row: the stored reference, the
 * resolved one when `{{ app.version }}` makes them differ, and an
 * applied / not applied badge from `isApplicable`.
 */
function ImageOverrideLine({ override }: { override: ImageOverride }) {
  const showResolved = override.resolvedReference !== override.reference;
  return (
    <div
      data-testid="component-image-override"
      data-component={override.component}
      data-applicable={override.isApplicable ? "true" : "false"}
      data-reference={override.reference}
      data-resolved-reference={override.resolvedReference}
      className="ml-3.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs"
    >
      <span className="text-muted-foreground">image</span>
      <code
        data-testid="component-image-reference"
        className="break-all font-mono text-foreground"
      >
        {override.reference}
      </code>
      {showResolved && (
        <span className="text-muted-foreground">
          {"→ "}
          <code
            data-testid="component-image-resolved-reference"
            className="break-all font-mono text-foreground"
          >
            {override.resolvedReference}
          </code>
        </span>
      )}
      <AppliedBadge
        applicable={override.isApplicable}
        testId="component-image-applied-badge"
      />
    </div>
  );
}

function AppliedBadge({
  applicable,
  testId,
}: {
  applicable: boolean;
  testId: string;
}) {
  return (
    <Badge
      data-testid={testId}
      variant={applicable ? "success" : "warning"}
      className="px-1.5 py-0 text-[10px]"
    >
      {applicable ? "applied" : "not applied"}
    </Badge>
  );
}

/** The count and its source: `3 (override)`, `2 (driver default)`, `set by the chart`. */
function replicaCountLabel(row: ComponentReplicas): string {
  if (row.isOrphaned) return `${row.override} (override)`;
  if (row.count == null) return replicaPlaceholder(null);
  const source = row.source === "OVERRIDE" ? "override" : "driver default";
  return `${row.count} (${source}${row.singleton ? ", singleton" : ""})`;
}

/**
 * Replicas line under a component row. A stored override gets an applied /
 * not applied badge; a stopped component runs 0 pods whatever the count.
 */
function ReplicasLine({
  row,
  stopped,
}: {
  row: ComponentReplicas;
  stopped: boolean;
}) {
  const showStoredOverride =
    row.override != null && !row.isApplicable && !row.isOrphaned;
  return (
    <div
      data-testid="component-replicas"
      data-component={row.component}
      data-source={row.source}
      data-applicable={row.isApplicable ? "true" : "false"}
      data-stopped={stopped ? "true" : "false"}
      className="ml-3.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs"
    >
      <span className="text-muted-foreground">replicas</span>
      <span data-testid="component-replicas-value" className="text-foreground">
        {replicaCountLabel(row)}
      </span>
      {showStoredOverride && (
        <span className="text-muted-foreground">override {row.override}</span>
      )}
      {row.override != null && (
        <AppliedBadge
          applicable={row.isApplicable}
          testId="component-replicas-applied-badge"
        />
      )}
      {stopped && (
        <span
          data-testid="component-replicas-stopped"
          className="text-muted-foreground"
        >
          stopped: 0 pods
        </span>
      )}
    </div>
  );
}

/**
 * `command` and `args` lines under a component row, each list shown as JSON so
 * `["a b"]` and `["a", "b"]` read differently, with an applied / not applied badge.
 */
function ContainerOverrideLines({ override }: { override: ContainerOverride }) {
  return (
    <>
      {(["command", "args"] as const).map((field) => {
        const values = override[field];
        if (!values || values.length === 0) return null;
        return (
          <div
            key={field}
            data-testid="component-container-override"
            data-component={override.component}
            data-field={field}
            data-applicable={override.isApplicable ? "true" : "false"}
            className="ml-3.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs"
          >
            <span className="text-muted-foreground">{field}</span>
            <code
              data-testid="component-container-override-value"
              className="break-all font-mono text-foreground"
            >
              {JSON.stringify(values)}
            </code>
            <AppliedBadge
              applicable={override.isApplicable}
              testId="component-container-override-applied-badge"
            />
          </div>
        );
      })}
    </>
  );
}

/** The values of a stored override, shown only when they reach no pod. */
function storedResourceLines(
  stored: ComponentResources | undefined,
): ResourceLine[] {
  return listResourceValues(stored?.resources).map((value) => ({
    ...value,
    source: "component",
    applied: false,
  }));
}

/**
 * The effective quantities of a declared component. The server merges an
 * override into them only when the component has a component container, so a
 * stored override without one is listed on its own. With resource injection
 * off, no value reaches a pod.
 */
function declaredResourceLines(
  component: DeploymentComponent,
  effective: ResolvedScheduling | undefined,
  stored: ComponentResources | undefined,
): ResourceLine[] {
  const config = (effective?.config ?? {}) as {
    inject?: { resources?: boolean };
    resources?: unknown;
  };
  const applied = config.inject?.resources !== false;
  const lines = listResourceValues(config.resources).map((value) => {
    const path = value.extended ? `extended.${value.name}` : value.name;
    const source = effective?.provenance[`resources.${value.slot}.${path}`];
    return { ...value, source: String(source ?? "component"), applied };
  });
  return component.container
    ? lines
    : [...lines, ...storedResourceLines(stored)];
}

/** One line per quantity under a component row, with the level that sets it. */
function ResourceValueLines({
  component,
  lines,
}: {
  component: string;
  lines: ResourceLine[];
}) {
  return (
    <>
      {lines.map((line, index) => (
        <div
          // A stored value can repeat the slot and name of an effective one.
          key={index}
          data-testid="component-resource-value"
          data-component={component}
          data-resource={`${line.slot}.${line.name}`}
          data-source={line.source}
          data-applied={line.applied ? "true" : "false"}
          className="ml-3.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs"
        >
          <span className="text-muted-foreground">
            {line.slot}.{line.name}
          </span>
          <code className="break-all font-mono text-foreground">
            {line.quantity}
          </code>
          <span className="text-muted-foreground">{line.source}</span>
          {!line.applied && (
            <AppliedBadge
              applicable={false}
              testId="component-resource-applied-badge"
            />
          )}
        </div>
      ))}
    </>
  );
}

/**
 * Read-only summary for `Component Overrides`.
 *
 * Renders every component declared by the deployment's currently-pinned
 * driver. A component with a per-component block in `deployment.config`
 * lights up the per-row blue dot and gets a one-line scope summary;
 * components without an override block render the dot slot empty plus
 * a muted "no override" label.
 *
 * Components are a deployment-only concept — the cluster/environment
 * layers don't define them — so the dot fires whenever any per-component
 * block exists for that component at the deployment layer. A component
 * with an image, `command` or `args` override gets a line for each, with its
 * value and an applied / not applied badge; every component gets a replicas
 * line with the count and its source, and a line per effective resource value
 * with the level that sets it. An override on a component the driver no longer
 * declares gets its own row.
 */
export function ComponentOverridesSummary({
  deploymentConfig,
  components,
  imageOverrides = [],
  containerOverrides = [],
  replicas = [],
  componentResources = [],
  resolvedScheduling = [],
  resourcesError,
}: Props) {
  const imageByComponent = new Map(
    imageOverrides.map((o) => [o.component, o] as const),
  );
  const containerByComponent = new Map(
    containerOverrides.map((o) => [o.component, o] as const),
  );
  const replicasByComponent = new Map(
    replicas.map((r) => [r.component, r] as const),
  );
  const storedResourcesByComponent = new Map(
    componentResources.map((r) => [r.component, r] as const),
  );
  const schedulingByComponent = new Map(
    resolvedScheduling.map((r) => [r.componentName, r] as const),
  );
  const declared = new Set(components.map((c) => c.name));
  const storedNames = Object.keys(readComponentBlocks(deploymentConfig) ?? {});
  const orphanNames = [
    ...new Set([
      ...storedNames,
      ...imageOverrides.map((o) => o.component),
      ...containerOverrides.map((o) => o.component),
      ...replicas.filter((r) => r.isOrphaned).map((r) => r.component),
      ...componentResources.filter((r) => r.isOrphaned).map((r) => r.component),
    ]),
  ]
    .filter((name) => !declared.has(name))
    .sort();
  return (
    <ConfigSummaryCard title="Component Overrides">
      {resourcesError && (
        <p
          data-testid="component-resources-error"
          className="mb-2 text-xs text-amber-700 dark:text-amber-300"
        >
          Component resources could not be read: {resourcesError}
        </p>
      )}
      {components.length === 0 && orphanNames.length === 0 ? (
        <p className="text-sm italic text-muted-foreground">
          driver declares no components
        </p>
      ) : (
        <ul className="space-y-1.5">
          {components.map((component) => {
            const override = readComponentBlock(
              deploymentConfig,
              component.name,
            );
            const fromDeployment = override !== null;
            const imageOverride = imageByComponent.get(component.name);
            const containerOverride = containerByComponent.get(component.name);
            const replicaRow = replicasByComponent.get(component.name);
            return (
              <li
                key={component.id}
                data-testid="component-override-row"
                data-component={component.name}
                data-from-deployment={fromDeployment ? "true" : "false"}
                className="space-y-1 text-sm"
              >
                <div className="flex items-center gap-2">
                  <span
                    aria-hidden="true"
                    className={
                      fromDeployment
                        ? "h-1.5 w-1.5 shrink-0 rounded-full bg-blue-500"
                        : "h-1.5 w-1.5 shrink-0 rounded-full bg-transparent"
                    }
                  />
                  <span className="font-mono text-xs text-slate-900 dark:text-slate-100">
                    {component.name}
                  </span>
                  <span
                    className={
                      fromDeployment
                        ? "ml-2 truncate text-xs text-foreground"
                        : "ml-2 truncate text-xs italic text-muted-foreground"
                    }
                  >
                    {fromDeployment && override
                      ? summariseOverride(override)
                      : "no override"}
                  </span>
                </div>
                {imageOverride && (
                  <ImageOverrideLine override={imageOverride} />
                )}
                {containerOverride && (
                  <ContainerOverrideLines override={containerOverride} />
                )}
                {replicaRow && (
                  <ReplicasLine row={replicaRow} stopped={!component.enabled} />
                )}
                <ResourceValueLines
                  component={component.name}
                  lines={declaredResourceLines(
                    component,
                    schedulingByComponent.get(component.name),
                    storedResourcesByComponent.get(component.name),
                  )}
                />
              </li>
            );
          })}
          {orphanNames.map((name) => {
            const block = readComponentBlock(deploymentConfig, name);
            const imageOverride = imageByComponent.get(name);
            const containerOverride = containerByComponent.get(name);
            const replicaRow = replicasByComponent.get(name);
            return (
              <li
                key={`orphan-${name}`}
                data-testid="component-override-orphan-row"
                data-component={name}
                className="space-y-1 text-sm"
              >
                <div className="flex items-center gap-2">
                  <span
                    aria-hidden="true"
                    className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500"
                  />
                  <span className="font-mono text-xs text-slate-900 dark:text-slate-100">
                    {name}
                  </span>
                  <span className="ml-2 truncate text-xs italic text-muted-foreground">
                    no longer declared by driver
                    {block ? ` · ${summariseOverride(block)}` : ""}
                  </span>
                </div>
                {imageOverride && (
                  <ImageOverrideLine override={imageOverride} />
                )}
                {containerOverride && (
                  <ContainerOverrideLines override={containerOverride} />
                )}
                {replicaRow?.override != null && (
                  <ReplicasLine row={replicaRow} stopped={false} />
                )}
                <ResourceValueLines
                  component={name}
                  lines={storedResourceLines(
                    storedResourcesByComponent.get(name),
                  )}
                />
              </li>
            );
          })}
        </ul>
      )}
    </ConfigSummaryCard>
  );
}
