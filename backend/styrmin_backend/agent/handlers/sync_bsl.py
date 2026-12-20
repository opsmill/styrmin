"""Handler of ``sync_bsl``: create, delete or update a storage location in the cluster.

Replaces the Prefect flows ``sync-bsl-create``, ``sync-bsl-delete`` and
``sync-bsl-update-credentials``. The handler finds the Velero
BackupStorageLocation and its credentials Secret by the location's id label,
never by the location's name, which an administrator can change (ADR-073). It
reads the S3 keys with ``agentOperationCredentials`` under its lease
(ADR-074), so they are redacted from every error of the operation.

``create`` writes the credentials Secret, or updates it when it exists, so a
second run after a partial failure converges (operation-kinds.md).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from kubernetes_asyncio.client import ApiClient

from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.loop import register_handler
from styrmin_backend.agent.service.kubernetes.dependency import (
    load_kubernetes_config,
)
from styrmin_backend.agent.service.kubernetes.velero.client import VeleroClient
from styrmin_backend.agent.service.kubernetes.velero.resources import (
    VeleroBackupStorageLocation,
)
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    NoResult,
    SyncBslArguments,
)
from styrmin_backend.services.exceptions import AgentCredentialsUnavailableError

logger = logging.getLogger(__name__)


@asynccontextmanager
async def velero_client() -> AsyncIterator[VeleroClient]:
    """A Velero client on the agent's Kubernetes configuration."""
    await load_kubernetes_config()
    async with ApiClient() as api_client:
        yield VeleroClient(api_client)


async def _keys(context: OperationContext) -> tuple[str, str]:
    found = await context.credentials()
    if not found.access_key_id or not found.secret_access_key:
        raise AgentCredentialsUnavailableError(
            f"The server returned no keys for agent operation {context.operation_id}"
        )
    return found.access_key_id, found.secret_access_key


async def create(
    context: OperationContext, arguments: SyncBslArguments, velero: VeleroClient
) -> None:
    bsl_id = str(arguments.bsl_id)
    if existing := await velero.list_bsl_names(bsl_id, arguments.namespace):
        logger.info(
            "Velero BSL of location %s already exists (%s), nothing to create",
            bsl_id,
            ", ".join(existing),
        )
        return
    assert arguments.bucket and arguments.region and arguments.endpoint
    access_key_id, secret_access_key = await _keys(context)
    bsl = VeleroBackupStorageLocation(
        bsl_id=bsl_id,
        namespace=arguments.namespace,
        bucket=arguments.bucket,
        region=arguments.region,
        endpoint=arguments.endpoint,
    )
    await velero.create_bsl(
        bsl=bsl, access_key_id=access_key_id, secret_access_key=secret_access_key
    )
    logger.info("Created Velero BSL %s of location %s", bsl.name, bsl_id)


async def delete(arguments: SyncBslArguments, velero: VeleroClient) -> None:
    deleted = await velero.delete_bsl(
        bsl_id=str(arguments.bsl_id), namespace=arguments.namespace
    )
    logger.info(
        "Deleted %d Velero BSL(s) and %d credential Secret(s) of location %s",
        deleted.locations,
        deleted.secrets,
        arguments.bsl_id,
    )


async def update_credentials(
    context: OperationContext, arguments: SyncBslArguments, velero: VeleroClient
) -> None:
    access_key_id, secret_access_key = await _keys(context)
    await velero.update_bsl_secret(
        bsl_id=str(arguments.bsl_id),
        namespace=arguments.namespace,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )
    logger.info("Updated the credentials of the Velero BSL of %s", arguments.bsl_id)


@register_handler(AgentOperationKind.SYNC_BSL)
async def sync_bsl(context: OperationContext) -> NoResult:
    """Apply the storage location ``action`` to the cluster."""
    arguments = context.arguments
    assert isinstance(arguments, SyncBslArguments)
    async with velero_client() as velero:
        match arguments.action:
            case "create":
                await create(context, arguments, velero)
            case "delete":
                await delete(arguments, velero)
            case "update_credentials":
                await update_credentials(context, arguments, velero)
    return NoResult()
