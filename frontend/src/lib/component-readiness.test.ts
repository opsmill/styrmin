import { describe, it, expect } from "vitest";

import { deriveComponentReadiness } from "./component-readiness";

const NOW = new Date("2026-05-14T12:00:00.000Z");

function secondsAgo(seconds: number): string {
  return new Date(NOW.getTime() - seconds * 1_000).toISOString();
}

type Pod = {
  componentName: string | null;
  phase: string;
  ready: boolean;
  lastPolledAt: string | null;
};

const pod = (overrides: Partial<Pod> = {}): Pod => ({
  componentName: "app",
  phase: "RUNNING",
  ready: true,
  lastPolledAt: secondsAgo(5),
  ...overrides,
});

const deployment = (
  status: string,
  podStatuses: Pod[],
  components = [{ name: "app", enabled: true }],
  componentReplicas: { component: string; count: number | null }[] = [],
) => ({ status, components, podStatuses, componentReplicas });

const derive = (d: ReturnType<typeof deployment>) =>
  deriveComponentReadiness(d, "app", NOW);

describe("deriveComponentReadiness", () => {
  it("reports a disabled component as disabled", () => {
    expect(
      derive(deployment("running", [pod()], [{ name: "app", enabled: false }]))
        .state,
    ).toBe("disabled");
  });

  it("reads the pods of a component that the deployment does not list", () => {
    const result = derive(deployment("running", [pod({ ready: false })], []));
    expect(result.state).toBe("not_ready");
  });

  it("reports failed when the deployment failed, even with ready pods", () => {
    const result = derive(deployment("failed", [pod()]));
    expect(result.state).toBe("failed");
    expect(result.dot).toBe("bg-destructive");
  });

  it("reports a deleted deployment as gray, not as starting", () => {
    const result = derive(deployment("deleted", []));
    expect(result.state).toBe("no_pods");
    expect(result.label).toBe("Deployment is deleted");
  });

  it.each(["pending", "deploying", "restoring", "deleting"])(
    "reports not ready while the deployment is %s, even with ready pods",
    (status) => {
      const result = derive(deployment(status, [pod()]));
      expect(result.state).toBe("not_ready");
      expect(result.label).toBe(`Deployment is ${status}`);
    },
  );

  it("reports not ready when a running pod of the component is not ready", () => {
    const result = derive(
      deployment("running", [pod(), pod({ ready: false })]),
    );
    expect(result.state).toBe("not_ready");
    expect(result.label).toBe("1 of 2 pods ready");
    expect(result.dot).toBe("bg-warning");
  });

  it("reports not ready when a pod of the component is still pending", () => {
    expect(
      derive(deployment("running", [pod({ phase: "PENDING", ready: false })]))
        .state,
    ).toBe("not_ready");
  });

  it("leaves finished pods out, such as an evicted pod in phase FAILED", () => {
    const result = derive(
      deployment("running", [pod({ phase: "FAILED", ready: false }), pod()]),
    );
    expect(result.state).toBe("ready");
    expect(result.label).toBe("1 of 1 pods ready");
  });

  it("reports no pods when the component has no pod that runs", () => {
    const result = derive(
      deployment("running", [
        pod({ componentName: "other" }),
        pod({ phase: "SUCCEEDED", ready: false }),
      ]),
    );
    expect(result.state).toBe("no_pods");
    expect(result.dot).not.toBe("bg-success");
  });

  it("reports ready when every running pod of the component is ready", () => {
    const result = derive(
      deployment("running", [
        pod(),
        pod(),
        pod({ phase: "SUCCEEDED", ready: false }),
        pod({ componentName: "other", ready: false }),
      ]),
    );
    expect(result.state).toBe("ready");
    expect(result.label).toBe("2 of 2 pods ready");
    expect(result.dot).toBe("bg-success");
  });

  describe("age of the pod report", () => {
    it.each([
      ["30 seconds ago", secondsAgo(30)],
      ["10 minutes ago", secondsAgo(600)],
      ["never", null],
    ])(
      "does not report ready pods as ready when the agent last reported them %s",
      (_case, lastPolledAt) => {
        const result = derive(
          deployment("running", [pod({ lastPolledAt }), pod({ lastPolledAt })]),
        );
        expect(result.state).toBe("stale");
        expect(result.dot).toBe("bg-warning");
        expect(result.label).toBe("No recent pod status report from the agent");
      },
    );

    it("reports ready pods as ready when the agent reported them 29 seconds ago", () => {
      expect(
        derive(deployment("running", [pod({ lastPolledAt: secondsAgo(29) })]))
          .state,
      ).toBe("ready");
    });
  });

  describe("replica count of the component", () => {
    it("counts the missing pods when fewer pods run than the replica count", () => {
      const result = derive(
        deployment("running", [pod()], undefined, [
          { component: "app", count: 3 },
        ]),
      );
      expect(result.state).toBe("not_ready");
      expect(result.label).toBe("1 of 3 pods ready");
      expect(result.dot).toBe("bg-warning");
    });

    it("reports a running component with a replica count and no pod as not ready", () => {
      const result = derive(
        deployment("running", [], undefined, [{ component: "app", count: 3 }]),
      );
      expect(result.state).toBe("not_ready");
      expect(result.label).toBe("0 of 3 pods ready");
    });

    it("counts the extra pods of a rolling update", () => {
      const result = derive(
        deployment("running", [pod(), pod()], undefined, [
          { component: "app", count: 1 },
        ]),
      );
      expect(result.state).toBe("ready");
      expect(result.label).toBe("2 of 2 pods ready");
    });

    it("reads the replica count of this component only", () => {
      const result = derive(
        deployment("running", [pod()], undefined, [
          { component: "other", count: 3 },
        ]),
      );
      expect(result.state).toBe("ready");
      expect(result.label).toBe("1 of 1 pods ready");
    });

    it("counts the pods that run when the chart sets the replica count", () => {
      const result = derive(
        deployment("running", [pod()], undefined, [
          { component: "app", count: null },
        ]),
      );
      expect(result.state).toBe("ready");
      expect(result.label).toBe("1 of 1 pods ready");
    });
  });
});
