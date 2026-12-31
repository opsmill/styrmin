import type { PodPhase } from "@/generated/graphql";

export type PodDisplayPhase = PodPhase | "NOT_READY";

/**
 * The phase the Pods tab shows for a pod. Kubernetes keeps a pod in phase
 * RUNNING while its container restarts, for example in CrashLoopBackOff, so a
 * RUNNING pod that is not ready shows as NOT_READY instead of green.
 */
export function podDisplayPhase(pod: {
  phase: PodPhase;
  ready: boolean;
}): PodDisplayPhase {
  return pod.phase === "RUNNING" && !pod.ready ? "NOT_READY" : pod.phase;
}
