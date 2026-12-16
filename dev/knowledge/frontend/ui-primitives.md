<!-- Extracted from specs/001-base-ui-migration on 2026-04-26 -->

## Frontend UI Primitives

### Overview

Headless UI primitives are provided by **Base UI** (`@base-ui/react`). All consumption is funneled through a wrapper layer at `frontend/src/components/ui/` that owns the public API: CVA + Tailwind styling, `forwardRef` + `displayName` for DevTools, and minor structural details that consumers should not have to know about.

Consuming components (~23 files) import only from `components/ui/`. They never import from `@base-ui/react` directly.

### Wrapper Inventory

| Wrapper | Base UI primitive | Notable shape |
|---------|-------------------|---------------|
| `Button` | none (CVA + native `<button>`) | Polymorphic via in-house `Slot` for `asChild` |
| `Checkbox` | `Checkbox` | Direct mapping |
| `Collapsible` | `Collapsible` | Trigger uses `data-panel-open` (not `data-state`) |
| `Dialog` | `Dialog` | `Overlay` → `Backdrop`, `Content` → `Popup` |
| `DropdownMenu` | `Menu` | Adds explicit `Menu.Positioner` between `Portal` and `Popup` |
| `Label` | none (native `<label>`) | Base UI `Field.Label` requires `Field.Root` ceremony — not used |
| `Select` | `Select` | `Content` → `Positioner` + `Popup`, `Viewport` → `List`, scroll Buttons → Arrows |
| `Separator` | `Separator` | Direct mapping |

### The Slot Utility

The `Button` component's `asChild` prop (e.g. to render a button as a router `<Link>`) is backed by `frontend/src/components/ui/slot.tsx` — a small (~30 LOC) `forwardRef` wrapper that uses `React.isValidElement` + `cloneElement` to merge props, refs, and `className` onto a single child element. There is no third-party slot package in the dependency tree.

Behavior worth knowing:

- It expects exactly one valid React element as `children`. In dev (`import.meta.env.DEV`) it logs an error and returns `null` if that contract is violated; in prod it returns `null` silently.
- The `ref` is forwarded onto the cloned child.
- `className` is merged via `cn(...)` (parent first, child last).
- Child props win over parent props on direct collisions (the spread order is `{ ...parentProps, ...childProps, ref, className: cn(...) }`).

If a richer composition story is ever needed, extend `Slot` in the wrapper layer rather than reaching for `@radix-ui/react-slot` or similar.

### Data Attribute Conventions

Base UI exposes state via **boolean presence** attributes, not string values. Tailwind selectors must use the boolean form:

| Concept | Selector |
|---------|----------|
| Open / closed | `data-[open]:` / `data-[closed]:` |
| Checked / unchecked | `data-[checked]:` / `data-[unchecked]:` |
| Collapsible trigger (panel state) | `data-[panel-open]:` |
| Popup placement (Menu, Select) | `data-[side=top\|right\|bottom\|left]:` (string-valued — used to direct slide-in animations) |

Selectors of the form `data-[state=open]:` are the **previous** Radix model and must not appear in new code. The single consuming-file exception lives in `DeploymentDetailPage.tsx` (`group-data-[panel-open]:rotate-90` for the Collapsible chevron).

### Positioner Pattern (Menu, Select)

Base UI requires an explicit `Positioner` component between `Portal` and `Popup`. Radix did this implicitly, so this is the main structural difference contributors will encounter when adding a new menu or select.

```tsx
<Menu.Portal>
  <Menu.Positioner sideOffset={4}>
    <Menu.Popup>
      <Menu.Item>...</Menu.Item>
    </Menu.Popup>
  </Menu.Positioner>
</Menu.Portal>
```

Trigger sizing for `Select` uses Base UI's anchor-sizing approach on the Positioner. The Radix-era `--radix-select-trigger-height` / `--radix-select-trigger-width` CSS variables are gone.

### `forwardRef` and `displayName`

All wrappers retain `forwardRef` and assign `displayName`. React 19 supports refs as regular props, but converting wrappers to drop `forwardRef` is a separate refactor and intentionally out of scope.

### What Was Replaced

| Concept | Before (Radix UI) | After (Base UI) |
|---------|-------------------|-----------------|
| Package | 8 × `@radix-ui/*` | 1 × `@base-ui/react` |
| State attributes | `data-state="open"`, etc. | boolean `data-open`, `data-checked`, `data-panel-open`, ... |
| Polymorphic render | `Slot` from `@radix-ui/react-slot` | in-house `Slot` (~30 LOC) |
| Dialog content | `Dialog.Overlay` + `Dialog.Content` | `Dialog.Backdrop` + `Dialog.Popup` |
| Dropdown | `DropdownMenu.Content` (auto-positioned) | `Menu.Positioner` + `Menu.Popup` |
| Select | `Select.Content` + `Select.Viewport` + scroll Buttons | `Select.Positioner` + `Select.Popup` + `Select.List` + scroll Arrows |
| Label | `@radix-ui/react-label` `Label.Root` | native `<label>` |

<!-- Extracted from specs/012-deployment-pods-tab on 2026-05-15 -->

### Clipboard hook

`frontend/src/hooks/use-copy-to-clipboard.ts` is the shared hook behind every Copy button. Use it rather than calling `navigator.clipboard` directly. It exposes:

- `copy(text: string) → Promise<boolean>` — copies the string and returns `true` on success, `false` when both copy methods below fail.
- `copied: boolean` — flips to `true` on a successful copy and resets to `false` after 2 s. A second copy inside that window resets the timer.

The hook clears its own timeout on unmount; callers never need to deal with `useEffect` cleanup for the toggle.

The hook copies with `copyText` from `frontend/src/lib/clipboard.ts`, which tries two methods:

1. `navigator.clipboard.writeText`. Browsers provide `navigator.clipboard` only in a secure context: a page served over HTTPS or from localhost.
1. When `navigator.clipboard` is missing or refuses the write, `document.execCommand("copy")` on the text selected in a hidden element. This is the method that works when Styrmin is served over plain HTTP from any other host (#603). The text is selected with a `Range`, not by focusing a `<textarea>`, so focus stays on the button and a modal dialog's focus trap does not interfere.

Browsers allow `execCommand("copy")` only while a user action is being handled, so call `copy` directly from the click handler, before any other `await`.

### Hand-rolled collapsible-section pattern

For chevron-fronted sections that toggle child content (Pods tab section cards, the per-pod `KubectlCommands` block), the project uses a hand-rolled pattern rather than always reaching for the Base UI `Collapsible` wrapper:

```tsx
const [open, setOpen] = useState(defaultOpen);
return (
  <div data-open={open}>
    <button
      type="button"
      onClick={() => setOpen((v) => !v)}
      aria-expanded={open}
      aria-label={`${open ? "Collapse" : "Expand"} <thing>`}
    >
      <ChevronRight className={`transition-transform ${open ? "rotate-90" : ""}`} />
      {/* …rest of the header… */}
    </button>
    {open && /* …body… */}
  </div>
);
```

When to use this vs. the Base UI `Collapsible` wrapper:

- **Use `Collapsible`** when you want the animated expand/collapse, the ARIA wiring handled for you, and child content that stays mounted while hidden.
- **Use the hand-rolled pattern** when you want children to actually unmount on collapse (so expensive child render paths don't run until needed) or when you need a `data-open` attribute on the wrapper for downstream selectors / E2E test assertions.

<!-- Extracted from specs/020-driver-info-display on 2026-10-13 -->

### Clamped text with "Show more" (`ClampedText`)

`frontend/src/components/ClampedText.tsx` cuts a text to one, two or three lines (`lines={1}`,
`lines={2}` or `lines={3}`, through Tailwind's `line-clamp-1`, `line-clamp-2` and
`line-clamp-3`). The driver pages use it for driver descriptions (see
[driver-pages.md](driver-pages.md)), and the Backups tab of a deployment uses it with two lines
for backup descriptions.

- After each render, it compares the text's `scrollHeight` with its `clientHeight` to find out
  whether the text is longer than the clamp. A `ResizeObserver` measures again when the text's
  size changes; without `ResizeObserver`, it measures once.
- Only when the text is longer does it show a "Show more" button, which switches to "Show less".
  The button lets keyboard and touch users read the whole text too.
- The button carries `aria-controls` (the text's id, from `useId`) and `aria-expanded`.
- `className` styles the text itself, and `data-testid` is set on the text element.
- `dir` sets the text direction of the text element. Use `dir="auto"` for text that users write,
  so that a text in a right-to-left script, such as Arabic or Hebrew, is shown from right to left.

### Warning notifications (`toast.tsx`)

The toast host in `frontend/src/components/ui/toast.tsx` (raised with `useToast()` from
`frontend/src/hooks/use-toast.ts`) supports two marked types:

- `type: "success"` shows a green check.
- `type: "warning"` shows an amber triangle.

The description keeps its line breaks (`whitespace-pre-line`), so a caller can list one item per
line. Toasts close after 4 seconds (the provider `timeout`) unless the caller passes its own
`timeout`; `timeout: 0` keeps the toast until the user closes it. The load driver drawer uses a
warning toast with `timeout: 0` for load warnings.
