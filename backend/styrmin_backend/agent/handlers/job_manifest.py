"""The Kubernetes Job of a ``runJob`` task's command (``run_job_command`` operation)."""

from __future__ import annotations

from uuid import UUID

#: The label that ties a Job to its task.
TASK_ID_LABEL = "styrmin.io/task-id"

# Kubernetes removes a finished ``job-run-*`` Job (and its pod) this long after
# it reaches Complete/Failed, since nothing in the codebase ever deletes it
# otherwise (#634). The exact retention duration is a product decision still
# open on the issue; this value is a placeholder pending that decision.
JOB_FINISHED_TTL_SECONDS = 3600


def job_run_name(task_id: UUID) -> str:
    """The name of the Job of a ``runJob`` task, fixed so a second run finds it (FR-027)."""
    return f"job-run-{task_id}"


def build_job_manifest(
    *,
    task_id: UUID,
    runtime_class: str | None,
    env: list[dict],
    namespace: str,
    commands: list[str],
    image: str,
) -> dict:
    """The Job manifest, named ``job-run-<task_id>``."""
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "namespace": namespace,
            "name": job_run_name(task_id),
            "labels": {
                "app.kubernetes.io/managed-by": "styrmin",
                TASK_ID_LABEL: str(task_id),
            },
        },
        "spec": {
            "ttlSecondsAfterFinished": JOB_FINISHED_TTL_SECONDS,
            "template": {
                "spec": {
                    "parallelism": 1,
                    "completions": 1,
                    "restartPolicy": "Never",
                    "runtimeClassName": runtime_class if runtime_class else None,
                    "affinity": {
                        "podAffinity": {
                            "requiredDuringSchedulingIgnoredDuringExecution": [
                                {
                                    "labelSelector": {
                                        "matchLabels": {
                                            "helm.neo4j.com/pod_category": "neo4j-instance"
                                        }
                                    },
                                    "topologyKey": "kubernetes.io/hostname",
                                }
                            ]
                        }
                    },
                    "tolerations": [
                        {
                            "effect": "NoExecute",
                            "key": "node.kubernetes.io/not-ready",
                            "operator": "Exists",
                            "tolerationSeconds": 60,
                        },
                        {
                            "effect": "NoExecute",
                            "key": "node.kubernetes.io/unreachable",
                            "operator": "Exists",
                            "tolerationSeconds": 60,
                        },
                    ],
                    "containers": [
                        {
                            "name": "job",
                            "image": image,
                            # Kubernetes pulls a ``latest`` tag for each pod by default,
                            # which fails on a cluster that cannot reach the registry.
                            "imagePullPolicy": "IfNotPresent",
                            "env": env,
                            "command": commands,
                        }
                    ],
                }
            },
        },
    }
