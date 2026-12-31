// `form.Field` children are typed as `any`, as in `ComponentOverridesSection`.
/* eslint-disable @typescript-eslint/no-explicit-any */
import { X } from "lucide-react";

import type { ResourceRequirementsInput } from "@/generated/graphql";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { listResourceValues, setResourceValue } from "@/lib/resources";

import { ChangedFieldFrame } from "../../ChangedFieldFrame";
import type { ReactFormLike } from "./types";

const FIELDS = [
  { slot: "requests", key: "cpu", label: "CPU request", example: "500m" },
  { slot: "limits", key: "cpu", label: "CPU limit", example: "1" },
  {
    slot: "requests",
    key: "memory",
    label: "Memory request",
    example: "256Mi",
  },
  { slot: "limits", key: "memory", label: "Memory limit", example: "1Gi" },
] as const;

const TITLE_CLASS =
  "text-[11px] font-semibold uppercase tracking-wide text-muted-foreground";

interface ComponentResourcesEditorProps {
  form: ReactFormLike;
  componentName: string;
  /** Field path of the component's `resources`. */
  path: string;
  /** The override stored when the drawer opened. */
  initial: ResourceRequirementsInput | null | undefined;
}

/**
 * CPU and memory fields of one component override (035). The other resources of
 * a stored override are not edited here and are kept.
 */
export function ComponentResourcesEditor({
  form,
  componentName,
  path,
  initial,
}: ComponentResourcesEditorProps) {
  return (
    <form.Field name={path}>
      {(f: any) => {
        const resources = f.state.value as
          | ResourceRequirementsInput
          | null
          | undefined;
        return (
          <div
            className="space-y-2"
            data-testid={`component-resources-editor-${componentName}`}
          >
            <Label className={TITLE_CLASS}>Resources</Label>
            <div className="grid grid-cols-2 gap-2">
              {FIELDS.map(({ slot, key, label, example }) => {
                const inputId = `comp-resources-${componentName}-${slot}-${key}`;
                const initialValue = initial?.[slot]?.[key] ?? undefined;
                return (
                  <ChangedFieldFrame
                    key={inputId}
                    name={`${path}.${slot}.${key}`}
                    form={form}
                    initial={initialValue}
                    environment={null}
                  >
                    <div className="space-y-1">
                      <Label htmlFor={inputId} className="text-xs">
                        {label}
                      </Label>
                      <Input
                        id={inputId}
                        data-testid={inputId}
                        aria-label={`${label} for ${componentName}`}
                        value={resources?.[slot]?.[key] ?? ""}
                        onChange={(e: any) =>
                          // Nothing stored: clearing removes the key, so typing
                          // then clearing is not a change.
                          f.handleChange(
                            setResourceValue(
                              resources,
                              slot,
                              key,
                              e.target.value === "" &&
                                initialValue === undefined
                                ? undefined
                                : e.target.value,
                            ),
                          )
                        }
                        onBlur={f.handleBlur}
                        placeholder={`e.g. ${example}`}
                        autoComplete="off"
                        spellCheck={false}
                      />
                    </div>
                  </ChangedFieldFrame>
                );
              })}
            </div>
            <p className="text-xs text-muted-foreground">
              An empty field keeps the value of the application driver, the
              deployment, the environment or the chart.
            </p>
          </div>
        );
      }}
    </form.Field>
  );
}

/** The stored values as `requests.cpu=1`, for blocks that can only be removed. */
export function StoredResourceValues({ resources }: { resources: unknown }) {
  return listResourceValues(resources).map(({ slot, name, quantity }) => (
    <code
      key={`${slot}.${name}`}
      className="break-all font-mono text-xs text-amber-900 dark:text-amber-200"
    >
      {slot}.{name}={quantity}
    </code>
  ));
}

interface ContainerlessResourcesProps {
  componentName: string;
  resources: ResourceRequirementsInput;
  /** Why the override can't be applied. */
  note: string;
  onRemove: () => void;
}

/**
 * Stored override of a component without a component container. The server
 * refuses a new or changed one there, so it is read-only and removable.
 */
export function ContainerlessResources({
  componentName,
  resources,
  note,
  onRemove,
}: ContainerlessResourcesProps) {
  return (
    <div className="space-y-1">
      <Label className={TITLE_CLASS}>Resources</Label>
      <div
        className="flex items-center justify-between gap-2 rounded-md border border-dashed border-amber-400 bg-amber-50 px-3 py-2 dark:border-amber-800 dark:bg-amber-950/30"
        data-testid={`comp-resources-readonly-${componentName}`}
      >
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <StoredResourceValues resources={resources} />
          <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
            not applied
          </Badge>
        </span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={`Remove resource override for ${componentName}`}
          onClick={onRemove}
          data-testid={`comp-resources-remove-${componentName}`}
        >
          <X className="h-4 w-4" />
        </Button>
      </div>
      <p className="text-xs italic text-muted-foreground">
        {note} It can only be removed.
      </p>
    </div>
  );
}
