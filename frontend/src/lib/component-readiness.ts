export type ComponentReadinessState =
  | "ready"
  | "not_ready"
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
  podStatuses: readonly {
    componentName?: string | null;
    phase: string;
    ready: boolean;
  }[];
};

const DOT: Record<ComponentReadinessState, string> = {
  ready: "bg-success",
  not_ready: "bg-warning",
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
 * A component is ready only when the deployment is running and every pod of
 * the component that has not finished (phase other than SUCCEEDED or FAILED,
 * such as an evicted pod) is ready. A component with no such pod shows
 * `no_pods`, never `ready`: a component stopped to zero replicas, or one whose
 * pods carry no `styrmin/component` label, which Styrmin sets only on the pods
 * of a Deployment or a StatefulSet. A component that the deployment does not
 * list counts as enabled, so its pods decide its state.
 */
export function deriveComponentReadiness(
  deployment: DeploymentLike,
  componentName: string,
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
  if (active.length === 0)
    return readiness("no_pods", "No pod reported for this component");

  const ready = active.filter((pod) => pod.ready).length;
  const label = `${ready} of ${active.length} pods ready`;
  return readiness(ready === active.length ? "ready" : "not_ready", label);
}
