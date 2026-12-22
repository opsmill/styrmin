"""The primitives of ``styrmin_backend.actions``, bound to the running operation (FR-008, FR-009).

The agent gives a hook these primitives in the Monty sandbox
(:mod:`styrmin_backend.agent.actions.monty_host`). Their contract is the stub
``agent/actions/sandbox_actions.pyi``. Each primitive acts on the deployment of the
running operation only, and none takes a context, an image, a namespace or a
deployment:

- ``stop_components``, ``start_components`` and ``upgrade_deployment_version``
  ask the server to start a child task with ``startAgentChildTask``, started by
  the hook step, and wait for it through ``agentTask`` for up to 900 s
  (critique E5).
- ``execute_commands`` runs commands in the Job ``<release_reference>-job``,
  built from the component profile of the selected version (research R8). It
  checks the Secrets the profile references first, and writes the Job's output
  to the hook step.
- ``get_component_images`` and ``get_component_labels`` read the profile.

The selection of ``previous`` and ``target`` is fixed for the whole operation
(FR-012, FR-013). ``previous`` is the profile of the instance that was active
when the upgrade started. ``target`` is the profile of the instance that applied
the target version in the cluster: the operation's own target instance, or the
later instance of a child task of ``stop_components`` or ``start_components``,
which applies the deployment's desired state at the target version (research
R8, the stop-then-upgrade order).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from styrmin_backend.agent import profiles
from styrmin_backend.agent.actions.monty_host import HookOutput, Primitive
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.service.kubernetes import job_logs
from styrmin_backend.agent.service.kubernetes import primitives as kubernetes
from styrmin_backend.agent.service.kubernetes import styrmin_deployment
from styrmin_backend.agent.service.kubernetes.exceptions import (
    JobFailedError,
    JobOutputUnreadableError,
)
from styrmin_backend.agent.profiles import (
    VERSIONS,
    ComponentProfile,
    InstanceProfile,
    UpgradeProfiles,
    select_component,
)
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.operator.config import LABEL_MANAGED_BY, LABEL_MANAGED_BY_VALUE
from styrmin_backend.services.exceptions import ComponentProfileNotReadyError

#: How long a primitive waits for its child task (critique E5).
CHILD_TASK_TIMEOUT_SECONDS = 900.0
CHILD_TASK_POLL_SECONDS = 2.0
#: How long ``target`` waits for the target version to be applied and its profile.
TARGET_WAIT_SECONDS = profiles.PROFILE_WAIT_TIMEOUT_SECONDS
TARGET_POLL_SECONDS = profiles.PROFILE_POLL_SECONDS

#: The child requests of ``startAgentChildTask``, by their GraphQL names.
STOP_COMPONENTS = "STOP_COMPONENTS"
START_COMPONENTS = "START_COMPONENTS"
APPLY_TARGET_VERSION = "APPLY_TARGET_VERSION"

PRIMITIVE_NAMES = (
    "stop_components",
    "start_components",
    "upgrade_deployment_version",
    "execute_commands",
    "get_component_images",
    "get_component_labels",
)


def action_job_name(release_reference: str) -> str:
    """The name of the Job of ``execute_commands``: ``<release_reference>-job``."""
    return f"{release_reference}-job"


def build_action_job(
    *,
    release_reference: str,
    namespace: str,
    profile: ComponentProfile,
    commands: list[str],
) -> dict[str, Any]:
    """The Job that runs ``commands`` as the component of ``profile``.

    The image, env, envFrom, pod labels, service account and runtime class come
    from the profile. Secret references stay references; the kubelet resolves them
    when the pod starts (FR-015). The Job ends at its first failed pod.
    """
    container: dict[str, Any] = {
        "name": kubernetes.ACTION_JOB_CONTAINER,
        "image": profile.image,
        "command": list(commands),
    }
    if profile.env:
        container["env"] = list(profile.env)
    if profile.env_from:
        container["envFrom"] = list(profile.env_from)
    pod_spec: dict[str, Any] = {"containers": [container], "restartPolicy": "Never"}
    if profile.service_account_name:
        pod_spec["serviceAccountName"] = profile.service_account_name
    if profile.runtime_class_name:
        pod_spec["runtimeClassName"] = profile.runtime_class_name
    template: dict[str, Any] = {"spec": pod_spec}
    if profile.labels:
        template["metadata"] = {"labels": dict(profile.labels)}
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": action_job_name(release_reference),
            "namespace": namespace,
            "labels": {
                LABEL_MANAGED_BY: LABEL_MANAGED_BY_VALUE,
                kubernetes.ACTION_JOB_LABEL: "true",
            },
        },
        "spec": {"backoffLimit": 0, "template": template},
    }


@dataclass
class OperationTargets:
    """What the primitives of one operation share across its hooks."""

    #: The operation's instance: the instance created, or the upgrade's target.
    instance: GlobalContext
    #: The instance active when the upgrade started; None outside an upgrade.
    previous: GlobalContext | None = None
    #: Its profile, ensured before the upgrade wrote anything (research R8).
    previous_profile: InstanceProfile | None = None
    #: Writes the target instance in the cluster when no child task did.
    apply_target: Callable[[], Awaitable[None]] | None = None
    #: True once the target version is applied in the cluster.
    target_applied: bool = False
    #: The ``target`` profile, fixed at its first selection (FR-013).
    target_profile: InstanceProfile | None = None
    #: Child tasks the hooks started, in order.
    child_tasks: list[UUID] = field(default_factory=list)

    @property
    def namespace(self) -> str:
        return self.instance.instance.namespace

    @property
    def release_reference(self) -> str:
        return self.instance.instance.release_reference

    @property
    def target_app_version(self) -> str:
        return self.instance.app.version

    @property
    def declared_components(self) -> Collection[str]:
        """The components either instance declares (FR-009, FR-014)."""
        names: set[str] = set()
        for instance in (self.instance, self.previous):
            if instance is not None and instance.components is not None:
                names |= set(instance.components.root)
        return names


class HookPrimitives:
    """The primitives of one hook, bound to its operation, its step and its output."""

    def __init__(
        self,
        context: OperationContext,
        targets: OperationTargets,
        output: HookOutput,
        *,
        hook_target_version: str | None = None,
    ) -> None:
        self._context = context
        self._targets = targets
        self._output = output
        self._hook_target_version = hook_target_version

    def mapping(self) -> dict[str, Primitive]:
        """The primitives by the names the hook imports."""
        return {name: getattr(self, name) for name in PRIMITIVE_NAMES}

    # ── child tasks ──────────────────────────────────────────────────

    async def stop_components(self, components: list[str]) -> None:
        """Disable ``components`` through a child task and wait for it."""
        if await self._child(STOP_COMPONENTS, components=self._components(components)):
            # The child applies the deployment's desired state: the target version.
            self._targets.target_applied = True

    async def start_components(self, components: list[str]) -> None:
        """Start ``components`` through a child task and wait for it."""
        if await self._child(START_COMPONENTS, components=self._components(components)):
            self._targets.target_applied = True

    async def upgrade_deployment_version(self, target_version: str) -> None:
        """Apply the target instance in the cluster, and wait until its release is ready."""
        if self._hook_target_version is None:
            raise ValueError(
                "upgrade_deployment_version can be called only in an upgrade hook"
            )
        if target_version != self._hook_target_version:
            raise ValueError(
                f"upgrade_deployment_version was called with {target_version!r}, but "
                f"the hook upgrades to {self._hook_target_version!r}"
            )
        if await self._child(APPLY_TARGET_VERSION, target_version=target_version):
            self._targets.target_applied = True
        elif not self._targets.target_applied:
            if self._targets.apply_target is None:
                raise RuntimeError("This operation cannot apply the target version")
            await self._targets.apply_target()
            self._targets.target_applied = True
        await self._target_profile()

    def _components(self, components: list[str]) -> list[str]:
        if not isinstance(components, list) or not components:
            raise ValueError("components must be a non-empty list of component names")
        declared = self._targets.declared_components
        for component in components:
            if not isinstance(component, str):
                raise ValueError("components must be a list of component names")
            if component not in declared:
                raise ValueError(_undeclared(component, declared))
        return components

    async def _child(
        self,
        kind: str,
        *,
        components: list[str] | None = None,
        target_version: str | None = None,
    ) -> bool:
        """Start a child task from the hook step; True once it succeeded, False when none started."""
        step_id = self._output.step_id
        if step_id is None:
            raise RuntimeError(
                "The hook step was not recorded, so the hook cannot start a task"
            )
        started = await self._context.client.start_child_task(
            self._context.operation_id,
            self._context.lease_id,
            step_id=step_id,
            kind=kind,
            components=components,
            target_version=target_version,
        )
        if not started.started or started.task_id is None:
            return False
        self._targets.child_tasks.append(started.task_id)
        await self._wait_for_task(started.task_id)
        return True

    async def _wait_for_task(self, task_id: UUID) -> None:
        deadline = time.monotonic() + CHILD_TASK_TIMEOUT_SECONDS
        while True:
            task = await self._context.client.get_task(
                self._context.operation_id, self._context.lease_id, task_id
            )
            if task.status == "success":
                return
            if task.status == "failed":
                raise RuntimeError(
                    f"Task {task_id} failed: {task.error or 'no error message'}"
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Task {task_id} did not end within "
                    f"{CHILD_TASK_TIMEOUT_SECONDS:g} s (status {task.status})"
                )
            await asyncio.sleep(min(CHILD_TASK_POLL_SECONDS, remaining))

    # ── profiles ─────────────────────────────────────────────────────

    async def _target_profile(self) -> InstanceProfile:
        """The profile of the instance that applied the target version, fixed once found."""
        targets = self._targets
        if targets.target_profile is not None:
            return targets.target_profile
        deadline = time.monotonic() + TARGET_WAIT_SECONDS
        instance_id = await self._applied_target_instance(deadline)
        targets.target_profile = await profiles.wait_for_profile(
            instance_id,
            timeout=max(deadline - time.monotonic(), 0.0),
            namespace=targets.namespace,
            poll_interval=TARGET_POLL_SECONDS,
        )
        return targets.target_profile

    async def _applied_target_instance(self, deadline: float) -> str:
        """The instance the StyrminDeployment holds once it is at the target version."""
        targets = self._targets
        while True:
            resource = await styrmin_deployment.read_styrmin_deployment(
                name=targets.namespace, namespace=targets.namespace
            )
            spec = (resource or {}).get("spec") or {}
            if spec.get("appVersion") == targets.target_app_version and spec.get(
                "instanceId"
            ):
                return str(spec["instanceId"])
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ComponentProfileNotReadyError(
                    f"Version {targets.target_app_version} is not applied in namespace "
                    f"{targets.namespace} after {TARGET_WAIT_SECONDS:g} s, so its "
                    "components have no profile. Call upgrade_deployment_version "
                    "before selecting the target version."
                )
            await asyncio.sleep(min(TARGET_POLL_SECONDS, remaining))

    async def _select(self, component: str, version: str) -> ComponentProfile:
        if version not in VERSIONS:
            raise ValueError(
                f"Unknown version {version!r}: select 'previous' or 'target'"
            )
        declared = self._targets.declared_components
        if not isinstance(component, str) or component not in declared:
            raise ValueError(_undeclared(component, declared))
        if version == "previous":
            if self._targets.previous_profile is None:
                raise ValueError(
                    "The previous version exists only in an upgrade hook; select 'target'"
                )
            chosen = self._targets.previous_profile
        else:
            chosen = await self._target_profile()
        return select_component(
            UpgradeProfiles(target=chosen, previous=chosen),
            component,
            version,
            declared,
        )

    # ── commands and reads ───────────────────────────────────────────

    async def execute_commands(
        self, component: str, commands: list[str], version: str = "target"
    ) -> str:
        """Run ``commands`` as ``component`` of the selected version; returns the end of the output."""
        if (
            not isinstance(commands, list)
            or not commands
            or not all(isinstance(command, str) for command in commands)
        ):
            raise ValueError("commands must be a non-empty list of strings")
        profile = await self._select(component, version)
        namespace = self._targets.namespace
        await profiles.check_secret_references(namespace, profile)
        body = build_action_job(
            release_reference=self._targets.release_reference,
            namespace=namespace,
            profile=profile,
            commands=commands,
        )

        async def record_deletion(line: str) -> None:
            self._output.append(line + "\n")
            await self._output.flush()

        try:
            await kubernetes.run_job(
                namespace=namespace, body=body, on_delete=record_deletion
            )
        except JobFailedError as exc:
            if exc.output is not None:
                self._output.append(exc.output)
                await self._output.flush()
            raise RuntimeError(str(exc)) from None
        try:
            output = await job_logs.read_job_output_tail(
                namespace=namespace,
                job_name=body["metadata"]["name"],
                container=kubernetes.ACTION_JOB_CONTAINER,
            )
        except JobOutputUnreadableError as exc:
            self._output.append(f"The output of the Job could not be read: {exc}\n")
            await self._output.flush()
            return ""
        self._output.append(output.text)
        await self._output.flush()
        return output.text

    async def get_component_images(
        self, component: str, version: str = "target"
    ) -> list[str]:
        """The images of the component's containers, the component container first."""
        return list((await self._select(component, version)).images)

    async def get_component_labels(
        self, component: str, version: str = "target"
    ) -> dict[str, str]:
        """The pod template labels of the component."""
        return dict((await self._select(component, version)).labels)


def _undeclared(component: Any, declared: Collection[str]) -> str:
    return (
        f"Component {component!r} is not declared by the driver. Declared "
        f"components: {', '.join(sorted(declared)) or 'none'}"
    )
