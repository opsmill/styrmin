"""Credentials of a running agent operation, read from server-side Prefect Secret blocks.

Only two kinds have credentials, and only while the agent holds the lease
(FR-018):

- ``sync_bsl`` (``create`` and ``update_credentials``): the storage location
  keys, from the block ``styrmin-bsl-<bsl_id>-credentials`` (ADR-074).
- ``run_job_command``: the job's environment values, from the block
  ``styrmin-job-<task_id>-env``.

The values are never stored on the operation, written to a step or logged
(FR-017).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from loguru import logger

from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RunJobCommandArguments,
    SyncBslArguments,
)
from styrmin_backend.services.agent_operations.leases import kind_of, require_lease
from styrmin_backend.services.exceptions import AgentCredentialsUnavailableError
from styrmin_backend.workflows.bsl_credentials import load_bsl_credentials
from styrmin_backend.workflows.job_env import load_job_env

if TYPE_CHECKING:
    from styrmin_backend.services.unit_of_work import UnitOfWork

#: ``sync_bsl`` actions that write the keys into the cluster.
_BSL_ACTIONS_WITH_KEYS = frozenset({"create", "update_credentials"})


@dataclass(frozen=True)
class OperationCredentials:
    """``AgentOperationCredentials``. ``repr`` hides every value."""

    access_key_id: str | None = field(default=None, repr=False)
    secret_access_key: str | None = field(default=None, repr=False)
    env: list[dict[str, Any]] | None = field(default=None, repr=False)


async def get_operation_credentials(
    operation_id: UUID, lease_id: UUID, uow: UnitOfWork
) -> OperationCredentials:
    """The credentials of a running operation under its lease.

    Raises ``AgentLeaseInvalidError`` without a valid lease, and
    ``AgentCredentialsUnavailableError`` for a kind without credentials or
    when the block cannot be read.
    """
    async with uow:
        operation = await require_lease(operation_id, lease_id, uow)
        kind = kind_of(operation)
        arguments = dict(operation.arguments)
        # Release the row lock before the Prefect API call.
        await uow.commit()

    if kind is AgentOperationKind.SYNC_BSL:
        sync = SyncBslArguments.model_validate(arguments)
        if sync.action not in _BSL_ACTIONS_WITH_KEYS:
            raise AgentCredentialsUnavailableError(
                f"A sync_bsl {sync.action} operation has no credentials"
            )
        try:
            keys = await load_bsl_credentials(str(sync.bsl_id))
        except Exception as exc:
            logger.warning(
                "Cannot read the keys of storage location {} for agent operation {}: {}",
                sync.bsl_id,
                operation_id,
                type(exc).__name__,
            )
            raise AgentCredentialsUnavailableError(
                f"The keys of storage location {sync.bsl_id} cannot be read"
            ) from None
        return OperationCredentials(
            access_key_id=keys.access_key_id,
            secret_access_key=keys.secret_access_key,
        )

    if kind is AgentOperationKind.RUN_JOB_COMMAND:
        run_job = RunJobCommandArguments.model_validate(arguments)
        try:
            env = await load_job_env(run_job.task_id)
        except Exception as exc:
            logger.warning(
                "Cannot read the environment of task {} for agent operation {}: {}",
                run_job.task_id,
                operation_id,
                type(exc).__name__,
            )
            raise AgentCredentialsUnavailableError(
                f"The environment values of task {run_job.task_id} cannot be read"
            ) from None
        return OperationCredentials(env=env)

    raise AgentCredentialsUnavailableError(
        f"Agent operations of kind {kind.value} have no credentials"
    )
