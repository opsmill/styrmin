"""Handler of ``create_instance``: run the setup hooks and write the StyrminDeployment.

Replaces the Prefect flow ``create_instance_crd``. The operation's arguments hold
the instance id, the hook names and the ``internal`` flag only (critique E2). The
handler fetches the instance's context and the driver version's ``actions.py``
with ``agentOperationInput`` under its lease, and runs the setup hooks in the
Monty sandbox (research R7). The order is the one of ``create_instance_crd``:

1. step ``SETUP_PRE_HOOK``, when the driver declares one;
2. step ``STYRMIN_DEPLOYMENT_WRITE``;
3. step ``SERVICE_ALIASES``, when the StyrminDeployment was written;
4. step ``SETUP_POST_HOOK``, when the driver declares one.

The operator then creates the cluster objects from the StyrminDeployment
(ADR-006).
"""

from __future__ import annotations

import logging

from styrmin_backend.agent.actions.primitives import OperationTargets
from styrmin_backend.agent.handlers.hook_steps import run_hook_step
from styrmin_backend.agent.handlers.update_instance import (
    instance_from_input,
    write_instance,
    write_service_aliases,
)
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.loop import register_handler
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    CreateInstanceArguments,
    NoResult,
)

logger = logging.getLogger(__name__)


@register_handler(AgentOperationKind.CREATE_INSTANCE)
async def create_instance(context: OperationContext) -> NoResult:
    """Run the setup hooks around the first write of the instance's StyrminDeployment."""
    arguments = context.arguments
    assert isinstance(arguments, CreateInstanceArguments)
    fetched = await context.operation_input()
    instance, sequence = instance_from_input(context, fetched)
    targets = OperationTargets(instance=instance)

    if arguments.prehook is not None:
        await run_hook_step(
            context,
            steps.SETUP_PRE_HOOK,
            arguments.prehook,
            source=fetched.actions_source,
            instance=instance,
            targets=targets,
        )

    written = await write_instance(
        context, instance, sequence, internal=arguments.internal
    )
    targets.target_applied = True
    # A later change wrote its own StyrminDeployment and service aliases.
    if written:
        logger.info(
            "StyrminDeployment created: %s/%s",
            instance.instance.namespace,
            instance.instance.release_reference,
        )
        await write_service_aliases(context, instance)

    if arguments.posthook is not None:
        await run_hook_step(
            context,
            steps.SETUP_POST_HOOK,
            arguments.posthook,
            source=fetched.actions_source,
            instance=instance,
            targets=targets,
        )
    return NoResult()
