"""Credentials of a running agent operation, read from Styrmin's database.

Only two kinds have credentials, and only while the agent holds the lease
(FR-018):

- ``sync_bsl`` (``create`` and ``update_credentials``): the keys of the storage
  location.
- ``run_job_command``: the environment values of the ``runJob`` task, kept until
  the task ends.

The values are never stored on the operation, written to a step or logged
(FR-017).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RunJobCommandArguments,
    SyncBslArguments,
)
from styrmin_backend.services.agent_operations.leases import require_lease
from styrmin_backend.services.exceptions import AgentCredentialsUnavailableError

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
    operation_id: UUID, attempt: int, uow: UnitOfWork
) -> OperationCredentials:
    """The credentials of a running operation.

    Raises:
        AgentLeaseInvalidError: The agent does not execute this attempt.
        AgentCredentialsUnavailableError: The kind has no credentials, or their
            record no longer exists.
    """
    async with uow:
        operation = await require_lease(operation_id, attempt, uow)
        if operation.kind is AgentOperationKind.SYNC_BSL:
            sync = SyncBslArguments.model_validate(operation.arguments)
            if sync.action not in _BSL_ACTIONS_WITH_KEYS:
                raise AgentCredentialsUnavailableError(
                    f"A sync_bsl {sync.action} operation has no credentials"
                )
            location = await uow.backup_storage_locations.get(sync.bsl_id)
            if location is None:
                raise AgentCredentialsUnavailableError(
                    f"The keys of storage location {sync.bsl_id} cannot be read"
                )
            credentials = OperationCredentials(
                access_key_id=location.access_key_id,
                secret_access_key=location.secret_access_key,
            )
        elif operation.kind is AgentOperationKind.RUN_JOB_COMMAND:
            run_job = RunJobCommandArguments.model_validate(operation.arguments)
            env = await uow.job_environments.get(run_job.task_id)
            if env is None:
                raise AgentCredentialsUnavailableError(
                    f"The environment values of task {run_job.task_id} cannot be read"
                )
            credentials = OperationCredentials(env=env)
        else:
            raise AgentCredentialsUnavailableError(
                f"Agent operations of kind {operation.kind.value} have no credentials"
            )
        await uow.commit()
        return credentials
