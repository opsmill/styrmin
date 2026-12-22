"""Run one driver hook as a step of an instance operation (research R7, R8).

Shared by the ``create_instance`` and ``upgrade_instance`` handlers. The hook's
function comes from the ``actions_source`` the operation fetched under its lease
(FR-029, FR-030), so the agent needs no Git checkout (FR-020). The hook runs in the
agent's Monty pool with primitives bound to the operation and to the hook step.
"""

from __future__ import annotations

from styrmin_backend.agent.actions import monty_host
from styrmin_backend.agent.actions.monty_host import HookOutput, HookRun
from styrmin_backend.agent.actions.primitives import HookPrimitives, OperationTargets
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.domain.agent_operations import HookCall
from styrmin_backend.domain.steps import StepDefinition
from styrmin_backend.services.exceptions import ActionFailedError


async def run_hook_step(
    context: OperationContext,
    step: StepDefinition,
    hook: HookCall,
    *,
    source: str | None,
    instance: GlobalContext,
    targets: OperationTargets,
    target_version: str | None = None,
) -> None:
    """Run ``hook`` as the step ``step``; the step fails with the hook's error.

    ``target_version`` is the upgrade's target version, passed to an upgrade
    hook as its second argument; a setup hook takes the context only.
    """
    async with context.reporter.step(*step) as reported:
        if not source:
            raise ActionFailedError(
                f"The driver version stores no actions.py, so hook {hook.function} of "
                f"action {hook.action_name} cannot run. Load the driver again."
            )
        output = HookOutput(context.reporter, reported.id, context.redact)
        primitives = HookPrimitives(
            context, targets, output, hook_target_version=target_version
        )
        host = await monty_host.shared_monty_host()
        await host.run_hook(
            HookRun(
                action_name=hook.action_name,
                function=hook.function,
                source=source,
                context=instance,
                output=output,
                primitives=primitives.mapping(),
                target_version=target_version,
                redact=context.redact,
            )
        )
