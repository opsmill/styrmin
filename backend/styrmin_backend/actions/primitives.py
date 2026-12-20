"""Primitives for Styrmin component lifecycle and command execution.

This module provides core task primitives for the Styrmin platform, enabling the starting and stopping
of deployment components and the execution of arbitrary commands as Kubernetes jobs. These tasks are
designed to be orchestrated within Prefect flows and interact with the Styrmin backend and Kubernetes
infrastructure using the provided global context.

Key functionalities:
- Start or stop specified deployment components via GraphQL mutations to the Styrmin backend.
- Execute custom shell commands as Kubernetes jobs within the deployment's namespace.

Context: Those primitives are intended to be exposed to the developer of a driver to pilot Styrmin
features during an application upgrade. Their API calls authenticate with the short-lived token
that the reconcile passes to each action in ``STYRMIN_TOKEN`` (ADR-059).
"""

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from loguru import logger
from prefect import task

from styrmin_backend import config
from styrmin_backend.agent.service.kubernetes.exceptions import JobFailedError
from styrmin_backend.agent.service.kubernetes.primitives import (
    ACTION_JOB_CONTAINER,
    ACTION_JOB_LABEL,
    get_component_env,
    get_component_images as _k8s_get_component_images,
    get_component_labels as _k8s_get_component_labels,
    run_job,
)
from styrmin_backend.agent.steps.legacy_reporter import (
    LegacyStepReporter,
    uuid_from_env,
)
from styrmin_backend.agent.tasks.utils import STEP_ID_ENV, log_in_run
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.services.component_container.overrides import (
    applicable_overrides,
)

_GRAPHQL_DIR = Path(__file__).resolve().parent


def _load_query(name: str) -> str:
    return (_GRAPHQL_DIR / f"{name}.graphql").read_text()


def _api_client() -> httpx.AsyncClient:
    """Client authenticated with the token the reconcile passed to this action (ADR-059)."""
    token = config.SETTINGS.agent.api_token
    return httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token.get_secret_value()}"}
        if token
        else None
    )


async def _execute(
    client: httpx.AsyncClient, operation: str, variables: dict[str, Any]
) -> dict[str, Any]:
    """Run a GraphQL operation and return its ``data``; raise on GraphQL errors."""
    response = await client.post(
        config.SETTINGS.url.graphql,
        json={"query": _load_query(operation), "variables": variables},
    )
    data = response.json()
    if errors := data.get("errors"):
        raise RuntimeError(f"GraphQL error: {errors[0].get('message', errors)}")
    return data.get("data") or {}


async def _wait_for_task(
    client: httpx.AsyncClient,
    task_id: str,
    timeout: float = 300.0,
    poll_interval: float = 5.0,
) -> None:
    """Poll a task until it reaches a terminal state (success/failed)."""
    start = time.time()
    while time.time() - start < timeout:
        data = await _execute(client, "get_task", {"taskId": task_id})
        task_data = data.get("task") or {}
        status = task_data.get("status")
        logger.info(f"Task {task_id} status: {status}")
        if status == "success":
            return
        if status == "failed":
            raise RuntimeError(f"Task {task_id} failed: {task_data.get('message')}")
        await asyncio.sleep(poll_interval)
    raise TimeoutError(f"Task {task_id} did not complete within {timeout}s")


async def _run_task_mutation(
    operation: str, field: str, variables: dict[str, Any]
) -> None:
    """Run a mutation that returns a Task, then wait for that task to finish.

    The task is linked to the hook step that runs this action (``STYRMIN_STEP_ID``),
    so the hook's task lists it among its started tasks (019 research D12).
    """
    step_id = uuid_from_env(STEP_ID_ENV)
    variables = {
        **variables,
        "startedByStepId": str(step_id) if step_id is not None else None,
    }
    async with _api_client() as client:
        data = await _execute(client, operation, variables)
        if task_data := data.get(field):
            await _wait_for_task(client, task_data["id"])


@task(task_run_name="Stop Components {components}")
async def stop_components(components: list[str], context: GlobalContext) -> None:
    """Stop the specified components in the given context.

    Args:
        components (list[str]): A list of component names to stop.
        context (GlobalContext): The global context object.

    Raises:
        ValueError: If a component is not found in the context.
    """
    if context.components is None:
        raise ValueError("No components found in the context.")

    await _run_task_mutation(
        "stop_components",
        "stopComponents",
        {
            "deploymentId": str(context.instance.deployment_id),
            "components": components,
        },
    )


@task(task_run_name="Start Components {components}")
async def start_components(components: list[str], context: GlobalContext) -> None:
    """Start the specified components in the given context.

    Args:
        components (list[str]): A list of component names to start.
        context (GlobalContext): The global context object.

    Raises:
        ValueError: If a component is not found in the context.
    """
    if context.components is None:
        raise ValueError("No components found in the context.")

    await _run_task_mutation(
        "start_components",
        "startComponents",
        {
            "deploymentId": str(context.instance.deployment_id),
            "components": components,
        },
    )


def _validate_component(component_name: str, context: GlobalContext) -> str:
    """Validate a component exists and return its label selector.

    Args:
        component_name: The component name to validate.
        context: The global context object.

    Returns:
        The label selector string for the component.

    Raises:
        ValueError: If components are missing or the component is not found.
    """
    if context.components is None:
        raise ValueError("No components found in the context.")
    if component_name not in context.components:
        raise ValueError(
            f"Component '{component_name}' not found in context.components."
        )
    return context.components[component_name].config.identifier.label.label_selectable()


def _with_env_vars(env: list[dict], env_vars: dict[str, str]) -> list[dict]:
    """Set ``env_vars`` on env read from a workload, replacing same-name entries.

    The workload may not run the action's instance yet, so env vars added or changed with
    the version change are missing from it (#431). An env var removed with that change
    stays: nothing tells it apart from a chart env var.
    """
    merged = [
        {"name": entry["name"], "value": env_vars[entry["name"]]}
        if entry.get("name") in env_vars
        else entry
        for entry in env
    ]
    present = {entry.get("name") for entry in env}
    merged.extend(
        {"name": name, "value": value}
        for name, value in env_vars.items()
        if name not in present
    )
    return merged


@task(task_run_name="Get Component Labels {component}")
async def get_component_labels(
    component: str, context: GlobalContext
) -> dict[str, str]:
    """Get the pod template labels from a component's Deployment or StatefulSet.

    Args:
        component: The component name (e.g., "server").
        context: The global context object.

    Returns:
        Dict of label key-value pairs from the pod template metadata.
    """
    label_selector = _validate_component(component, context)
    return await _k8s_get_component_labels(
        namespace=context.instance.namespace,
        label_selector=label_selector,
    )


@task(task_run_name="Get Component Images {component}")
async def get_component_images(component: str, context: GlobalContext) -> list[str]:
    """Get the container images from a component's Deployment or StatefulSet.

    Returns images from all containers in the pod template spec. When the
    component declares a component container present in the pod template, its
    image is element 0; the others keep their pod-template order. When an image
    override applies in ``context``, element 0 is that override with
    ``{{ app.version }}`` set to the context's application version, even if the
    workload does not run it yet.

    Args:
        component: The component name (e.g., "server").
        context: The global context object.

    Returns:
        List of container image strings.
    """
    label_selector = _validate_component(component, context)
    assert context.components is not None  # checked by _validate_component
    component_ctx = context.components[component]
    images = await _k8s_get_component_images(
        namespace=context.instance.namespace,
        label_selector=label_selector,
        container=component_ctx.config.container,
    )
    # The context is the instance this action runs for: an override set with the
    # version change may not have reached the workload yet (#431).
    override = applicable_overrides(component, component_ctx, context.app.version).image
    if override is None:
        return images
    return [override, *images[1:]]


@task(task_run_name="Execute Commands {commands}")
async def execute_commands(
    commands: list[str],
    image: str,
    context: GlobalContext,
    env_from_component: str | None = None,
    labels_from_component: str | None = None,
) -> None:
    """
    Executes a list of commands as kubernetes job with the given context.

    The Job is named ``<release reference>-job`` in the deployment's namespace,
    has the label ``styrmin.io/action-job=true``, and ends at its first failed
    pod (``backoffLimit: 0``). The Job of an earlier call on the same
    deployment, which stays in the cluster after it ends, is deleted with its
    pods before the new Job is created (``run_job``); a line on the hook step
    that runs this action (``STYRMIN_STEP_ID``) names it. A Job of that name
    that is still running is never deleted.

    Args:
        commands (list[str]): A list of commands to execute.
        image (str): The container image to use for the job.
        context (GlobalContext): The global context object.
        env_from_component (str | None): Name of a component whose environment variables
            should be copied into the job. The component's Deployment or StatefulSet is
            looked up by label selector, and env/envFrom are extracted from its component
            container (else its first container), then the env vars that apply in
            ``context`` are set on top. Works even when the component is scaled to 0
            replicas.
        labels_from_component (str | None): Name of a component whose pod template labels
            should be copied onto the job's pods. Useful for network policy compatibility.

    Raises:
        ValueError: If a component is not found or no matching K8s resource exists.
        JobFailedError: If the Job fails. The end of its output is first recorded
            on the hook step that runs this action (``STYRMIN_STEP_ID``).
        JobStillRunningError: If the Job of an earlier call has not ended, for
            example because another change of the deployment runs its action.
        JobNotFromActionError: If a Job of the same name exists that no driver
            action created.
        JobNotDeletedError: If the Job of an earlier call is not deleted in time.
        JobAlreadyExistsError: If another Job of the same name is created after
            the Job of the earlier call is deleted.
        JobDeletedError: If the Job is deleted before it ends.
    """
    container_spec: dict = {
        "name": ACTION_JOB_CONTAINER,
        "image": image,
        "command": commands,
    }

    template_metadata: dict = {}

    if env_from_component:
        label_selector = _validate_component(env_from_component, context)
        assert context.components is not None  # checked by _validate_component
        component_ctx = context.components[env_from_component]
        env, env_from = await get_component_env(
            namespace=context.instance.namespace,
            label_selector=label_selector,
            container=component_ctx.config.container,
        )
        overrides = applicable_overrides(
            env_from_component, component_ctx, context.app.version
        )
        env = _with_env_vars(env, overrides.env)

        if env:
            container_spec["env"] = env
        if env_from:
            container_spec["envFrom"] = env_from

    if labels_from_component:
        label_selector = _validate_component(labels_from_component, context)
        labels = await _k8s_get_component_labels(
            namespace=context.instance.namespace,
            label_selector=label_selector,
        )
        if labels:
            template_metadata["labels"] = labels

    body: dict = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": f"{context.instance.release_reference}-job",
            "namespace": context.instance.namespace,
            "labels": {
                "app.kubernetes.io/managed-by": "styrmin",
                ACTION_JOB_LABEL: "true",
            },
        },
        "spec": {
            # ``run_job`` reports the first failed pod as the Job's failure, so
            # the Job ends there instead of starting more pods nobody waits for.
            "backoffLimit": 0,
            "template": {
                "spec": {
                    "containers": [container_spec],
                    "restartPolicy": "Never",
                }
            },
        },
    }

    if template_metadata:
        body["spec"]["template"]["metadata"] = template_metadata

    reporter = LegacyStepReporter.from_env()

    async def record_deletion(line: str) -> None:
        # The wait for the deletion can last minutes; the hook step says why.
        log_in_run(logging.INFO, line)
        await reporter.record_output(reporter.step_id, line, truncated=False)

    try:
        await run_job(
            namespace=context.instance.namespace,
            body=body,
            on_delete=record_deletion,
        )
    except JobFailedError as exc:
        if exc.output is not None:
            await reporter.record_output(reporter.step_id, exc.output, exc.truncated)
        raise


@task(task_run_name="Upgrade Deployment Version to {target_version}")
async def upgrade_deployment_version(
    target_version: str, context: GlobalContext
) -> None:
    """Upgrade a deployment to a new application version.

    Args:
        target_version (str): The target application version to upgrade to.
        context (GlobalContext): The global context object.

    Raises:
        ValueError: If the upgrade fails.
    """
    await _run_task_mutation(
        "update_deployment_version",
        "updateDeploymentVersion",
        {
            "deploymentId": str(context.instance.deployment_id),
            "version": target_version,
        },
    )
