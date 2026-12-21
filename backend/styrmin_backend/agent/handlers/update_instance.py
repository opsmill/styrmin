"""Handler of ``update_instance``: write the StyrminDeployment and the service aliases.

Replaces the Prefect flow ``update_instance_crd``. The operation's arguments
hold the instance id only (critique E2); the handler fetches the instance's
context and sequence with ``agentOperationInput`` under its lease. The
operator then reconciles the cluster objects from the StyrminDeployment
(ADR-006). Writing the same instance again is safe, so the kind fails on a
lost lease instead of resuming (research R5).
"""

from __future__ import annotations

import logging

from styrmin_backend.agent.runtime.client import AgentOperationInput
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.loop import register_handler
from styrmin_backend.agent.tasks.environment_services import (
    EnvironmentServicesReadError,
)
from styrmin_backend.agent.tasks.orchestration import (
    _build_namespace_labels,
    _write_styrmin_deployment,
)
from styrmin_backend.agent.tasks.service_aliases import (
    ServicesReader,
    apply_service_aliases_step,
)
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    NoResult,
    UpdateInstanceArguments,
)
from styrmin_backend.operator.crd.builder import build_styrmin_deployment_body
from styrmin_backend.services.exceptions import ServiceError

logger = logging.getLogger(__name__)


class InstanceInputMissingError(ServiceError):
    """The server returned no instance for an instance operation."""

    error_code = "INSTANCE_INPUT_MISSING"
    default_message = "The server returned no instance for the operation"


def agent_services_reader(context: OperationContext) -> ServicesReader:
    """Reads an environment's services with the agent client, not an action token."""

    async def read(environment_id: str) -> list[dict[str, str]]:
        try:
            return await context.client.environment_services(environment_id)
        except Exception as exc:  # noqa: BLE001 - the alias step falls back to the context
            raise EnvironmentServicesReadError(context.redact(str(exc))) from exc

    return read


async def load_instance(context: OperationContext) -> tuple[GlobalContext, int | None]:
    """The context and sequence of the operation's instance, fetched under the lease."""
    return instance_from_input(context, await context.operation_input())


def instance_from_input(
    context: OperationContext, fetched: AgentOperationInput
) -> tuple[GlobalContext, int | None]:
    """The context and sequence of the operation's instance in ``agentOperationInput``."""
    if fetched.instance is None:
        raise InstanceInputMissingError(
            f"agentOperationInput returned no instance for operation "
            f"{context.operation_id}"
        )
    return GlobalContext.model_validate(fetched.instance), fetched.instance_sequence


async def write_instance(
    context: OperationContext,
    instance_context: GlobalContext,
    instance_sequence: int | None,
    *,
    internal: bool = False,
) -> bool:
    """Write the StyrminDeployment as a step; False when it holds a later instance."""
    reporter = context.reporter
    namespace = instance_context.instance.namespace
    async with reporter.step(*steps.STYRMIN_DEPLOYMENT_WRITE) as step:
        body = build_styrmin_deployment_body(
            context=instance_context,
            release_reference=instance_context.instance.release_reference,
            namespace=namespace,
            internal=internal,
            instance_sequence=instance_sequence,
        )
        return await _write_styrmin_deployment(
            reporter,
            step,
            body=body,
            namespace=namespace,
            namespace_labels=_build_namespace_labels(instance_context),
        )


async def write_service_aliases(
    context: OperationContext, instance_context: GlobalContext
) -> None:
    """Write the service aliases as a step, reading the services with the agent client."""
    await apply_service_aliases_step(
        context.reporter,
        instance_context,
        read_services=agent_services_reader(context),
        in_flow=False,
    )


@register_handler(AgentOperationKind.UPDATE_INSTANCE)
async def update_instance(context: OperationContext) -> NoResult:
    """Update the StyrminDeployment of the instance for the operator to reconcile."""
    assert isinstance(context.arguments, UpdateInstanceArguments)
    instance_context, sequence = await load_instance(context)
    written = await write_instance(context, instance_context, sequence)
    # A later change wrote its own StyrminDeployment and service aliases.
    if written:
        await write_service_aliases(context, instance_context)
        logger.info(
            "StyrminDeployment updated: %s/%s",
            instance_context.instance.namespace,
            instance_context.instance.release_reference,
        )
    return NoResult()
