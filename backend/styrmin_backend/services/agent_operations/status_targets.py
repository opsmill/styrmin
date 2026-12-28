"""The deployments the agent's status reporter watches (issue #396).

Replaces the agent's read of ``Query.environments``: the agent gets each live
deployment's id, status and active instance, and nothing else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from styrmin_backend.domain.models import DeploymentStatusTarget
    from styrmin_backend.services.unit_of_work import UnitOfWork


async def list_agent_deployments(uow: UnitOfWork) -> list[DeploymentStatusTarget]:
    """Every live deployment, internal ones included."""
    async with uow:
        return await uow.deployments.list_live_status_targets()
