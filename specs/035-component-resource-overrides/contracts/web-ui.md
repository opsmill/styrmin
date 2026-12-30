# Contract: web UI

Covers [User Story 4](../spec.md#user-story-4---view-and-edit-component-cpu-and-memory-in-the-web-ui-priority-p3) and FR-010.

## Configuration summary of a deployment

In the component card ([ComponentOverridesSummary.tsx](../../../frontend/src/components/deployment/configuration/sections/read/ComponentOverridesSummary.tsx)), each component lists:

- each effective resource value, `ephemeral_storage` and `extended` included, with its source: `environment`, `deployment` or `component`;
- "not applied" next to values that reach no pod;
- the stored values of an orphaned override, marked "not applied".

A component whose only override is `resources` does not read "no override".

## Edit drawer

In the component section ([ComponentOverridesSection.tsx](../../../frontend/src/components/deployment/configuration/sections/edit/ComponentOverridesSection.tsx)):

| Component | Resource fields |
|---|---|
| Has a component container | CPU request, CPU limit, memory request and memory limit, editable |
| No component container, no stored override | none |
| No component container, stored override | read-only, marked "not applied", can be removed |
| Orphaned, stored override | read-only, marked "not applied", can be removed |

- Emptying all four fields and saving removes the CPU and memory values of the override. `ephemeral_storage` and `extended` values are kept.
- A refused save shows the error of the server, which names the component and the resource. Nothing is saved.

## Review before apply

The configuration diff ([config-diff.ts](../../../frontend/src/lib/config-diff.ts)) lists each changed resource value as its own entry, in the component overrides section:

```text
components[database].resources.requests.cpu
components[database].resources.limits.memory
```

- A change of CPU or memory only therefore counts as a pending change, and the review and discard buttons are enabled ([DrawerFooter.tsx](../../../frontend/src/components/deployment/configuration/DrawerFooter.tsx)).
- The existing impact rule for `components[*].resources.**` states that the pods of the component are recreated ([impact-rules.ts](../../../frontend/src/lib/impact-rules.ts)).

## Saving keeps the overrides

A save of any other field sends every stored override again, `ephemeral_storage` and `extended` included (FR-013). This change is needed with [User Story 1](../spec.md#user-story-1---size-one-component-without-changing-the-others-priority-p1), not with User Story 4: the drawer already sends the whole component list ([deployment-input.ts](../../../frontend/src/lib/deployment-input.ts)).
