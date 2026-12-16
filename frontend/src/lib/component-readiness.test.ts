import { describe, it, expect } from "vitest";

import { deriveComponentReadiness } from "./component-readiness";

type Pod = { componentName: string | null; phase: string; ready: boolean };

const pod = (overrides: Partial<Pod> = {}): Pod => ({
  componentName: "app",
  phase: "RUNNING",
  ready: true,
  ...overrides,
});

const deployment = (
  status: string,
  podStatuses: Pod[],
  components = [{ name: "app", enabled: true }],
) => ({ status, components, podStatuses });

describe("deriveComponentReadiness", () => {
  it("reports a disabled component as disabled", () => {
    expect(
      deriveComponentReadiness(
        deployment("running", [pod()], [{ name: "app", enabled: false }]),
        "app",
      ).state,
    ).toBe("disabled");
  });

  it("reads the pods of a component that the deployment does not list", () => {
    const result = deriveComponentReadiness(
      deployment("running", [pod({ ready: false })], []),
      "app",
    );
    expect(result.state).toBe("not_ready");
  });

  it("reports failed when the deployment failed, even with ready pods", () => {
    const result = deriveComponentReadiness(
      deployment("failed", [pod()]),
      "app",
    );
    expect(result.state).toBe("failed");
    expect(result.dot).toBe("bg-destructive");
  });

  it("reports a deleted deployment as gray, not as starting", () => {
    const result = deriveComponentReadiness(deployment("deleted", []), "app");
    expect(result.state).toBe("no_pods");
    expect(result.label).toBe("Deployment is deleted");
  });

  it.each(["pending", "deploying", "restoring", "deleting"])(
    "reports not ready while the deployment is %s, even with ready pods",
    (status) => {
      const result = deriveComponentReadiness(
        deployment(status, [pod()]),
        "app",
      );
      expect(result.state).toBe("not_ready");
      expect(result.label).toBe(`Deployment is ${status}`);
    },
  );

  it("reports not ready when a running pod of the component is not ready", () => {
    const result = deriveComponentReadiness(
      deployment("running", [pod(), pod({ ready: false })]),
      "app",
    );
    expect(result.state).toBe("not_ready");
    expect(result.label).toBe("1 of 2 pods ready");
    expect(result.dot).toBe("bg-warning");
  });

  it("reports not ready when a pod of the component is still pending", () => {
    expect(
      deriveComponentReadiness(
        deployment("running", [pod({ phase: "PENDING", ready: false })]),
        "app",
      ).state,
    ).toBe("not_ready");
  });

  it("leaves finished pods out, such as an evicted pod in phase FAILED", () => {
    const result = deriveComponentReadiness(
      deployment("running", [pod({ phase: "FAILED", ready: false }), pod()]),
      "app",
    );
    expect(result.state).toBe("ready");
    expect(result.label).toBe("1 of 1 pods ready");
  });

  it("reports no pods when the component has no pod that runs", () => {
    const result = deriveComponentReadiness(
      deployment("running", [
        pod({ componentName: "other" }),
        pod({ phase: "SUCCEEDED", ready: false }),
      ]),
      "app",
    );
    expect(result.state).toBe("no_pods");
    expect(result.dot).not.toBe("bg-success");
  });

  it("reports ready when every running pod of the component is ready", () => {
    const result = deriveComponentReadiness(
      deployment("running", [
        pod(),
        pod(),
        pod({ phase: "SUCCEEDED", ready: false }),
        pod({ componentName: "other", ready: false }),
      ]),
      "app",
    );
    expect(result.state).toBe("ready");
    expect(result.label).toBe("2 of 2 pods ready");
    expect(result.dot).toBe("bg-success");
  });
});
