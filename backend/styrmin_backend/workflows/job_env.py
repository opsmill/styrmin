"""Keeps the environment values of a ``runJob`` task in a Prefect Secret block.

The same pattern as the storage location keys (ADR-074): the server saves the
values before it queues the ``run_job_command`` agent operation, the operation
keeps only the variable names, and the agent reads the values with
``agentOperationCredentials`` under its lease (critique E2). The block is named
after the task id, which nothing can rename.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from prefect.blocks.system import Secret
from prefect.client.orchestration import get_client
from prefect.exceptions import ObjectNotFound


def job_env_block_name(task_id: UUID | str) -> str:
    return f"styrmin-job-{task_id}-env"


async def save_job_env(task_id: UUID | str, env: list[dict[str, Any]]) -> None:
    """Create or replace the block that holds the task's environment values."""
    # Prefect hides a string value in API reads, but returns a dict value in plain text.
    await Secret(value=json.dumps(env)).asave(
        job_env_block_name(task_id), overwrite=True
    )


async def load_job_env(task_id: UUID | str) -> list[dict[str, Any]]:
    """Read the task's environment values from its block."""
    secret = await Secret.aload(job_env_block_name(task_id))
    env = json.loads(secret.value.get_secret_value())
    if not isinstance(env, list):
        raise ValueError(f"Block {job_env_block_name(task_id)} does not hold a list")
    return env


async def delete_job_env(task_id: UUID | str) -> None:
    """Delete the task's block, if there is one."""
    async with get_client() as client:
        try:
            document = await client.read_block_document_by_name(
                job_env_block_name(task_id),
                block_type_slug="secret",
                include_secrets=False,
            )
        except ObjectNotFound:
            return
        await client.delete_block_document(document.id)
