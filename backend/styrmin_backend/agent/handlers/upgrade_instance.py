"""Handler of ``upgrade_instance``: run the upgrade hooks against ``previous`` and ``target``.

Replaces the Prefect flow ``upgrade_instance_crd``. The operation's arguments
hold the target and previous instance ids, the target version and the hook names
only (critique E2). The handler fetches both contexts and the driver version's
``actions.py`` with ``agentOperationInput`` under its lease.

Before it writes anything, the handler makes sure the profile of the previous
instance exists, and captures it from the live workload when it is missing
(research R8), so ``execute_commands(..., version="previous")`` runs with the
image and environment of the version that was running when the upgrade started.

Order when the driver declares an upgrade core hook (research R8,
contracts/operation-kinds.md):

1. step ``UPGRADE_PRE_HOOK``, when declared;
2. step ``UPGRADE_CORE_HOOK``. ``upgrade_deployment_version`` writes the target,
   or a child task of ``stop_components`` or ``start_components`` applies it;
3. step ``STYRMIN_DEPLOYMENT_WRITE``, when the target has not been applied yet;
4. step ``SERVICE_ALIASES``, when the target was written;
5. step ``UPGRADE_POST_HOOK``, when declared.

The target is no longer written before the hooks. The reason it was (a write at
the end would replace the later instances of the hooks' child tasks) no longer
holds: a write leaves a StyrminDeployment with a higher instance sequence
unchanged (#386, research R8 finding of T052).

Without a core hook the order is the earlier one: write, pre hook, service
aliases, post hook.
"""

from __future__ import annotations

import logging
from uuid import UUID

from styrmin_backend.agent import profiles
from styrmin_backend.agent.actions.primitives import OperationTargets
from styrmin_backend.agent.handlers.hook_steps import run_hook_step
from styrmin_backend.agent.handlers.update_instance import (
    InstanceInputMissingError,
    instance_from_input,
    write_instance,
    write_service_aliases,
)
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.loop import register_handler
from styrmin_backend.agent.service.kubernetes import primitives as kubernetes
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    HookCall,
    NoResult,
    UpgradeInstanceArguments,
)
from styrmin_backend.operator.config import CRD_GROUP, CRD_PLURAL, CRD_VERSION

logger = logging.getLogger(__name__)


async def ensure_previous_profile(
    instance_id: UUID, instance: GlobalContext
) -> profiles.InstanceProfile:
    """The stored profile of the previous instance, captured from the live workload if missing."""
    namespace = instance.instance.namespace
    stored = await profiles.read_profile(instance_id, namespace=namespace)
    if stored is not None:
        return stored
    logger.info(
        "Instance %s has no component profile; capturing it from the live workload",
        instance_id,
    )
    return await profiles.capture_profile(
        instance_id, namespace, profiles.component_workloads(instance)
    )


async def write_target(
    context: OperationContext, instance: GlobalContext, sequence: int | None
) -> bool:
    """Write the target StyrminDeployment and reset its status; False when it holds a later instance.

    The status is reset with the spec, so the previous rollout's ``Running``
    cannot set the deployment ``RUNNING``. A later instance keeps its status.
    """
    written = await write_instance(context, instance, sequence)
    if written:
        namespace = instance.instance.namespace
        await kubernetes.patch_custom_resource_status(
            plural=CRD_PLURAL,
            # The CR is named after its namespace (``build_styrmin_deployment_body``).
            reference=namespace,
            group=CRD_GROUP,
            version=CRD_VERSION,
            namespace=namespace,
            status_patch={"displayState": "Deploying", "phase": "Pending"},
        )
    return written


@register_handler(AgentOperationKind.UPGRADE_INSTANCE)
async def upgrade_instance(context: OperationContext) -> NoResult:
    """Upgrade the deployment to the target instance, running the driver's upgrade hooks."""
    arguments = context.arguments
    assert isinstance(arguments, UpgradeInstanceArguments)
    fetched = await context.operation_input()
    target, sequence = instance_from_input(context, fetched)
    if fetched.previous_instance is None:
        raise InstanceInputMissingError(
            f"agentOperationInput returned no previous instance for operation "
            f"{context.operation_id}"
        )
    previous = GlobalContext.model_validate(fetched.previous_instance)
    # Before any write: `previous` must describe the version running now.
    previous_profile = await ensure_previous_profile(
        arguments.previous_instance_id, previous
    )
    targets = OperationTargets(
        instance=target, previous=previous, previous_profile=previous_profile
    )
    written = False

    async def apply_target() -> None:
        nonlocal written
        written = await write_target(context, target, sequence)
        targets.target_applied = True

    async def hook(step: steps.StepDefinition, call: HookCall | None) -> None:
        if call is None:
            return
        await run_hook_step(
            context,
            step,
            call,
            source=fetched.actions_source,
            instance=target,
            targets=targets,
            target_version=arguments.target_version,
        )

    if arguments.corehook is None:
        await apply_target()
        await hook(steps.UPGRADE_PRE_HOOK, arguments.prehook)
        if written:
            await write_service_aliases(context, target)
        await hook(steps.UPGRADE_POST_HOOK, arguments.posthook)
        return NoResult()

    targets.apply_target = apply_target
    await hook(steps.UPGRADE_PRE_HOOK, arguments.prehook)
    await hook(steps.UPGRADE_CORE_HOOK, arguments.corehook)
    if not targets.target_applied:
        await apply_target()
    # A child task that applied a later instance wrote its own service aliases.
    if written:
        await write_service_aliases(context, target)
    await hook(steps.UPGRADE_POST_HOOK, arguments.posthook)
    logger.info(
        "Upgrade applied: %s:%s in %s",
        target.app.name,
        arguments.target_version,
        target.instance.namespace,
    )
    return NoResult()
