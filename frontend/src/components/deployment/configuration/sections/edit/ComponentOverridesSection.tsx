// Section components bind to arbitrary dotted sub-paths under
// `UpdateDeploymentInput`; the TanStack Form per-path generic narrowing is
// not usable across the full schema, so `form.Field` children are typed as
// `any` and validated through the section's Zod schema and runtime guards
// inside each input.
/* eslint-disable @typescript-eslint/no-explicit-any */
import { useStore } from "@tanstack/react-form";
import { ChevronDown, X } from "lucide-react";
import { z } from "zod";

import type { ReactFormLike } from "./types";

import type {
  ComponentConfigInput,
  EnvVarInput,
  GetDeploymentQuery,
  UpdateDeploymentInput,
} from "@/generated/graphql";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import type {
  DriverParameterSchema,
  SectionId,
} from "@/lib/configuration-types";
import {
  imageReferenceMessage,
  validateImageReference,
} from "@/lib/image-reference";
import { replicaDefault, replicaParameterFor } from "@/lib/replicas";
import { listResourceValues } from "@/lib/resources";
import { cn } from "@/lib/utils";

import { ChangedFieldFrame } from "../../ChangedFieldFrame";
import { useDrawerDiff } from "../../DrawerDiffContext";
import { ReplicasField } from "../../ReplicasField";
import {
  ComponentResourcesEditor,
  ContainerlessResources,
  StoredResourceValues,
} from "./ComponentResourcesFields";

type Deployment = NonNullable<GetDeploymentQuery["deployment"]>;
type DeploymentComponent = Deployment["components"][number];
type ComponentReplicasRow = Deployment["componentReplicas"][number];
type DriverComponentConfig =
  Deployment["applicationDriverVersion"]["componentConfigs"][number];

// POSIX env-var name regex — mirrors `EnvVarsSection`.
const POSIX_ENV_VAR = /^[A-Za-z_][A-Za-z0-9_]*$/;

/** Inline error for an image override; empty means "no override" and is valid. */
function imageFieldError(value: unknown): string | undefined {
  if (typeof value !== "string" || value === "") return undefined;
  const error = validateImageReference(value);
  return error ? imageReferenceMessage(error.reason) : undefined;
}

/**
 * Zod schema for the per-component override list (`UpdateDeploymentInput.components`).
 *
 * The backend `ComponentConfigInput` accepts a name, an env-var list, the
 * container-override slots `command` / `args` (014-component-container-overrides),
 * an `image` override (018-component-image-overrides), a `replicas` override
 * (023, checked by `DrawerDiffProvider`, not here) and a `resources` override
 * (035, checked by the server when the change is applied).
 *
 * Rules:
 *  - `name` non-empty (driver-declared component name; backend re-validates).
 *  - `envVars[*].name` matches the POSIX env-var regex.
 *  - Per-component env-var names are unique within that block.
 *  - Per-component `name` is unique across the whole list (one block per
 *    component).
 *  - `command` / `args` are optional `string[]`. Deliberately **no** `.min(1)`:
 *    removing every row means "clear the override", which the submit boundary
 *    encodes by omitting the field entirely (omit = clear, never `[]` — see
 *    FR-007 / `componentsFormToInput`). An empty array passing the
 *    schema is fine because it never reaches the wire.
 *  - `image` is an optional image reference checked with the shared grammar
 *    (`lib/image-reference.ts`); empty is valid and submits `image: null`.
 */
export const componentOverridesSchema = z
  .array(
    z.object({
      name: z.string().min(1, "Component name is required"),
      command: z.array(z.string()).optional(),
      args: z.array(z.string()).optional(),
      image: z
        .string()
        .superRefine((value: string, ctx: any) => {
          const message = imageFieldError(value);
          if (message) ctx.addIssue({ code: "custom", message });
        })
        .optional(),
      envVars: z
        .array(
          z.object({
            name: z.string().regex(POSIX_ENV_VAR, {
              message:
                "Must be a valid POSIX env-var name (letters, digits, underscore; cannot start with digit).",
            }),
            value: z.string(),
          }),
        )
        .optional()
        .superRefine((rows: any, ctx: any) => {
          if (!rows) return;
          const seen = new Map<string, number>();
          rows.forEach((row: any, index: number) => {
            const previous = seen.get(row.name);
            if (previous !== undefined) {
              ctx.addIssue({
                code: z.ZodIssueCode.custom,
                message: `Duplicate env var "${row.name}" (also at row ${previous + 1}).`,
                path: [index, "name"],
              });
            } else {
              seen.set(row.name, index);
            }
          });
        }),
    }),
  )
  .superRefine((rows: any, ctx: any) => {
    const seen = new Map<string, number>();
    rows.forEach((row: any, index: number) => {
      const previous = seen.get(row.name);
      if (previous !== undefined) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          message: `Component "${row.name}" already overridden at row ${
            previous + 1
          }.`,
          path: [index, "name"],
        });
      } else {
        seen.set(row.name, index);
      }
    });
  });

function emptyEnvVar(): EnvVarInput {
  return { name: "", value: "" };
}

/**
 * Right-aligned one-line summary for a component-override trigger. Renders a
 * token per non-empty scope (replicas / env vars / command / args / image /
 * resources) so a component with only one of them still reads sensibly. Falls
 * back to "override (empty)" when the block carries no scope yet.
 */
function summariseOverrideRow(
  envVarCount: number,
  commandCount: number,
  argsCount: number,
  hasImage: boolean,
  replicas: number | null | undefined,
  hasResources: boolean,
): string {
  const parts: string[] = [];
  if (replicas != null && !Number.isNaN(replicas)) {
    parts.push(`replicas: ${replicas}`);
  }
  if (envVarCount > 0) {
    parts.push(`${envVarCount} env var${envVarCount === 1 ? "" : "s"}`);
  }
  if (commandCount > 0) {
    parts.push(`command: ${commandCount}`);
  }
  if (argsCount > 0) {
    parts.push(`args: ${argsCount}`);
  }
  if (hasImage) {
    parts.push("image");
  }
  if (hasResources) {
    parts.push("resources");
  }
  return parts.length > 0 ? parts.join(" · ") : "override (empty)";
}

interface Props {
  form: ReactFormLike;
  initial: UpdateDeploymentInput;
  environment: UpdateDeploymentInput;
  anchorId: SectionId;
  /** All components declared by the deployment's currently-pinned driver. */
  components: readonly DeploymentComponent[];
  /** `Deployment.componentReplicas`: singleton flag and where each count comes from. */
  componentReplicas: readonly ComponentReplicasRow[];
  /** The pinned driver version's `componentConfigs`: its declared `replicas`. */
  driverComponentConfigs: readonly DriverComponentConfig[];
  /** The pinned driver version's parameters, to name one that also sets a count. */
  driverParameters?: DriverParameterSchema;
}

interface ComponentOverridesField {
  state: { value: ComponentConfigInput[] | null | undefined };
  pushValue: (value: ComponentConfigInput) => void;
  removeValue: (index: number) => void;
}

/**
 * Lazily create the per-component override block keyed by the stable
 * component name (idempotent: no-op when a block for this component
 * already exists).
 *
 * The chunk decision is explicit: field-array semantics are keyed by name,
 * never positional — the order in the form-state array carries no meaning,
 * and any consumer that depends on it is broken by design.
 */
function ensureComponentBlock(
  field: ComponentOverridesField,
  name: string,
): void {
  const rows = field.state.value ?? [];
  if (rows.some((row) => row?.name === name)) return;
  field.pushValue({ name, envVars: [] });
}

/**
 * Component Overrides section of the edit drawer (FR-013).
 *
 * One Base UI Collapsible per driver-declared component. Inside the body:
 *  - Per-component env-var field array (`ComponentConfigInput.envVars`).
 *  - A "Replicas" field (`ComponentConfigInput.replicas`, 023) on every
 *    component, container or not; read-only `1 (singleton)` on a singleton.
 *  - An "Image" input (`ComponentConfigInput.image`, 018) and the
 *    command/args editors (014).
 *  - CPU and memory request and limit fields
 *    (`ComponentConfigInput.resources`, 035).
 *
 * Components without a component container get no env var editor, no Image
 * input, no Command or Args editor and no resource fields: stored env vars, a
 * stored image, command, args or resources render read-only and removable
 * (FR-006; 018 FR-011; 022 FR-008). A stored replica override above 1 on a
 * singleton component can only be removed (023).
 *
 * Field-array semantics: every read or write into the override list keys
 * on the component `name`. The array index is an implementation detail of
 * TanStack Form's `mode="array"`; it never appears in the diff path (which
 * is `components[<name>].…` — see `config-diff.ts`).
 */
export function ComponentOverridesSection({
  form,
  initial,
  environment,
  anchorId,
  components,
  componentReplicas,
  driverComponentConfigs,
  driverParameters = [],
}: Props) {
  const initialBlocks = (initial.components ?? []) as ComponentConfigInput[];
  const envBlocks = (environment.components ?? []) as ComponentConfigInput[];
  const initialByName = new Map(initialBlocks.map((b) => [b.name, b] as const));
  const envByName = new Map(envBlocks.map((b) => [b.name, b] as const));
  const replicasByName = new Map(
    componentReplicas.map((row) => [row.component, row] as const),
  );
  const declaredReplicasByName = new Map(
    driverComponentConfigs.map((c) => [c.name, c.replicas] as const),
  );

  const changedCount = useDrawerDiff().entries.filter(
    (e) => e.section === anchorId,
  ).length;

  return (
    <section
      data-section={anchorId}
      id={`${anchorId}-anchor`}
      className="scroll-mt-4"
    >
      <div className="mb-3 flex items-center gap-3">
        <h3
          id={`${anchorId}-heading`}
          className="text-sm font-semibold uppercase tracking-wide text-foreground"
        >
          Components
        </h3>
        {changedCount > 0 && (
          <span
            data-testid={`section-changed-chip-${anchorId}`}
            className="inline-flex items-center rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-900 dark:bg-amber-950/40 dark:text-amber-300"
          >
            {changedCount} changed
          </span>
        )}
      </div>

      <form.Field name="components" mode="array">
        {(field: ComponentOverridesField) => {
          const rows: ComponentConfigInput[] = field.state.value ?? [];
          const rowIndexByName = new Map(
            rows.map((row, index) => [row.name, index] as const),
          );

          if (components.length === 0) {
            return (
              <p className="text-xs italic text-muted-foreground">
                The pinned driver declares no components.
              </p>
            );
          }

          return (
            <div className="space-y-3">
              {components.map((component) => {
                const componentName = component.name;
                const overrideIndex = rowIndexByName.get(componentName);
                const overrideRow =
                  overrideIndex !== undefined ? rows[overrideIndex] : undefined;
                const hasOverride = overrideRow !== undefined;
                const envVarCount = overrideRow?.envVars?.length ?? 0;
                const commandCount = overrideRow?.command?.length ?? 0;
                const argsCount = overrideRow?.args?.length ?? 0;
                const hasResources =
                  listResourceValues(overrideRow?.resources).length > 0;
                const summary = summariseOverrideRow(
                  envVarCount,
                  commandCount,
                  argsCount,
                  Boolean(overrideRow?.image),
                  overrideRow?.replicas,
                  hasResources,
                );
                const replicaRow = replicasByName.get(componentName);
                const singleton = replicaRow?.singleton ?? false;
                const notApplied =
                  (!component.container &&
                    (envVarCount > 0 ||
                      commandCount > 0 ||
                      argsCount > 0 ||
                      Boolean(overrideRow?.image) ||
                      hasResources)) ||
                  (singleton && (overrideRow?.replicas ?? 0) > 1);

                return (
                  <Collapsible
                    key={component.id}
                    data-testid="component-override-block"
                    data-component={componentName}
                    className="rounded-md border border-border bg-card"
                  >
                    <CollapsibleTrigger
                      data-testid={`component-override-trigger-${componentName}`}
                      className="group flex w-full items-center justify-between gap-3 px-3 py-2 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <span className="flex items-center gap-2">
                        <ChevronDown
                          aria-hidden="true"
                          className="h-4 w-4 text-muted-foreground transition-transform group-data-[panel-open]:rotate-0 group-data-[panel-closed]:-rotate-90"
                        />
                        <span className="font-mono text-xs text-foreground">
                          {componentName}
                        </span>
                        {hasOverride && (
                          <span
                            data-testid={`component-override-pill-${componentName}`}
                            className="inline-flex items-center rounded-full bg-blue-100 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-blue-800 dark:bg-blue-950/40 dark:text-blue-300"
                          >
                            override
                          </span>
                        )}
                        {notApplied && (
                          <Badge
                            data-testid={`component-override-not-applied-${componentName}`}
                            variant="warning"
                            className="px-1.5 py-0 text-[10px]"
                          >
                            not applied
                          </Badge>
                        )}
                      </span>
                      <span className="text-[11px] text-muted-foreground">
                        {hasOverride ? summary : "no override"}
                      </span>
                    </CollapsibleTrigger>
                    <CollapsibleContent
                      className={cn("border-t border-border px-3 py-3")}
                    >
                      <ComponentOverrideBody
                        form={form}
                        componentName={componentName}
                        hasContainer={Boolean(component.container)}
                        singleton={singleton}
                        driverDefault={replicaDefault(
                          replicaRow,
                          declaredReplicasByName.get(componentName),
                        )}
                        parameterLabel={replicaParameterLabel(
                          componentName,
                          driverParameters,
                        )}
                        field={field}
                        rows={rows}
                        initialBlock={initialByName.get(componentName)}
                        environmentBlock={envByName.get(componentName)}
                      />
                    </CollapsibleContent>
                  </Collapsible>
                );
              })}
              {/* Orphaned override blocks: entries in form state that point
                  at component names no longer declared by the driver. We
                  still render them with a remove affordance so the user
                  can clean them up. */}
              {rows
                .map((row, index) => ({ row, index }))
                .filter(
                  ({ row }) =>
                    !components.some((c) => c.name === row.name) && row.name,
                )
                .map(({ row, index }) => (
                  <div
                    key={`orphan-${row.name}`}
                    className="flex items-center justify-between rounded-md border border-dashed border-amber-400 bg-amber-50 px-3 py-2 dark:border-amber-800 dark:bg-amber-950/30"
                    data-testid="component-override-orphan"
                    data-component={row.name}
                  >
                    <span className="flex min-w-0 flex-wrap items-center gap-2">
                      <span className="font-mono text-xs text-amber-900 dark:text-amber-200">
                        {row.name} (no longer declared by driver)
                      </span>
                      {listResourceValues(row.resources).length > 0 && (
                        <>
                          <StoredResourceValues resources={row.resources} />
                          <Badge
                            variant="warning"
                            className="px-1.5 py-0 text-[10px]"
                          >
                            not applied
                          </Badge>
                        </>
                      )}
                    </span>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`Remove orphaned override ${row.name}`}
                      onClick={() => field.removeValue(index)}
                      data-testid={`component-override-orphan-remove-${row.name}`}
                    >
                      <X className="h-4 w-4" />
                    </Button>
                  </div>
                ))}
            </div>
          );
        }}
      </form.Field>
    </section>
  );
}

interface ComponentOverrideBodyProps {
  form: ReactFormLike;
  componentName: string;
  /** False when the driver declares no component container for this component. */
  hasContainer: boolean;
  /** The driver version fixes this component at 1 replica. */
  singleton: boolean;
  /** Count that applies without a replica override; `null` when the chart sets it. */
  driverDefault: number | null;
  /** Label of a driver parameter that also sets this count. */
  parameterLabel: string | undefined;
  field: ComponentOverridesField;
  rows: ComponentConfigInput[];
  initialBlock: ComponentConfigInput | undefined;
  environmentBlock: ComponentConfigInput | undefined;
}

function ComponentOverrideBody({
  form,
  componentName,
  hasContainer,
  singleton,
  driverDefault,
  parameterLabel,
  field,
  rows,
  initialBlock,
  environmentBlock,
}: ComponentOverrideBodyProps) {
  // Resolve (or lazily create) the override block for this component.
  // The block's index in the form-state array is what the inner
  // `form.Field` paths bind to; the index itself never appears in the
  // diff because `config-diff.ts` keys components by name.
  const existingIndex = rows.findIndex((r) => r?.name === componentName);
  const initialReplicas = initialBlock?.replicas ?? undefined;
  // First child of the body in both branches, so the first digit (which
  // creates the block) keeps the same input mounted and focused.
  const replicas = (
    <ComponentReplicasEditor
      key="replicas"
      form={form}
      field={field}
      componentName={componentName}
      blockIndex={existingIndex}
      block={existingIndex < 0 ? undefined : rows[existingIndex]}
      hasStoredBlock={initialBlock !== undefined}
      initialReplicas={initialReplicas}
      driverDefault={driverDefault}
      singleton={singleton}
      parameterLabel={parameterLabel}
    />
  );

  if (existingIndex < 0) {
    if (!hasContainer) {
      return (
        <div className="space-y-3">
          {replicas}
          <p
            className="text-xs italic text-muted-foreground"
            data-testid={`component-override-no-container-${componentName}`}
          >
            {noContainerText(
              "env var, image, command, args and resource overrides",
            )}
          </p>
        </div>
      );
    }
    return (
      <div className="space-y-3">
        {replicas}
        <p className="text-xs italic text-muted-foreground">
          No override on this component yet.
        </p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid={`component-override-add-${componentName}`}
          onClick={() => ensureComponentBlock(field, componentName)}
        >
          Add override
        </Button>
      </div>
    );
  }

  const blockPath = `components.${existingIndex}` as const;
  const initialEnvVars = initialBlock?.envVars ?? [];
  const envEnvVars = environmentBlock?.envVars ?? [];
  const initialCommand = initialBlock?.command ?? [];
  const envCommand = environmentBlock?.command ?? [];
  const initialArgs = initialBlock?.args ?? [];
  const envArgs = environmentBlock?.args ?? [];
  const initialImage = initialBlock?.image ?? undefined;

  return (
    <div className="space-y-4">
      {replicas}

      <div>
        <Label className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          Environment variables
        </Label>
        <form.Field name={`${blockPath}.envVars`} mode="array">
          {(envField: any) => {
            const envRows: EnvVarInput[] = envField.state.value ?? [];
            if (!hasContainer) {
              return (
                <ContainerlessEnvVars
                  componentName={componentName}
                  envRows={envRows}
                  onRemove={(index) => envField.removeValue(index)}
                />
              );
            }
            return (
              <div className="mt-2 space-y-2">
                {envRows.length === 0 && (
                  <p className="text-xs italic text-muted-foreground">
                    No per-component env-var overrides.
                  </p>
                )}
                {envRows.map((_row, index) => {
                  const base = `${blockPath}.envVars.${index}` as const;
                  return (
                    <div
                      key={`comp-${componentName}-env-${index}`}
                      className="grid grid-cols-[1fr_1fr_auto] items-start gap-2"
                      data-testid="component-env-var-row"
                    >
                      <form.Field name={`${base}.name`}>
                        {(f: any) => (
                          <ChangedFieldFrame
                            name={`${base}.name`}
                            form={form}
                            initial={initialEnvVars[index]?.name}
                            environment={envEnvVars[index]?.name}
                          >
                            <div className="space-y-1">
                              <Label
                                htmlFor={`comp-${componentName}-env-name-${index}`}
                                className="text-[10px] uppercase tracking-wide text-muted-foreground"
                              >
                                Name
                              </Label>
                              <Input
                                id={`comp-${componentName}-env-name-${index}`}
                                data-testid={`comp-env-name-${componentName}-${index}`}
                                value={f.state.value ?? ""}
                                onChange={(e: any) =>
                                  f.handleChange(e.target.value)
                                }
                                onBlur={f.handleBlur}
                                placeholder="LOG_LEVEL"
                                autoComplete="off"
                              />
                              {f.state.meta.errors.length > 0 && (
                                <p className="text-xs text-destructive">
                                  {String(f.state.meta.errors[0])}
                                </p>
                              )}
                            </div>
                          </ChangedFieldFrame>
                        )}
                      </form.Field>
                      <form.Field name={`${base}.value`}>
                        {(f: any) => (
                          <ChangedFieldFrame
                            name={`${base}.value`}
                            form={form}
                            initial={initialEnvVars[index]?.value}
                            environment={envEnvVars[index]?.value}
                          >
                            <div className="space-y-1">
                              <Label
                                htmlFor={`comp-${componentName}-env-value-${index}`}
                                className="text-[10px] uppercase tracking-wide text-muted-foreground"
                              >
                                Value
                              </Label>
                              <Input
                                id={`comp-${componentName}-env-value-${index}`}
                                data-testid={`comp-env-value-${componentName}-${index}`}
                                value={f.state.value ?? ""}
                                onChange={(e: any) =>
                                  f.handleChange(e.target.value)
                                }
                                onBlur={f.handleBlur}
                                placeholder="debug"
                                autoComplete="off"
                              />
                              {f.state.meta.errors.length > 0 && (
                                <p className="text-xs text-destructive">
                                  {String(f.state.meta.errors[0])}
                                </p>
                              )}
                            </div>
                          </ChangedFieldFrame>
                        )}
                      </form.Field>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        aria-label={`Remove env var ${index + 1} on ${componentName}`}
                        onClick={() => envField.removeValue(index)}
                        data-testid={`comp-env-remove-${componentName}-${index}`}
                        className="mt-6"
                      >
                        <X className="h-4 w-4" />
                      </Button>
                    </div>
                  );
                })}
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  data-testid={`comp-env-add-${componentName}`}
                  onClick={() => envField.pushValue(emptyEnvVar())}
                >
                  Add env var
                </Button>
              </div>
            );
          }}
        </form.Field>
      </div>

      {!hasContainer && (
        <form.Field name={`${blockPath}.image`}>
          {(f: any) =>
            f.state.value ? (
              <ContainerlessImage
                componentName={componentName}
                image={String(f.state.value)}
                onRemove={() => f.handleChange(null)}
              />
            ) : null
          }
        </form.Field>
      )}

      {hasContainer && (
        <form.Field
          name={`${blockPath}.image`}
          validators={{
            onChange: ({ value }: { value: unknown }) => imageFieldError(value),
          }}
        >
          {(f: any) => {
            const inputId = `comp-${componentName}-image`;
            const hintId = `${inputId}-hint`;
            const errorId = `${inputId}-error`;
            const error =
              f.state.meta.errors.length > 0
                ? String(f.state.meta.errors[0])
                : null;
            return (
              <ChangedFieldFrame
                name={`${blockPath}.image`}
                form={form}
                initial={initialImage}
                environment={environmentBlock?.image ?? undefined}
              >
                <div
                  className="space-y-1"
                  data-testid={`component-image-editor-${componentName}`}
                >
                  <Label
                    htmlFor={inputId}
                    className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground"
                  >
                    Image
                  </Label>
                  <Input
                    id={inputId}
                    data-testid={`comp-image-${componentName}`}
                    aria-label={`Image for ${componentName}`}
                    aria-describedby={error ? `${errorId} ${hintId}` : hintId}
                    aria-invalid={error ? true : undefined}
                    value={f.state.value ?? ""}
                    onChange={(e: any) =>
                      // Nothing stored: clearing returns to undefined, so typing
                      // then clearing is not a change. Otherwise "" submits null.
                      f.handleChange(
                        e.target.value === "" && initialImage === undefined
                          ? undefined
                          : e.target.value,
                      )
                    }
                    onBlur={f.handleBlur}
                    placeholder="registry.example/acme/app:{{ app.version }}"
                    autoComplete="off"
                    spellCheck={false}
                  />
                  {error && (
                    <p
                      id={errorId}
                      data-testid={`comp-image-error-${componentName}`}
                      className="text-xs text-destructive"
                    >
                      {error}
                    </p>
                  )}
                  <p
                    id={hintId}
                    data-testid={`comp-image-hint-${componentName}`}
                    className="text-xs text-muted-foreground"
                  >
                    Use <code className="font-mono">{"{{ app.version }}"}</code>{" "}
                    to follow the application version; a literal tag pins the
                    image.
                  </p>
                </div>
              </ChangedFieldFrame>
            );
          }}
        </form.Field>
      )}

      {!hasContainer &&
        (["command", "args"] as const).map((listField) => (
          <form.Field key={listField} name={`${blockPath}.${listField}`}>
            {(f: any) =>
              Array.isArray(f.state.value) && f.state.value.length > 0 ? (
                <ContainerlessContainerOverride
                  componentName={componentName}
                  field={listField}
                  values={f.state.value as string[]}
                  onRemove={() => f.handleChange([])}
                />
              ) : null
            }
          </form.Field>
        ))}

      {hasContainer && (
        <div
          role="group"
          aria-labelledby={`comp-${componentName}-command-label`}
          aria-describedby={`comp-${componentName}-command-hint`}
          data-testid={`component-command-editor-${componentName}`}
        >
          <Label
            id={`comp-${componentName}-command-label`}
            className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground"
          >
            Command
          </Label>
          <p
            id={`comp-${componentName}-command-hint`}
            className="text-xs text-muted-foreground"
          >
            Replaces the whole <code className="font-mono">command</code> list
            of the container, its entrypoint. Enter one list element per row.
          </p>
          <form.Field name={`${blockPath}.command`} mode="array">
            {(commandField: any) => {
              const commandRows: string[] = commandField.state.value ?? [];
              return (
                <div className="mt-2 space-y-2">
                  {commandRows.length === 0 && (
                    <p
                      className="text-xs italic text-muted-foreground"
                      data-testid={`comp-command-empty-${componentName}`}
                    >
                      No command override: the container keeps the command the
                      chart renders.
                    </p>
                  )}
                  {commandRows.map((_row, index) => {
                    const itemPath = `${blockPath}.command.${index}` as const;
                    return (
                      <div
                        key={`comp-${componentName}-command-${index}`}
                        className="grid grid-cols-[1fr_auto] items-start gap-2"
                      >
                        <form.Field name={itemPath}>
                          {(f: any) => (
                            <ChangedFieldFrame
                              name={itemPath}
                              form={form}
                              initial={initialCommand[index]}
                              environment={envCommand[index]}
                            >
                              <div className="space-y-1">
                                <Input
                                  data-testid={`comp-command-${componentName}-${index}`}
                                  aria-label={`Command element ${index + 1} for ${componentName}`}
                                  value={f.state.value ?? ""}
                                  onChange={(e: any) =>
                                    f.handleChange(e.target.value)
                                  }
                                  onBlur={f.handleBlur}
                                  placeholder="/bin/sh"
                                  autoComplete="off"
                                  spellCheck={false}
                                />
                                {(f.state.value ?? "") === "" && (
                                  <p
                                    className="text-xs text-amber-700 dark:text-amber-400"
                                    data-testid={`comp-command-empty-warning-${componentName}-${index}`}
                                  >
                                    This element is empty. The container
                                    receives it as an empty string.
                                  </p>
                                )}
                              </div>
                            </ChangedFieldFrame>
                          )}
                        </form.Field>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          aria-label={`Remove command argument ${index + 1} on ${componentName}`}
                          onClick={() => commandField.removeValue(index)}
                          data-testid={`comp-command-remove-${componentName}-${index}`}
                        >
                          <X className="h-4 w-4" />
                        </Button>
                      </div>
                    );
                  })}
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    data-testid={`comp-command-add-${componentName}`}
                    onClick={() => commandField.pushValue("")}
                  >
                    Add command argument
                  </Button>
                </div>
              );
            }}
          </form.Field>
        </div>
      )}

      {hasContainer && (
        <div
          role="group"
          aria-labelledby={`comp-${componentName}-args-label`}
          aria-describedby={`comp-${componentName}-args-hint`}
          data-testid={`component-args-editor-${componentName}`}
        >
          <Label
            id={`comp-${componentName}-args-label`}
            className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground"
          >
            Args
          </Label>
          <p
            id={`comp-${componentName}-args-hint`}
            className="text-xs text-muted-foreground"
          >
            Replaces the whole <code className="font-mono">args</code> list of
            the container. Enter one list element per row.
          </p>
          <form.Field name={`${blockPath}.args`} mode="array">
            {(argsField: any) => {
              const argsRows: string[] = argsField.state.value ?? [];
              return (
                <div className="mt-2 space-y-2">
                  {argsRows.length === 0 && (
                    <p
                      className="text-xs italic text-muted-foreground"
                      data-testid={`comp-args-empty-${componentName}`}
                    >
                      No args override: the container keeps the args the chart
                      renders.
                    </p>
                  )}
                  {argsRows.map((_row, index) => {
                    const itemPath = `${blockPath}.args.${index}` as const;
                    return (
                      <div
                        key={`comp-${componentName}-args-${index}`}
                        className="grid grid-cols-[1fr_auto] items-start gap-2"
                      >
                        <form.Field name={itemPath}>
                          {(f: any) => (
                            <ChangedFieldFrame
                              name={itemPath}
                              form={form}
                              initial={initialArgs[index]}
                              environment={envArgs[index]}
                            >
                              <Input
                                data-testid={`comp-args-${componentName}-${index}`}
                                aria-label={`Args element ${index + 1} for ${componentName}`}
                                spellCheck={false}
                                value={f.state.value ?? ""}
                                onChange={(e: any) =>
                                  f.handleChange(e.target.value)
                                }
                                onBlur={f.handleBlur}
                                placeholder="--verbose"
                                autoComplete="off"
                              />
                            </ChangedFieldFrame>
                          )}
                        </form.Field>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          aria-label={`Remove args entry ${index + 1} on ${componentName}`}
                          onClick={() => argsField.removeValue(index)}
                          data-testid={`comp-args-remove-${componentName}-${index}`}
                        >
                          <X className="h-4 w-4" />
                        </Button>
                      </div>
                    );
                  })}
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    data-testid={`comp-args-add-${componentName}`}
                    onClick={() => argsField.pushValue("")}
                  >
                    Add args entry
                  </Button>
                </div>
              );
            }}
          </form.Field>
        </div>
      )}

      {hasContainer ? (
        <ComponentResourcesEditor
          form={form}
          componentName={componentName}
          path={`${blockPath}.resources`}
          initial={initialBlock?.resources}
        />
      ) : (
        <form.Field name={`${blockPath}.resources`}>
          {(f: any) =>
            listResourceValues(f.state.value).length > 0 ? (
              <ContainerlessResources
                componentName={componentName}
                resources={f.state.value}
                note={noContainerText("the resource override")}
                onRemove={() => f.handleChange(undefined)}
              />
            ) : null
          }
        </form.Field>
      )}

      <div className="flex justify-end">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-testid={`component-override-remove-${componentName}`}
          onClick={() => field.removeValue(existingIndex)}
        >
          Remove override
        </Button>
      </div>
    </div>
  );
}

interface ComponentReplicasEditorProps {
  form: ReactFormLike;
  field: ComponentOverridesField;
  componentName: string;
  /** Index of the component's override block; -1 while it has none. */
  blockIndex: number;
  /** The component's override block in the form; `undefined` while it has none. */
  block: ComponentConfigInput | undefined;
  /** A block for this component was stored when the drawer opened. */
  hasStoredBlock: boolean;
  /** Count stored when the drawer opened; `undefined` when none is stored. */
  initialReplicas: number | undefined;
  driverDefault: number | null;
  singleton: boolean;
  parameterLabel: string | undefined;
}

/**
 * Replicas field of one component (023). The same element renders with and
 * without an override block: a count on a component without a block creates
 * a block holding only `replicas`.
 */
function ComponentReplicasEditor({
  form,
  field,
  componentName,
  blockIndex,
  block,
  hasStoredBlock,
  initialReplicas,
  driverDefault,
  singleton,
  parameterLabel,
}: ComponentReplicasEditorProps) {
  // Index -1 resolves to no value, so a missing block reads as no override.
  const path = `components.${blockIndex}.replicas`;
  const value = useStore(form.store, (state) =>
    blockIndex < 0
      ? undefined
      : (state as { values: UpdateDeploymentInput }).values.components?.[
          blockIndex
        ]?.replicas,
  );

  const setReplicas = (next: number | null | undefined) => {
    if (blockIndex < 0) {
      if (next != null)
        field.pushValue({ name: componentName, replicas: next });
    } else if (next == null && !hasStoredBlock && holdsOnlyReplicas(block)) {
      // The count created this block: clearing it leaves no override at all.
      field.removeValue(blockIndex);
    } else {
      form.setFieldValue(path, next);
    }
  };

  return (
    <div className="space-y-2">
      {/* Replica overrides have no environment scope. */}
      <ChangedFieldFrame
        name={path}
        form={form}
        initial={blockIndex < 0 ? undefined : initialReplicas}
        environment={null}
      >
        <ReplicasField
          componentName={componentName}
          value={value}
          onChange={(next) =>
            // Nothing stored: clearing returns to undefined, so typing then
            // clearing is not a change. Otherwise clearing submits null.
            setReplicas(
              next ?? (initialReplicas === undefined ? undefined : null),
            )
          }
          driverDefault={driverDefault}
          singleton={singleton}
          parameterLabel={parameterLabel}
        />
      </ChangedFieldFrame>
      {singleton && typeof value === "number" && value > 1 && (
        <SingletonReplicaOverride
          componentName={componentName}
          replicas={value}
          onRemove={() => setReplicas(null)}
        />
      )}
    </div>
  );
}

function replicaParameterLabel(
  componentName: string,
  parameters: DriverParameterSchema,
): string | undefined {
  const parameter = replicaParameterFor(componentName, parameters);
  return parameter ? parameter.label || parameter.name : undefined;
}

/** The block sets no override other than `replicas`. */
function holdsOnlyReplicas(block: ComponentConfigInput | undefined): boolean {
  return (
    !block?.envVars?.length &&
    !block?.command?.length &&
    !block?.args?.length &&
    !block?.image &&
    listResourceValues(block?.resources).length === 0
  );
}

/** The "not applied" explanation shared by the containerless env var, image, command, args and resource areas. */
function noContainerText(subject: string): string {
  return `The driver declares no container for this component, so ${subject} can't be applied to it.`;
}

interface SingletonReplicaOverrideProps {
  componentName: string;
  replicas: number;
  onRemove: () => void;
}

/**
 * Stored replica override above 1 on a singleton component. The backend
 * rejects resubmitting it, so it can only be removed (sets `replicas: null`).
 */
function SingletonReplicaOverride({
  componentName,
  replicas,
  onRemove,
}: SingletonReplicaOverrideProps) {
  return (
    <div className="space-y-1">
      <div
        className="flex items-center justify-between gap-2 rounded-md border border-dashed border-amber-400 bg-amber-50 px-3 py-2 dark:border-amber-800 dark:bg-amber-950/30"
        data-testid={`comp-replicas-readonly-${componentName}`}
      >
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-xs text-amber-900 dark:text-amber-200">
            Stored override: <code className="font-mono">{replicas}</code>
          </span>
          <Badge
            data-testid={`comp-replicas-not-applied-${componentName}`}
            variant="warning"
            className="px-1.5 py-0 text-[10px]"
          >
            not applied
          </Badge>
        </span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={`Remove replica override for ${componentName}`}
          onClick={onRemove}
          data-testid={`comp-replicas-remove-${componentName}`}
        >
          <X className="h-4 w-4" />
        </Button>
      </div>
      <p
        className="text-xs italic text-muted-foreground"
        data-testid={`comp-replicas-singleton-note-${componentName}`}
      >
        The driver marks this component as a singleton, so the stored override
        of {replicas} can&apos;t be applied. It can only be removed.
      </p>
    </div>
  );
}

interface ContainerlessImageProps {
  componentName: string;
  image: string;
  onRemove: () => void;
}

/**
 * Stored image override on a component without a component container. The
 * backend rejects setting or changing it there, so it can only be removed.
 */
function ContainerlessImage({
  componentName,
  image,
  onRemove,
}: ContainerlessImageProps) {
  return (
    <div className="space-y-1">
      <Label className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        Image
      </Label>
      <div
        className="flex items-center justify-between gap-2 rounded-md border border-dashed border-amber-400 bg-amber-50 px-3 py-2 dark:border-amber-800 dark:bg-amber-950/30"
        data-testid={`comp-image-readonly-${componentName}`}
      >
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <code className="break-all font-mono text-xs text-amber-900 dark:text-amber-200">
            {image}
          </code>
          <Badge
            data-testid={`comp-image-not-applied-${componentName}`}
            variant="warning"
            className="px-1.5 py-0 text-[10px]"
          >
            not applied
          </Badge>
        </span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={`Remove image override for ${componentName}`}
          onClick={onRemove}
          data-testid={`comp-image-remove-${componentName}`}
        >
          <X className="h-4 w-4" />
        </Button>
      </div>
      <p
        className="text-xs italic text-muted-foreground"
        data-testid={`comp-image-no-container-${componentName}`}
      >
        {noContainerText("the image override")} It can only be removed.
      </p>
    </div>
  );
}

interface ContainerlessContainerOverrideProps {
  componentName: string;
  field: "command" | "args";
  values: readonly string[];
  onRemove: () => void;
}

/**
 * Stored `command` or `args` override on a component without a component
 * container. The backend rejects setting or changing it there, so it can only
 * be removed; Remove sets `[]`, which the submit boundary omits (clear).
 */
function ContainerlessContainerOverride({
  componentName,
  field,
  values,
  onRemove,
}: ContainerlessContainerOverrideProps) {
  return (
    <div className="space-y-1">
      <Label className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        {field === "command" ? "Command" : "Args"}
      </Label>
      <div
        className="flex items-center justify-between gap-2 rounded-md border border-dashed border-amber-400 bg-amber-50 px-3 py-2 dark:border-amber-800 dark:bg-amber-950/30"
        data-testid={`comp-${field}-readonly-${componentName}`}
      >
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <code
            data-testid={`comp-${field}-readonly-value-${componentName}`}
            className="break-all font-mono text-xs text-amber-900 dark:text-amber-200"
          >
            {JSON.stringify(values)}
          </code>
          <Badge
            data-testid={`comp-${field}-not-applied-${componentName}`}
            variant="warning"
            className="px-1.5 py-0 text-[10px]"
          >
            not applied
          </Badge>
        </span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={`Remove ${field} override for ${componentName}`}
          onClick={onRemove}
          data-testid={`comp-${field}-remove-${componentName}`}
        >
          <X className="h-4 w-4" />
        </Button>
      </div>
      <p
        className="text-xs italic text-muted-foreground"
        data-testid={`comp-${field}-no-container-${componentName}`}
      >
        {noContainerText(`the ${field} override`)} It can only be removed.
      </p>
    </div>
  );
}

interface ContainerlessEnvVarsProps {
  componentName: string;
  envRows: EnvVarInput[];
  onRemove: (index: number) => void;
}

/**
 * Env var area for a component without a component container. The backend
 * rejects new or changed values there, so stored rows are read-only and can
 * only be removed (same treatment as orphaned override blocks).
 */
function ContainerlessEnvVars({
  componentName,
  envRows,
  onRemove,
}: ContainerlessEnvVarsProps) {
  return (
    <div className="mt-2 space-y-2">
      <p
        className="text-xs italic text-muted-foreground"
        data-testid={`comp-env-no-container-${componentName}`}
      >
        {noContainerText("env vars")}
        {envRows.length > 0 && " Stored values can only be removed."}
      </p>
      {envRows.map((row, index) => (
        <div
          key={`comp-${componentName}-env-readonly-${index}`}
          className="flex items-center justify-between gap-2 rounded-md border border-dashed border-amber-400 bg-amber-50 px-3 py-2 dark:border-amber-800 dark:bg-amber-950/30"
          data-testid="component-env-var-readonly-row"
        >
          <span className="break-all font-mono text-xs text-amber-900 dark:text-amber-200">
            {row.name}={row.value}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-label={`Remove env var ${row.name} on ${componentName}`}
            onClick={() => onRemove(index)}
            data-testid={`comp-env-remove-${componentName}-${index}`}
          >
            <X className="h-4 w-4" />
          </Button>
        </div>
      ))}
    </div>
  );
}
