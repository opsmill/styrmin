/**
 * Rename a backup and change its description (spec 034, US1 / FR-012).
 */
import { useState, useSyncExternalStore } from "react";
import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, act, within, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createRouter,
  createRootRoute,
  createRoute,
  createMemoryHistory,
  RouterProvider,
} from "@tanstack/react-router";

import { AuthContext, type AuthContextValue } from "@/auth/AuthProvider";
import { ThemeProvider } from "@/hooks/use-theme";
import { GraphQLOperationError } from "@/lib/graphql-fetcher";
import DeploymentDetailPage from "@/pages/deployments/DeploymentDetailPage";
import { BackupDetailsDialog } from "@/pages/deployments/BackupDetailsDialog";
import type { GetDeploymentQuery, ListBackupsQuery } from "@/generated/graphql";

const updateBackupMock = vi.fn();
const createBackupMock = vi.fn();
const noopQueryResult = {
  data: undefined,
  isLoading: false,
  error: null,
  refetch: vi.fn(),
  dataUpdatedAt: 0,
};
const noopMutationResult = {
  mutateAsync: vi.fn().mockResolvedValue({}),
  mutate: vi.fn(),
  isPending: false,
  isError: false,
  error: null,
};

let deploymentStatus = "active";
let backupDescription: string | null = "Taken before the 2.6 upgrade";
// When set, the backup list instead of the one backup with backupDescription.
let backupsList: ListBackupsQuery["backups"] | null = null;
// Lets a test change the backup list after the page has rendered, as the
// 10-second refresh does.
let backupsVersion = 0;
const backupsListeners = new Set<() => void>();
function subscribeBackups(listener: () => void) {
  backupsListeners.add(listener);
  return () => backupsListeners.delete(listener);
}
function setBackups(list: ListBackupsQuery["backups"]) {
  backupsList = list;
  backupsVersion += 1;
  backupsListeners.forEach((listener) => listener());
}
const DUPLICATE_MESSAGE =
  'A backup named "taken" already exists for this deployment. Choose a different name.';

const DEPLOYMENT = {
  id: "dep-1",
  name: "web",
  status: "active",
  deletedAt: null,
  config: {},
  parameters: {},
  applicationVersion: "2.5.0",
  applicationDriverVersionId: "adv-1",
  environmentId: "env-1",
  applicationDriverVersion: {
    id: "adv-1",
    version: "1.2.3",
    contentHash: "a".repeat(64),
    sourceCommitSha: null,
    applicationDriver: { id: "drv-1", name: "nginx" },
    parameters: [],
    componentConfigs: [],
  },
  environment: {
    id: "env-1",
    name: "dev",
    config: {},
    cluster: { id: "c-1", name: "kind", config: {} },
  },
  applicationInstance: { id: "inst-1" },
  components: [],
  componentImageOverrides: [],
  componentContainerOverrides: [],
  componentReplicas: [],
  componentResources: [],
  deployedServices: [],
} as unknown as NonNullable<GetDeploymentQuery["deployment"]>;

const BACKUP = {
  id: "backup-1",
  name: "before-upgrade",
  description: "Taken before the 2.6 upgrade",
  status: "completed",
  createdOn: "2026-08-03T12:04:06+00:00",
  completedAt: "2026-08-03T12:05:06+00:00",
  sizeBytes: 1024,
  errorMessage: null,
  ttl: null,
  expiresAt: null,
  instance: { id: "inst-1", applicationVersion: "2.5.0" },
  steps: [],
} as ListBackupsQuery["backups"][number];

vi.mock("@/generated/graphql", async () => {
  const actual = await vi.importActual<typeof import("@/generated/graphql")>(
    "@/generated/graphql",
  );
  return {
    ...actual,
    useGetDeploymentQuery: () => ({
      ...noopQueryResult,
      data: { deployment: { ...DEPLOYMENT, status: deploymentStatus } },
    }),
    useGetDeploymentTimelineQuery: () => ({
      ...noopQueryResult,
      data: { deploymentTimeline: [] },
    }),
    useListBackupsQuery: () => {
      useSyncExternalStore(subscribeBackups, () => backupsVersion);
      return {
        ...noopQueryResult,
        data: {
          backups: backupsList ?? [
            { ...BACKUP, description: backupDescription },
          ],
        },
        dataUpdatedAt: Date.now(),
      };
    },
    useListRestoresQuery: () => ({
      ...noopQueryResult,
      data: { restores: [] },
    }),
    useUpdateBackupMutation: () => ({
      ...noopMutationResult,
      mutateAsync: updateBackupMock,
    }),
    useCreateBackupMutation: () => ({
      ...noopMutationResult,
      mutateAsync: createBackupMock,
    }),
    useDeleteBackupMutation: () => noopMutationResult,
    useCreateRestoreMutation: () => noopMutationResult,
    useDeleteDeploymentMutation: () => noopMutationResult,
    useUpdateDeploymentVersionMutation: () => noopMutationResult,
  };
});

vi.mock("@/pages/deployments/PodsTab", () => ({
  PodsTab: () => <div>pods tab stub</div>,
}));

const AUTH: AuthContextValue = {
  currentUser: {
    id: "user-rw",
    username: "rw-user",
    displayName: "RW User",
    role: "READ_WRITE",
    effectiveRole: "READ_WRITE",
    active: true,
  },
  loading: false,
  refresh: () => Promise.resolve(),
  logout: () => Promise.resolve(),
};

async function renderBackupsTab() {
  const rootRoute = createRootRoute();
  const depRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/environments/$environmentId/deployments/$deploymentId",
    component: () => <DeploymentDetailPage />,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([depRoute]),
    history: createMemoryHistory({
      initialEntries: ["/environments/env-1/deployments/dep-1"],
    }),
  });
  await router.load();
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  await act(async () => {
    render(
      <ThemeProvider>
        <QueryClientProvider client={qc}>
          <AuthContext.Provider value={AUTH}>
            <RouterProvider router={router} />
          </AuthContext.Provider>
        </QueryClientProvider>
      </ThemeProvider>,
    );
  });
  await userEvent.click(screen.getByRole("button", { name: "Backups" }));
}

function renderDialog(
  props: Partial<Parameters<typeof BackupDetailsDialog>[0]> = {},
) {
  const onSubmit = props.onSubmit ?? vi.fn().mockResolvedValue(undefined);
  render(
    <BackupDetailsDialog
      open
      onOpenChange={() => {}}
      mode="edit"
      initialName="before-upgrade"
      initialDescription="old note"
      {...props}
      onSubmit={onSubmit}
    />,
  );
  return onSubmit;
}

/**
 * jsdom has no layout: report the height of the backup row's description
 * (`scrollHeight`, the text) and of its two-line box (`clientHeight`).
 */
function mockDescriptionHeight(initial: {
  scrollHeight: number;
  clientHeight: number;
}) {
  let current = initial;
  const isDescription = (element: HTMLElement) =>
    element.dataset.testid === "backup-description";
  const scrollHeight = vi
    .spyOn(HTMLElement.prototype, "scrollHeight", "get")
    .mockImplementation(function (this: HTMLElement) {
      return isDescription(this) ? current.scrollHeight : 0;
    });
  const clientHeight = vi
    .spyOn(HTMLElement.prototype, "clientHeight", "get")
    .mockImplementation(function (this: HTMLElement) {
      return isDescription(this) ? current.clientHeight : 0;
    });
  return {
    set(next: { scrollHeight: number; clientHeight: number }) {
      current = next;
    },
    restore() {
      scrollHeight.mockRestore();
      clientHeight.mockRestore();
    },
  };
}

/** Records the ResizeObservers, so that a test can report a resize. */
function captureResizeObservers() {
  const observers: { callback: ResizeObserverCallback; targets: Element[] }[] =
    [];
  const original = globalThis.ResizeObserver;
  globalThis.ResizeObserver = class {
    private entry: { callback: ResizeObserverCallback; targets: Element[] };
    constructor(callback: ResizeObserverCallback) {
      this.entry = { callback, targets: [] };
      observers.push(this.entry);
    }
    observe(target: Element) {
      this.entry.targets.push(target);
    }
    unobserve() {}
    disconnect() {
      this.entry.targets = [];
    }
  } as unknown as typeof ResizeObserver;
  return {
    /** Calls the observers of `target`. */
    resize(target: Element) {
      for (const { callback, targets } of observers) {
        if (targets.includes(target)) callback([], {} as ResizeObserver);
      }
    },
    restore() {
      globalThis.ResizeObserver = original;
    },
  };
}

/** A promise that the test settles. */
function deferred() {
  let resolve!: () => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<void>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** The dialog with its open state kept, as on the page. */
function ControlledDialog({
  onSubmit,
  onOpenChange,
}: {
  onSubmit: (changes: object) => Promise<void>;
  onOpenChange: (open: boolean) => void;
}) {
  const [open, setOpen] = useState(true);
  return (
    <BackupDetailsDialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        setOpen(next);
      }}
      mode="edit"
      initialName="before-upgrade"
      initialDescription="old note"
      onSubmit={onSubmit}
    />
  );
}

describe("BackupDetailsDialog", () => {
  beforeEach(() => {
    deploymentStatus = "active";
    backupDescription = BACKUP.description ?? null;
    backupsList = null;
    updateBackupMock.mockReset();
    updateBackupMock.mockResolvedValue({});
    createBackupMock.mockReset();
    createBackupMock.mockResolvedValue({});
  });

  it("opens the dialog from Create Backup and sends only the filled fields", async () => {
    await renderBackupsTab();

    await userEvent.click(
      screen.getByRole("button", { name: /Create Backup/ }),
    );
    expect(screen.getByTestId("backup-details-dialog")).toBeInTheDocument();
    expect(createBackupMock).not.toHaveBeenCalled();

    await userEvent.type(
      screen.getByTestId("backup-details-description"),
      "Before the 2.6 upgrade",
    );
    await userEvent.click(screen.getByTestId("backup-details-submit"));

    expect(createBackupMock).toHaveBeenCalledWith({
      instanceId: "inst-1",
      description: "Before the 2.6 upgrade",
    });
    await vi.waitFor(() =>
      expect(
        screen.queryByTestId("backup-details-dialog"),
      ).not.toBeInTheDocument(),
    );
  });

  it("shows a create error in the Create Backup dialog", async () => {
    createBackupMock.mockRejectedValue(
      new GraphQLOperationError("ALREADY_EXISTS", DUPLICATE_MESSAGE),
    );
    await renderBackupsTab();

    await userEvent.click(
      screen.getByRole("button", { name: /Create Backup/ }),
    );
    await userEvent.type(screen.getByTestId("backup-details-name"), "taken");
    await userEvent.click(screen.getByTestId("backup-details-submit"));

    expect(createBackupMock).toHaveBeenCalledWith({
      instanceId: "inst-1",
      name: "taken",
    });
    expect(screen.getByTestId("backup-details-error")).toHaveTextContent(
      DUPLICATE_MESSAGE,
    );
  });

  it("shows the description in the backup row as plain text", async () => {
    await renderBackupsTab();

    const row = screen.getByTestId("backup-row");
    expect(row.getAttribute("data-backup-description")).toBe(
      BACKUP.description,
    );
    const description = within(row).getByTestId("backup-description");
    expect(description.textContent).toBe(BACKUP.description);
    // No tooltip repeats the text.
    expect(description).not.toHaveAttribute("title");
    expect(description).toHaveAttribute("dir", "auto");
    expect(description.className).toContain("line-clamp-2");
    // A description that fits in two lines needs no toggle.
    expect(
      within(row).queryByRole("button", { name: "Show more" }),
    ).not.toBeInTheDocument();
  });

  it("lets every user expand and collapse a description that is cut", async () => {
    backupDescription = "First line\nSecond line\nThird line";
    const measured = mockDescriptionHeight({
      scrollHeight: 54,
      clientHeight: 36,
    });
    try {
      await renderBackupsTab();

      const row = screen.getByTestId("backup-row");
      const description = within(row).getByTestId("backup-description");
      const toggle = within(row).getByRole("button", { name: "Show more" });
      expect(toggle).toHaveAttribute("aria-expanded", "false");
      expect(toggle).toHaveAttribute("aria-controls", description.id);

      toggle.focus();
      await userEvent.keyboard("{Enter}");
      expect(toggle).toHaveAttribute("aria-expanded", "true");
      expect(toggle).toHaveTextContent("Show less");
      expect(description.className).not.toContain("line-clamp-2");
      // The text and the row attribute stay the full description.
      expect(description.textContent).toBe(backupDescription);
      expect(row.getAttribute("data-backup-description")).toBe(
        backupDescription,
      );

      await userEvent.click(toggle);
      expect(toggle).toHaveAttribute("aria-expanded", "false");
      expect(description.className).toContain("line-clamp-2");
    } finally {
      measured.restore();
    }
  });

  it("offers Show more only when the description is cut, and measures again on resize", async () => {
    // A line break used to offer Show more even when the text fit.
    backupDescription = "First line\nSecond line";
    const observed = captureResizeObservers();
    const measured = mockDescriptionHeight({
      scrollHeight: 36,
      clientHeight: 36,
    });
    try {
      await renderBackupsTab();
      const row = screen.getByTestId("backup-row");
      const description = within(row).getByTestId("backup-description");
      expect(
        within(row).queryByRole("button", { name: "Show more" }),
      ).not.toBeInTheDocument();

      // The row becomes narrower: the text no longer fits in two lines.
      measured.set({ scrollHeight: 54, clientHeight: 36 });
      act(() => observed.resize(description));
      expect(
        within(row).getByRole("button", { name: "Show more" }),
      ).toBeInTheDocument();

      // The row becomes wider again: the text fits.
      measured.set({ scrollHeight: 36, clientHeight: 36 });
      act(() => observed.resize(description));
      expect(
        within(row).queryByRole("button", { name: "Show more" }),
      ).not.toBeInTheDocument();
    } finally {
      measured.restore();
      observed.restore();
    }
  });

  it("shows the description in the Restore Backup dialog as plain text", async () => {
    backupDescription = "Known good.\n<b>not bold</b>";
    await renderBackupsTab();

    await userEvent.click(
      within(screen.getByTestId("backup-row")).getByRole("button", {
        name: "Restore",
      }),
    );
    const dialog = screen.getByRole("dialog", { name: "Restore Backup" });
    const description = within(dialog).getByTestId(
      "restore-backup-description",
    );
    expect(description.textContent).toBe(backupDescription);
    expect(description.querySelector("b")).toBeNull();
    expect(description.className).toContain("whitespace-pre-line");
    expect(description).toHaveAttribute("dir", "auto");
  });

  it("shows the description in the Delete Backup dialog as plain text", async () => {
    backupDescription =
      "\u0644\u0644\u062a\u062f\u0642\u064a\u0642.\n<b>not bold</b>";
    await renderBackupsTab();

    await userEvent.click(
      within(screen.getByTestId("backup-row")).getByRole("button", {
        name: "Delete",
      }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete Backup" });
    expect(dialog).toHaveTextContent(BACKUP.name);
    const description = within(dialog).getByTestId("delete-backup-description");
    expect(description.textContent).toBe(backupDescription);
    expect(description.querySelector("b")).toBeNull();
    expect(description.className).toContain("whitespace-pre-line");
    expect(description).toHaveAttribute("dir", "auto");
  });

  it("shows no description in the Delete Backup dialog when the backup has none", async () => {
    backupDescription = null;
    await renderBackupsTab();

    await userEvent.click(
      within(screen.getByTestId("backup-row")).getByRole("button", {
        name: "Delete",
      }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete Backup" });
    expect(
      within(dialog).queryByTestId("delete-backup-description"),
    ).not.toBeInTheDocument();
  });

  it("shows no description in the Restore Backup dialog when the backup has none", async () => {
    backupDescription = null;
    await renderBackupsTab();

    await userEvent.click(
      within(screen.getByTestId("backup-row")).getByRole("button", {
        name: "Restore",
      }),
    );
    const dialog = screen.getByRole("dialog", { name: "Restore Backup" });
    expect(
      within(dialog).queryByTestId("restore-backup-description"),
    ).not.toBeInTheDocument();
  });

  it("names the backup in the Edit button's accessible name", async () => {
    await renderBackupsTab();

    expect(
      screen.getByRole("button", { name: `Edit backup ${BACKUP.name}` }),
    ).toBe(screen.getByTestId("backup-edit"));
  });

  it("keeps Edit enabled while the deployment is being deleted", async () => {
    deploymentStatus = "deleting";
    await renderBackupsTab();

    const row = screen.getByTestId("backup-row");
    expect(within(row).getByTestId("backup-edit")).toBeEnabled();
    expect(within(row).getByRole("button", { name: "Delete" })).toBeDisabled();
  });

  it("pre-fills edit mode and sends only the changed fields", async () => {
    await renderBackupsTab();

    await userEvent.click(screen.getByTestId("backup-edit"));
    const name = screen.getByTestId("backup-details-name");
    const description = screen.getByTestId("backup-details-description");
    expect(name).toHaveValue(BACKUP.name);
    expect(description).toHaveValue(BACKUP.description);

    await userEvent.clear(description);
    await userEvent.type(description, "Kept for the audit");
    await userEvent.click(screen.getByTestId("backup-details-submit"));

    expect(updateBackupMock).toHaveBeenCalledWith({
      backupId: BACKUP.id,
      description: "Kept for the audit",
    });
  });

  it("sends an empty description to clear it", async () => {
    const onSubmit = renderDialog();

    await userEvent.clear(screen.getByTestId("backup-details-description"));
    await userEvent.click(screen.getByTestId("backup-details-submit"));

    expect(onSubmit).toHaveBeenCalledWith({ description: "" });
  });

  it("rejects a whitespace-only name", async () => {
    const onSubmit = renderDialog();

    const name = screen.getByTestId("backup-details-name");
    await userEvent.clear(name);
    await userEvent.type(name, "   ");
    await userEvent.click(screen.getByTestId("backup-details-submit"));

    expect(screen.getByText("The name cannot be empty")).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("links each field's error to its input", async () => {
    renderDialog();

    const name = screen.getByTestId("backup-details-name");
    expect(name).not.toHaveAttribute("aria-describedby");
    fireEvent.change(name, { target: { value: "a\u0007b" } });
    expect(name).toHaveAttribute("aria-invalid", "true");
    expect(name).toHaveAttribute(
      "aria-describedby",
      "backup-details-name-error",
    );
    expect(
      document.getElementById("backup-details-name-error"),
    ).toHaveTextContent(
      "The name cannot contain line breaks, tabs or other control characters",
    );

    const description = screen.getByTestId("backup-details-description");
    fireEvent.change(description, { target: { value: "bad\u0000" } });
    expect(description).toHaveAttribute("aria-invalid", "true");
    expect(description).toHaveAttribute(
      "aria-describedby",
      "backup-details-description-error",
    );
    expect(
      document.getElementById("backup-details-description-error"),
    ).toHaveTextContent(
      "The description cannot contain control characters other than line breaks and tabs",
    );
  });

  it("validates as the server does: trimmed, counted in code points, no control characters", async () => {
    const onSubmit = renderDialog();
    const name = screen.getByTestId("backup-details-name");
    const description = screen.getByTestId("backup-details-description");

    // 255 emoji are 510 UTF-16 units but 255 characters; spaces around are trimmed.
    fireEvent.change(name, { target: { value: `  ${"😀".repeat(255)}  ` } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.change(name, { target: { value: "😀".repeat(256) } });
    expect(
      screen.getByText("The name can have at most 255 characters"),
    ).toBeInTheDocument();
    fireEvent.change(name, { target: { value: "tab\there" } });
    expect(
      screen.getByText(
        "The name cannot contain line breaks, tabs or other control characters",
      ),
    ).toBeInTheDocument();
    fireEvent.change(name, { target: { value: "renamed" } });

    fireEvent.change(description, {
      target: { value: `  ${"é".repeat(2000)}\n` },
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.change(description, { target: { value: "a".repeat(2001) } });
    expect(
      screen.getByText("The description can have at most 2,000 characters"),
    ).toBeInTheDocument();
    fireEvent.change(description, { target: { value: "one\ttwo\nthree" } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId("backup-details-submit"));
    expect(onSubmit).toHaveBeenCalledWith({
      name: "renamed",
      description: "one\ttwo\nthree",
    });
  });

  it("shows a character counter near and over the description limit", () => {
    renderDialog();
    const description = screen.getByTestId("backup-details-description");

    expect(
      screen.queryByTestId("backup-details-description-counter"),
    ).not.toBeInTheDocument();
    fireEvent.change(description, { target: { value: "a".repeat(1950) } });
    const counter = screen.getByTestId("backup-details-description-counter");
    expect(counter).toHaveTextContent("1,950 / 2,000");
    expect(description.getAttribute("aria-describedby")).toBe(counter.id);

    fireEvent.change(description, { target: { value: "a".repeat(2001) } });
    expect(
      screen.getByTestId("backup-details-description-counter"),
    ).toHaveTextContent("2,001 / 2,000");

    fireEvent.change(description, { target: { value: "a".repeat(1799) } });
    expect(
      screen.queryByTestId("backup-details-description-counter"),
    ).not.toBeInTheDocument();
  });

  it("shows an example name as the placeholder and the default name in a hint in create mode", () => {
    renderDialog({
      mode: "create",
      initialName: undefined,
      initialDescription: undefined,
    });

    const name = screen.getByTestId("backup-details-name");
    expect(name).toHaveAttribute("placeholder", "before-upgrade-to-2.0");
    expect(name).toHaveAttribute(
      "aria-describedby",
      "backup-details-name-hint",
    );
    expect(
      document.getElementById("backup-details-name-hint"),
    ).toHaveTextContent(
      "If you leave the name empty, Styrmin names the backup after its id: styrmin-<backup id>.",
    );

    // An error is described next to the hint.
    fireEvent.change(name, { target: { value: "a\u0007b" } });
    expect(name).toHaveAttribute(
      "aria-describedby",
      "backup-details-name-hint backup-details-name-error",
    );
  });

  it("shows no default-name hint in edit mode, where the name cannot be empty", () => {
    renderDialog();

    expect(
      document.getElementById("backup-details-name-hint"),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("backup-details-name")).not.toHaveAttribute(
      "placeholder",
    );
  });

  it("lets the text direction of the name and the description follow their text", () => {
    renderDialog();

    expect(screen.getByTestId("backup-details-name")).toHaveAttribute(
      "dir",
      "auto",
    );
    expect(screen.getByTestId("backup-details-description")).toHaveAttribute(
      "dir",
      "auto",
    );
  });

  it("titles another server error after the action that failed", async () => {
    const onSubmit = vi
      .fn()
      .mockRejectedValue(
        new GraphQLOperationError("VALIDATION_ERROR", "Bad name"),
      );
    renderDialog({ onSubmit });

    await userEvent.type(screen.getByTestId("backup-details-name"), "x");
    await userEvent.click(screen.getByTestId("backup-details-submit"));

    const box = screen.getByTestId("backup-details-error");
    expect(
      within(box).getByText("Could not save the changes"),
    ).toBeInTheDocument();
    expect(box).toHaveTextContent("Bad name");
  });

  it("titles a server error in create mode after the creation", async () => {
    const onSubmit = vi
      .fn()
      .mockRejectedValue(
        new GraphQLOperationError(
          "ALREADY_IN_PROGRESS",
          "Backup already in progress",
        ),
      );
    renderDialog({
      mode: "create",
      initialName: undefined,
      initialDescription: undefined,
      onSubmit,
    });

    await userEvent.click(screen.getByRole("button", { name: "Create" }));

    const box = screen.getByTestId("backup-details-error");
    expect(
      within(box).getByText("Could not create the backup"),
    ).toBeInTheDocument();
    expect(box).toHaveTextContent("Backup already in progress");
  });

  it("clears the server error when the operator changes a field", async () => {
    const onSubmit = vi
      .fn()
      .mockRejectedValue(
        new GraphQLOperationError("ALREADY_EXISTS", DUPLICATE_MESSAGE),
      );
    renderDialog({ onSubmit });

    const name = screen.getByTestId("backup-details-name");
    await userEvent.clear(name);
    await userEvent.type(name, "taken");
    await userEvent.click(screen.getByTestId("backup-details-submit"));
    expect(screen.getByTestId("backup-details-error")).toBeInTheDocument();

    await userEvent.type(name, "-2");
    expect(
      screen.queryByTestId("backup-details-error"),
    ).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId("backup-details-submit"));
    expect(screen.getByTestId("backup-details-error")).toBeInTheDocument();
    await userEvent.type(
      screen.getByTestId("backup-details-description"),
      " more",
    );
    expect(
      screen.queryByTestId("backup-details-error"),
    ).not.toBeInTheDocument();
  });

  it("shows a server ALREADY_EXISTS error", async () => {
    const onSubmit = vi
      .fn()
      .mockRejectedValue(
        new GraphQLOperationError("ALREADY_EXISTS", DUPLICATE_MESSAGE),
      );
    renderDialog({ onSubmit });

    const name = screen.getByTestId("backup-details-name");
    await userEvent.clear(name);
    await userEvent.type(name, "taken");
    await userEvent.click(screen.getByTestId("backup-details-submit"));

    expect(onSubmit).toHaveBeenCalledWith({ name: "taken" });
    const box = screen.getByTestId("backup-details-error");
    expect(within(box).getByText("Name already in use")).toBeInTheDocument();
    expect(box).toHaveTextContent(DUPLICATE_MESSAGE);
  });

  it("focuses the Name field when the Create Backup dialog opens", async () => {
    renderDialog({
      mode: "create",
      initialName: undefined,
      initialDescription: undefined,
    });

    await vi.waitFor(() =>
      expect(screen.getByTestId("backup-details-name")).toHaveFocus(),
    );
  });

  it("types into the Name field right after the Create Backup dialog opens", async () => {
    const onSubmit = renderDialog({
      mode: "create",
      initialName: undefined,
      initialDescription: undefined,
    });
    await vi.waitFor(() =>
      expect(screen.getByTestId("backup-details-name")).toHaveFocus(),
    );

    // The space does not press a button: it goes into the name.
    await userEvent.keyboard("before upgrade");
    expect(screen.getByTestId("backup-details-name")).toHaveValue(
      "before upgrade",
    );
    expect(onSubmit).not.toHaveBeenCalled();

    await userEvent.keyboard("{Enter}");
    expect(onSubmit).toHaveBeenCalledWith({ name: "before upgrade" });
  });

  it("creates a backup with the default name when Enter is pressed in the empty Name field", async () => {
    const onSubmit = renderDialog({
      mode: "create",
      initialName: undefined,
      initialDescription: undefined,
    });
    await vi.waitFor(() =>
      expect(screen.getByTestId("backup-details-name")).toHaveFocus(),
    );

    await userEvent.keyboard("{Enter}");

    expect(onSubmit).toHaveBeenCalledWith({});
  });

  it("focuses the Name field when the Edit Backup dialog opens", async () => {
    renderDialog();

    await vi.waitFor(() =>
      expect(screen.getByTestId("backup-details-name")).toHaveFocus(),
    );
  });

  it("keeps the dialog open while the save is pending, then shows the server error", async () => {
    const request = deferred();
    const onSubmit = vi.fn(() => request.promise);
    const onOpenChange = vi.fn();
    render(
      <ControlledDialog onSubmit={onSubmit} onOpenChange={onOpenChange} />,
    );

    const name = screen.getByTestId("backup-details-name");
    await userEvent.clear(name);
    await userEvent.type(name, "renamed");
    await userEvent.click(screen.getByTestId("backup-details-submit"));
    expect(onSubmit).toHaveBeenCalledWith({ name: "renamed" });

    const close = screen.getByRole("button", { name: "Close" });
    expect(close).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();

    await userEvent.keyboard("{Escape}");
    await userEvent.click(close);
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(screen.getByTestId("backup-details-dialog")).toBeInTheDocument();
    expect(name).toHaveValue("renamed");

    await act(async () => {
      request.reject(new GraphQLOperationError("NOT_FOUND", "Backup gone"));
    });

    expect(screen.getByTestId("backup-details-error")).toHaveTextContent(
      "Backup gone",
    );
    expect(screen.getByRole("button", { name: "Close" })).toBeEnabled();

    // Once the request has finished, Escape closes the dialog again.
    await userEvent.keyboard("{Escape}");
    expect(onOpenChange).toHaveBeenCalledWith(false);
    await vi.waitFor(() =>
      expect(
        screen.queryByTestId("backup-details-dialog"),
      ).not.toBeInTheDocument(),
    );
  });

  it("closes the dialog when the pending save succeeds", async () => {
    const request = deferred();
    const onOpenChange = vi.fn();
    render(
      <ControlledDialog
        onSubmit={() => request.promise}
        onOpenChange={onOpenChange}
      />,
    );

    await userEvent.type(screen.getByTestId("backup-details-name"), "-2");
    await userEvent.click(screen.getByTestId("backup-details-submit"));
    await userEvent.keyboard("{Escape}");
    expect(onOpenChange).not.toHaveBeenCalled();

    await act(async () => {
      request.resolve();
    });

    expect(onOpenChange).toHaveBeenCalledWith(false);
    await vi.waitFor(() =>
      expect(
        screen.queryByTestId("backup-details-dialog"),
      ).not.toBeInTheDocument(),
    );
  });

  it("keeps the Create Backup dialog open while the request is pending and shows a later error", async () => {
    const request = deferred();
    createBackupMock.mockReturnValue(request.promise);
    await renderBackupsTab();

    await userEvent.click(
      screen.getByRole("button", { name: /Create Backup/ }),
    );
    await userEvent.type(screen.getByTestId("backup-details-name"), "nightly");
    await userEvent.click(screen.getByTestId("backup-details-submit"));
    expect(createBackupMock).toHaveBeenCalledWith({
      instanceId: "inst-1",
      name: "nightly",
    });

    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByTestId("backup-details-dialog")).toBeInTheDocument();

    await act(async () => {
      request.reject(
        new GraphQLOperationError(
          "ALREADY_IN_PROGRESS",
          "Backup already in progress",
        ),
      );
    });

    expect(screen.getByTestId("backup-details-error")).toHaveTextContent(
      "Backup already in progress",
    );
  });

  it("labels the buttons as the other create dialogs do", async () => {
    await renderBackupsTab();

    await userEvent.click(
      screen.getByRole("button", { name: "Create Backup" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Create Backup" });
    expect(
      within(dialog).getByTestId("backup-details-submit"),
    ).toHaveTextContent(/^Create$/);
  });

  it("disables Create Backup and says why while a backup of the active instance is in progress", async () => {
    backupsList = [
      { ...BACKUP, id: "backup-2", name: "nightly", status: "in_progress" },
      BACKUP,
    ];
    await renderBackupsTab();

    const button = screen.getByRole("button", { name: "Create Backup" });
    expect(button).toBeDisabled();
    const reason = screen.getByTestId("create-backup-blocked-reason");
    expect(reason).toHaveTextContent(
      "A backup of the active instance is in progress. You can create another backup when it ends.",
    );
    expect(button).toHaveAttribute("aria-describedby", reason.id);
    expect(button).toHaveAccessibleDescription(reason.textContent ?? "");
  });

  it("keeps Create Backup enabled while a backup of the active instance is pending, as the server allows", async () => {
    backupsList = [
      { ...BACKUP, id: "backup-2", name: "nightly", status: "pending" },
      BACKUP,
    ];
    await renderBackupsTab();

    const button = screen.getByRole("button", { name: "Create Backup" });
    expect(button).toBeEnabled();
    expect(
      screen.queryByTestId("create-backup-blocked-reason"),
    ).not.toBeInTheDocument();
  });

  it("keeps Create Backup enabled while only a backup of an earlier instance runs", async () => {
    backupsList = [
      {
        ...BACKUP,
        id: "backup-old",
        status: "in_progress",
        instance: { id: "inst-0", applicationVersion: "2.4.0" },
      },
      BACKUP,
    ];
    await renderBackupsTab();

    const button = screen.getByRole("button", { name: "Create Backup" });
    expect(button).toBeEnabled();
    expect(button).not.toHaveAttribute("aria-describedby");
    expect(
      screen.queryByTestId("create-backup-blocked-reason"),
    ).not.toBeInTheDocument();
  });

  it("keeps the Edit Backup dialog and the typed values when the backup is deleted, and disables Save", async () => {
    await renderBackupsTab();

    await userEvent.click(screen.getByTestId("backup-edit"));
    const name = screen.getByTestId("backup-details-name");
    await userEvent.clear(name);
    await userEvent.type(name, "renamed");

    // The 10-second refresh no longer lists the backup.
    act(() => setBackups([]));

    expect(screen.getByTestId("backup-details-dialog")).toBeInTheDocument();
    expect(screen.getByTestId("backup-details-name")).toHaveValue("renamed");
    expect(screen.getByTestId("backup-details-deleted")).toHaveTextContent(
      "This backup was deleted while this dialog was open, so the changes cannot be saved.",
    );
    expect(screen.getByTestId("backup-details-submit")).toBeDisabled();

    // Enter in the Name field does not send the change either.
    screen.getByTestId("backup-details-name").focus();
    await userEvent.keyboard("{Enter}");
    expect(updateBackupMock).not.toHaveBeenCalled();

    // Cancel still closes the dialog.
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await vi.waitFor(() =>
      expect(
        screen.queryByTestId("backup-details-dialog"),
      ).not.toBeInTheDocument(),
    );
  });
});
