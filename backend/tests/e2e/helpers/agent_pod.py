"""Helpers that act on the agent pod and the database of an E2E install.

Run a command in the agent container, change the agent's settings for one test,
and read the Stafett runs of the agent's operations.
"""

from __future__ import annotations

import subprocess
import time

STYRMIN_NAMESPACE = "styrmin"
AGENT_SELECTOR = "app.kubernetes.io/component=agent"
AGENT_CONTAINER = "agent"
#: The agent Deployment that the styrmin chart installs for the release ``styrmin``.
AGENT_DEPLOYMENT = "styrmin-styrmin-agent-agent"


def kubectl(kubeconfig_path: str, *args: str, stdin: str | None = None) -> str:
    """Run ``kubectl`` against the E2E cluster; return stdout, raise on failure."""
    result = subprocess.run(
        ["kubectl", "--kubeconfig", kubeconfig_path, *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"kubectl {' '.join(args)} failed ({result.returncode}): {result.stderr}"
        )
    return result.stdout


def agent_pod_name(kubeconfig_path: str) -> str:
    """The name of the running agent pod (exactly one is expected)."""
    names = kubectl(
        kubeconfig_path,
        "get",
        "pods",
        "-n",
        STYRMIN_NAMESPACE,
        "-l",
        AGENT_SELECTOR,
        "--field-selector=status.phase=Running",
        "-o",
        "jsonpath={.items[*].metadata.name}",
    ).split()
    assert len(names) == 1, f"expected one running agent pod, found {names}"
    return names[0]


def agent_exec(
    kubeconfig_path: str, pod: str, *command: str, stdin: str | None = None
) -> str:
    """Run ``command`` in the agent container of ``pod``; return stdout."""
    args = ["exec", "-n", STYRMIN_NAMESPACE, "-c", AGENT_CONTAINER]
    if stdin is not None:
        args.append("-i")
    return kubectl(kubeconfig_path, *args, pod, "--", *command, stdin=stdin)


# ---------------------------------------------------------------------------
# Agent settings
# ---------------------------------------------------------------------------


def agent_env(kubeconfig_path: str) -> dict[str, str]:
    """The literal environment values of the agent container in the Deployment."""
    import json

    deployment = json.loads(
        kubectl(
            kubeconfig_path,
            "get",
            "deployment",
            "-n",
            STYRMIN_NAMESPACE,
            AGENT_DEPLOYMENT,
            "-o",
            "json",
        )
    )
    (container,) = [
        c
        for c in deployment["spec"]["template"]["spec"]["containers"]
        if c["name"] == AGENT_CONTAINER
    ]
    return {
        entry["name"]: entry.get("value", "")
        for entry in container.get("env", [])
        if "value" in entry
    }


def set_agent_env(kubeconfig_path: str, name: str, value: str) -> None:
    """Set one environment value of the agent and wait for the new agent pod.

    The Deployment rolls out a new pod; the old one ends after its grace
    period. Returns once exactly one agent pod runs and it is ready.
    """
    kubectl(
        kubeconfig_path,
        "set",
        "env",
        "-n",
        STYRMIN_NAMESPACE,
        f"deployment/{AGENT_DEPLOYMENT}",
        "-c",
        AGENT_CONTAINER,
        f"{name}={value}",
    )
    kubectl(
        kubeconfig_path,
        "rollout",
        "status",
        "-n",
        STYRMIN_NAMESPACE,
        f"deployment/{AGENT_DEPLOYMENT}",
        "--timeout=300s",
    )
    deadline = time.monotonic() + 180
    while True:
        names = kubectl(
            kubeconfig_path,
            "get",
            "pods",
            "-n",
            STYRMIN_NAMESPACE,
            "-l",
            AGENT_SELECTOR,
            "-o",
            "jsonpath={.items[*].metadata.name}",
        ).split()
        if len(names) == 1:
            return
        assert time.monotonic() < deadline, f"old agent pod still present: {names}"
        time.sleep(2)


# ---------------------------------------------------------------------------
# Styrmin database
# ---------------------------------------------------------------------------

POSTGRES_POD = "styrmin-postgresql-0"


def psql(kubeconfig_path: str, sql: str) -> list[list[str]]:
    """Run ``sql`` in the Styrmin database; one list of columns per row."""
    output = kubectl(
        kubeconfig_path,
        "exec",
        "-n",
        STYRMIN_NAMESPACE,
        POSTGRES_POD,
        "--",
        "sh",
        "-c",
        'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" psql -U "$POSTGRES_USER" '
        '-d "$POSTGRES_DATABASE" -At -F "|" -c "$0"',
        sql,
    )
    return [line.split("|") for line in output.splitlines() if line]


def workflow_runs(kubeconfig_path: str, where: str) -> list[dict[str, str]]:
    """The Stafett runs that match the SQL condition ``where``, oldest first."""
    columns = {
        "id": "id",
        "task": "task",
        "state": "state",
        "attempt": "attempt",
        "stage": "coalesce(checkpoint->>'stage', '')",
        "error": "coalesce(error->>'type', '')",
        "started_at": "coalesce(extract(epoch FROM started_at)::text, '')",
        "finished_at": "coalesce(extract(epoch FROM finished_at)::text, '')",
        "work_id": "coalesce(inputs->'parent'->>'task_id', "
        "inputs->'parent'->>'backup_id', inputs->'parent'->>'restore_id', '')",
    }
    rows = psql(
        kubeconfig_path,
        f"SELECT {', '.join(columns.values())} FROM stafett_runs "
        f"WHERE {where} ORDER BY created_at",
    )
    return [dict(zip(columns, row, strict=True)) for row in rows]


def agent_operations(
    kubeconfig_path: str, parent_column: str, parent_id: str
) -> list[dict[str, str]]:
    """The agent operations of a task, backup or restore, oldest first.

    ``parent_column`` is ``task_id``, ``backup_id`` or ``restore_id``.
    """
    return workflow_runs(
        kubeconfig_path, f"inputs->'parent'->>'{parent_column}' = '{parent_id}'"
    )
