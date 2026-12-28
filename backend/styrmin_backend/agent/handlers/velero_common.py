"""What the ``velero_backup`` and ``velero_restore`` handlers share.

Both kinds resume after an agent dies (research R5). A resumed run first
reports what it observes in the cluster with ``observeAgentOperation`` and
then continues from the stage the server names. The first run starts at the
first stage.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from kubernetes_asyncio.client import ApiClient

from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.service.kubernetes.dependency import (
    load_kubernetes_config,
)
from styrmin_backend.services.exceptions import RecoveryAmbiguousError


@asynccontextmanager
async def kubernetes_api() -> AsyncIterator[ApiClient]:
    """A Kubernetes API client on the agent's configuration. Replaced in tests."""
    await load_kubernetes_config()
    async with ApiClient() as api_client:
        yield api_client


async def start_stage(
    context: OperationContext,
    first_stage: str,
    observe: Callable[[], Awaitable[dict[str, Any]]],
) -> str:
    """The stage to start at: the first one, or the server's answer for a resumed run.

    Raises:
        RecoveryAmbiguousError: The server cannot tell how far the run got. It
            has already failed the operation; the handler changes nothing more.
    """
    if context.lease.attempt <= 1:
        return first_stage
    facts = await observe()
    decision = await context.observe(facts)
    if decision.continue_from is None:
        raise RecoveryAmbiguousError(decision.fail_reason or "")
    return decision.continue_from
