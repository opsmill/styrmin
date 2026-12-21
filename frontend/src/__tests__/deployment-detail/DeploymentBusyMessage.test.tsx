/**
 * A request refused with `DEPLOYMENT_BUSY` shows the server message, which
 * names the work that holds the deployment (specs/agent-without-prefect
 * FR-022, critique P4). Covers the Upgrade, Restore and Delete dialogs of the
 * deployment page. Stop and start have no dialog in the frontend.
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, act, within } from "@testing-library/react";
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
import type { GetDeploymentQuery, ListBackupsQuery } from "@/generated/graphql";

type BackupItem = ListBackupsQuery["backups"][number];
type DeploymentShape = NonNullable<GetDeploymentQuery["deployment"]>;

const BLOCKING_TASK_ID = "9b2f6c1e-1f3a-4d6b-8a51-0c7e2d4f9a10";
const BUSY_MESSAGE =
  `The deployment is busy: task ${BLOCKING_TASK_ID} (upgrade_instance) is in ` +
  "progress on it. Wait until it ends, then start this request again.";

function busyError(): GraphQLOperationError {
  return new GraphQLOperationError("DEPLOYMENT_BUSY", BUSY_MESSAGE, {
    code: "DEPLOYMENT_BUSY",
    deployment_id: "dep-1",
    holder_kind: "task",
    holder_id: BLOCKING_TASK_ID,
    work: "upgrade_instance",
  });
}

const noopQueryResult = {
  data: undefined,
  isLoading: false,
  error: null,
  refetch: vi.fn(),
  dataUpdatedAt: 0,
};

function refusedMutation() {
  return {
    mutateAsync: vi.fn().mockRejectedValue(busyError()),
    mutate: vi.fn(),
    isPending: false,
    isError: false,
    error: null,
  };
}

const upgradeMutation = refusedMutation();
const restoreMutation = refusedMutation();
const deleteDeploymentMutation = refusedMutation();
const otherMutation = refusedMutation();

vi.mock("@/generated/graphql", async () => {
  const actual = await vi.importActual<typeof import("@/generated/graphql")>(
    "@/generated/graphql",
  );
  return {
    ...actual,
    useGetDeploymentQuery: () => ({
      ...noopQueryResult,
      data: { deployment: makeDeployment() } as GetDeploymentQuery,
      dataUpdatedAt: Date.now(),
    }),
    useGetDeploymentTimelineQuery: () => ({
      ...noopQueryResult,
      data: { deploymentTimeline: [] },
    }),
    useGetDriverQuery: () => ({
      ...noopQueryResult,
      data: { applicationDriver: { versions: [] } },
    }),
    useListBackupsQuery: () => ({
      ...noopQueryResult,
      data: { backups: [makeBackup()] } as ListBackupsQuery,
      dataUpdatedAt: Date.now(),
    }),
    useListRestoresQuery: () => ({
      ...noopQueryResult,
      data: { restores: [] },
    }),
    useCreateBackupMutation: () => otherMutation,
    useDeleteBackupMutation: () => otherMutation,
    useCreateRestoreMutation: () => restoreMutation,
    useDeleteDeploymentMutation: () => deleteDeploymentMutation,
    useUpdateDeploymentVersionMutation: () => upgradeMutation,
  };
});

vi.mock("@/pages/deployments/PodsTab", () => ({
  PodsTab: () => <div>pods tab stub</div>,
}));

function makeDeployment(): DeploymentShape {
  return {
    id: "dep-1",
    name: "web",
    status: "running",
    deletedAt: null,
    config: {},
    parameters: {},
    applicationVersion: "0.1.0",
    applicationDriverVersionId: "adv-1",
    environmentId: "env-1",
    applicationDriverVersion: {
      id: "adv-1",
      version: "1.0.0",
      contentHash: "a".repeat(64),
      sourceCommitSha: null,
      applicationDriver: { id: "drv-1", name: "simple-app" },
      parameters: [],
      componentConfigs: [],
    },
    environment: {
      id: "env-1",
      name: "dev",
      config: {},
      cluster: { id: "c-1", name: "kind", config: {} },
    },
    applicationInstance: { id: "inst-1", status: "running" },
    components: [],
    componentImageOverrides: [],
    componentContainerOverrides: [],
    componentReplicas: [],
    deployedServices: [],
  } as unknown as DeploymentShape;
}

function makeBackup(): BackupItem {
  return {
    id: "backup-1",
    name: "backup-1",
    status: "completed",
    createdOn: "2026-08-03T12:04:06+00:00",
    completedAt: "2026-08-03T12:05:06+00:00",
    sizeBytes: 1024,
    errorMessage: null,
    ttl: "2160h",
    expiresAt: null,
    instance: { id: "inst-1", applicationVersion: "0.1.0" },
    steps: [],
  } as unknown as BackupItem;
}

const authValue: AuthContextValue = {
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

async function renderPage() {
  const rootRoute = createRootRoute();
  const envRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/environments/$environmentId",
    component: () => <div>environment</div>,
  });
  const depRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/environments/$environmentId/deployments/$deploymentId",
    component: () => <DeploymentDetailPage />,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([envRoute, depRoute]),
    history: createMemoryHistory({
      initialEntries: ["/environments/env-1/deployments/dep-1"],
    }),
  });
  await router.load();
  await act(async () => {
    render(
      <ThemeProvider>
        <QueryClientProvider client={new QueryClient()}>
          <AuthContext.Provider value={authValue}>
            <RouterProvider router={router} />
          </AuthContext.Provider>
        </QueryClientProvider>
      </ThemeProvider>,
    );
  });
}

describe("DeploymentDetailPage: a request refused with DEPLOYMENT_BUSY", () => {
  beforeEach(() => {
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  it("shows the blocking work in the Upgrade dialog", async () => {
    await renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: "Upgrade" }),
    );
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByRole("textbox"), "0.2.0");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Upgrade" }),
    );

    expect(upgradeMutation.mutateAsync).toHaveBeenCalled();
    expect(
      await within(dialog).findByTestId("upgrade-error"),
    ).toHaveTextContent(BUSY_MESSAGE);
  });

  it("shows the blocking work in the Restore dialog", async () => {
    await renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Backups" }));
    const row = screen.getByTestId("backup-row");
    await userEvent.click(within(row).getByRole("button", { name: "Restore" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Restore" }),
    );

    expect(restoreMutation.mutateAsync).toHaveBeenCalledWith({
      backupId: "backup-1",
    });
    expect(await within(dialog).findByText(BUSY_MESSAGE)).toBeInTheDocument();
  });

  it("shows the blocking work in the Delete dialog", async () => {
    await renderPage();
    await userEvent.click(screen.getByTestId("delete-deployment-button"));
    const dialog = await screen.findByTestId("delete-deployment-dialog");
    await userEvent.type(
      within(dialog).getByTestId("delete-deployment-confirm-input"),
      "web",
    );
    await userEvent.click(
      within(dialog).getByTestId("delete-deployment-confirm-button"),
    );

    expect(deleteDeploymentMutation.mutateAsync).toHaveBeenCalledWith({
      deploymentId: "dep-1",
    });
    expect(await within(dialog).findByText(BUSY_MESSAGE)).toBeInTheDocument();
  });
});
