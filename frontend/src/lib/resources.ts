/**
 * Read and edit the quantities of a `requests`/`limits` block (035): a stored
 * component override, the effective scheduling, or the drawer's form value.
 */
import type {
  ResourceRequirementsInput,
  ResourceSpecInput,
} from "@/generated/graphql";

export type ResourceSlot = "requests" | "limits";

export interface ResourceValue {
  slot: ResourceSlot;
  /** `cpu`, `memory`, `ephemeral_storage` or the name of an extended resource. */
  name: string;
  extended: boolean;
  quantity: string;
}

const SLOTS = ["requests", "limits"] as const;
const SCALARS = ["cpu", "memory", "ephemeral_storage"];

function asRecord(value: unknown): Record<string, unknown> {
  return value != null && typeof value === "object"
    ? (value as Record<string, unknown>)
    : {};
}

function isQuantity(value: unknown): value is string {
  return typeof value === "string" && value !== "";
}

/**
 * The quantities of a block, ordered by resource (CPU, memory, ephemeral
 * storage, then extended by name), requests before limits. Reads the GraphQL
 * key `ephemeralStorage` and the stored key `ephemeral_storage`.
 */
export function listResourceValues(resources: unknown): ResourceValue[] {
  const block = asRecord(resources);
  const specs = SLOTS.map((slot) => {
    const spec = asRecord(block[slot]);
    const scalars: Record<string, unknown> = {
      cpu: spec.cpu,
      memory: spec.memory,
      ephemeral_storage: spec.ephemeralStorage ?? spec.ephemeral_storage,
    };
    return { slot, scalars, extended: asRecord(spec.extended) };
  });
  const extendedNames = [
    ...new Set(specs.flatMap(({ extended }) => Object.keys(extended))),
  ].sort();
  const columns = [
    ...SCALARS.map((name) => ({ name, extended: false })),
    ...extendedNames.map((name) => ({ name, extended: true })),
  ];
  return columns.flatMap(({ name, extended }) =>
    specs.flatMap((spec) => {
      const quantity = (extended ? spec.extended : spec.scalars)[name];
      return isQuantity(quantity)
        ? [{ slot: spec.slot, name, extended, quantity }]
        : [];
    }),
  );
}

/**
 * `resources` with one CPU or memory value set, or removed for `undefined`.
 * A slot and a block that are left without keys are removed too.
 */
export function setResourceValue(
  resources: ResourceRequirementsInput | null | undefined,
  slot: ResourceSlot,
  key: "cpu" | "memory",
  value: string | undefined,
): ResourceRequirementsInput | undefined {
  const spec: ResourceSpecInput = { ...resources?.[slot], [key]: value };
  if (value === undefined) delete spec[key];
  const next: ResourceRequirementsInput = { ...resources, [slot]: spec };
  if (Object.keys(spec).length === 0) delete next[slot];
  return Object.keys(next).length > 0 ? next : undefined;
}

/**
 * The block to submit: without emptied values, without a slot that holds no
 * quantity, and `undefined` when no slot is left.
 */
export function compactResourceRequirements(
  resources: ResourceRequirementsInput | null | undefined,
): ResourceRequirementsInput | undefined {
  const next: ResourceRequirementsInput = {};
  for (const slot of SLOTS) {
    const spec: ResourceSpecInput = { ...resources?.[slot] };
    for (const key of ["cpu", "memory", "ephemeralStorage"] as const) {
      if (!isQuantity(spec[key])) delete spec[key];
    }
    if (listResourceValues({ [slot]: spec }).length > 0) next[slot] = spec;
  }
  return Object.keys(next).length > 0 ? next : undefined;
}
