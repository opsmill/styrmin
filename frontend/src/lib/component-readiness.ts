import { classifyStaleness } from "./pod-staleness";

export type ComponentReadinessState =
  | "ready"
  | "not_ready"
  | "stale"
  | "failed"
  | "no_pods"
  | "disabled";

export interface ComponentReadiness {
  state: ComponentReadinessState;
  /** Explains the state, for the indicator's tooltip and accessible name. */
  label: string;
  /** Tailwind background class for the indicator dot. */
  dot: string;
}

type DeploymentLike = {
  status: string;
  components: readonly { name: string; enabled: boolean }[];
  componentReplicas: readonly { component: string; count?: number | null }[];
  podStatuses: readonly {
    componentName?: string | null;
    phase: string;
    ready: boolean;
    lastPolledAt?: string | null;
  }[];
};

const DOT: Record<ComponentReadinessState, string> = {
  ready: "bg-success",
  not_ready: "bg-warning",
  stale: "bg-warning",
  failed: "bg-destructive",
  no_pods: "bg-muted-foreground/30",
  disabled: "bg-muted-foreground/30",
};

function readiness(
  state: ComponentReadinessState,
  label: string,
): ComponentReadiness {
  return { state, label, dot: DOT[state] };
}

/**
 * The state of one component of a deployment, from the deployment's status
 * and the pods the agent reported for that component.
 *
 * A component is ready only when the deployment is running and as many pods
 * are ready as the component should run: its replica count, or more pods
 * while a rolling update runs. Pods that finished (phase SUCCEEDED or FAILED,
 * such as an evicted pod) do not count. The backend keeps the pods an agent
 * reported until its next report, so a report that is not fresh shows
 * `stale`, never `ready`.
 *
 * When the chart sets the replica count (no `count`), every pod that runs
 * must be ready, and a component with no such pod shows `no_pods`: its pods
 * may carry no `styrmin/component` label, which Styrmin sets only on the pods
 * of a Deployment or a StatefulSet. A component that the deployment does not
 * list counts as enabled, so its pods decide its state.
 */
export function deriveComponentReadiness(
  deployment: DeploymentLike,
  componentName: string,
  now: Date,
): ComponentReadiness {
  const component = deployment.components.find((c) => c.name === componentName);
  if (component?.enabled === false) return readiness("disabled", "Disabled");

  const status = deployment.status.toLowerCase();
  if (status === "failed") return readiness("failed", "Deployment failed");
  if (status === "deleted")
    return readiness("no_pods", "Deployment is deleted");
  if (status !== "running")
    return readiness("not_ready", `Deployment is ${status}`);

  const active = deployment.podStatuses.filter(
    (pod) =>
      pod.componentName === componentName &&
      pod.phase !== "SUCCEEDED" &&
      pod.phase !== "FAILED",
  );
  const fresh = active.every(
    (pod) => classifyStaleness(pod.lastPolledAt, now) === "fresh",
  );
  if (!fresh)
    return readiness("stale", "No recent pod status report from the agent");

  const replicaCount = deployment.componentReplicas.find(
    (r) => r.component === componentName,
  )?.count;
  const expected = Math.max(replicaCount ?? 0, active.length);
  if (expected === 0)
    return readiness("no_pods", "No pod reported for this component");

  const ready = active.filter((pod) => pod.ready).length;
  const label = `${ready} of ${expected} pods ready`;
  return readiness(ready === expected ? "ready" : "not_ready", label);
}
