"""Kinds, arguments, results, checkpoints and recovery of agent operations.

The server and the agent share these models. The server validates the
arguments when it creates an operation and the result when the agent completes
it; the agent validates the arguments when it claims the operation. See
``specs/agent-without-prefect/contracts/operation-kinds.md``.

Arguments hold only ids and non-sensitive values (FR-017, critique E2). They
never hold an instance context, a custom resource body, hook source, parameter
values or environment values: the agent fetches those under its lease.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


#: Header that every agent request carries, and the protocol version this
#: release speaks (research R12). The server checks it in
#: ``styrmin_backend.api.auth.agent_protocol``; the agent sends it.
AGENT_PROTOCOL_HEADER = "X-Styrmin-Agent-Protocol"
AGENT_PROTOCOL_VERSION = "1"


class AgentOperationKind(str, Enum):
    CREATE_INSTANCE = "create_instance"
    UPDATE_INSTANCE = "update_instance"
    UPGRADE_INSTANCE = "upgrade_instance"
    RUN_JOB_COMMAND = "run_job_command"
    VELERO_BACKUP = "velero_backup"
    VELERO_RESTORE = "velero_restore"
    SYNC_BSL = "sync_bsl"


class AgentOperationStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


TERMINAL_AGENT_OPERATION_STATUSES = frozenset(
    {AgentOperationStatus.SUCCEEDED, AgentOperationStatus.FAILED}
)


class AgentOperationRecovery(str, Enum):
    """What happens when the lease of a running operation expires (research R5).

    ``fail``: the operation fails with ``AGENT_LOST``.
    ``resume``: the operation returns to ``pending`` with ``attempt + 1`` and
    keeps its last checkpoint, up to the attempt limit.
    """

    FAIL = "fail"
    RESUME = "resume"


class AgentOperationErrorCode(str, Enum):
    """Error codes the server or the agent sets on a failed operation."""

    AGENT_LOST = "AGENT_LOST"
    AGENT_UNAVAILABLE = "AGENT_UNAVAILABLE"
    PARENT_ENDED = "PARENT_ENDED"
    RECOVERY_AMBIGUOUS = "RECOVERY_AMBIGUOUS"
    ACTION_LIMIT_EXCEEDED = "ACTION_LIMIT_EXCEEDED"
    ACTION_REFUSED = "ACTION_REFUSED"
    AGENT_CUTOVER = "AGENT_CUTOVER"
    HANDLER_ERROR = "HANDLER_ERROR"
    #: The server refused the result the agent completed the operation with.
    INVALID_RESULT = "INVALID_RESULT"


#: Recovery class of each kind, fixed at creation (research R5). The brief allows
#: automatic resumption only for backups and restores.
RECOVERY_BY_KIND: dict[AgentOperationKind, AgentOperationRecovery] = {
    AgentOperationKind.CREATE_INSTANCE: AgentOperationRecovery.FAIL,
    AgentOperationKind.UPDATE_INSTANCE: AgentOperationRecovery.FAIL,
    AgentOperationKind.UPGRADE_INSTANCE: AgentOperationRecovery.FAIL,
    AgentOperationKind.RUN_JOB_COMMAND: AgentOperationRecovery.FAIL,
    AgentOperationKind.VELERO_BACKUP: AgentOperationRecovery.RESUME,
    AgentOperationKind.VELERO_RESTORE: AgentOperationRecovery.RESUME,
    AgentOperationKind.SYNC_BSL: AgentOperationRecovery.FAIL,
}

#: An operation runs at most this many times, counting the first run.
MAX_ATTEMPTS = 3


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------------------
# Arguments and results
# ---------------------------------------------------------------------------


class HookCall(_Strict):
    """A driver hook: the action that declares it and the function to run."""

    action_name: str
    function: str


class NoResult(_Strict):
    """The result of a kind that returns nothing."""


class CreateInstanceArguments(_Strict):
    instance_id: UUID
    prehook: HookCall | None = None
    posthook: HookCall | None = None
    internal: bool = False


class UpdateInstanceArguments(_Strict):
    instance_id: UUID


class UpgradeInstanceArguments(_Strict):
    #: The target instance.
    instance_id: UUID
    #: The instance active when the upgrade started.
    previous_instance_id: UUID
    target_version: str
    prehook: HookCall | None = None
    corehook: HookCall | None = None
    posthook: HookCall | None = None


class RunJobCommandArguments(_Strict):
    task_id: UUID
    namespace: str
    image: str
    commands: list[str]
    runtime_class: str | None = None
    #: Names only. The values come from ``agentOperationCredentials``.
    env_names: list[str] = Field(default_factory=list)


class VeleroBackupArguments(_Strict):
    backup_id: UUID
    velero_backup_name: str
    velero_namespace: str
    #: Seconds.
    timeout: int = 3600
    components: list[str] = Field(default_factory=list)
    #: ``None`` uses Velero's default location.
    bsl_id: UUID | None = None


class VeleroBackupResult(_Strict):
    volume_bytes: int | None = None
    phase: str
    failure_reason: str | None = None
    expiration: str | None = None


class VeleroRestoreArguments(_Strict):
    restore_id: UUID
    velero_restore_name: str
    velero_namespace: str
    target_namespace: str
    #: Seconds.
    timeout: int = 7200
    restored_crd_name: str | None = None
    in_place: bool = True


class VeleroRestoreResult(_Strict):
    phase: str
    failure_reason: str | None = None
    recovered: bool = False
    recovery_error: str | None = None
    aliases_error: str | None = None


class SyncBslArguments(_Strict):
    action: Literal["create", "delete", "update_credentials"]
    bsl_id: UUID
    namespace: str
    bucket: str | None = None
    region: str | None = None
    endpoint: str | None = None

    @model_validator(mode="after")
    def _location_for_create(self) -> SyncBslArguments:
        if self.action == "create" and not (
            self.bucket and self.region and self.endpoint
        ):
            raise ValueError("sync_bsl create needs bucket, region and endpoint")
        return self


ARGUMENTS_MODELS: dict[AgentOperationKind, type[BaseModel]] = {
    AgentOperationKind.CREATE_INSTANCE: CreateInstanceArguments,
    AgentOperationKind.UPDATE_INSTANCE: UpdateInstanceArguments,
    AgentOperationKind.UPGRADE_INSTANCE: UpgradeInstanceArguments,
    AgentOperationKind.RUN_JOB_COMMAND: RunJobCommandArguments,
    AgentOperationKind.VELERO_BACKUP: VeleroBackupArguments,
    AgentOperationKind.VELERO_RESTORE: VeleroRestoreArguments,
    AgentOperationKind.SYNC_BSL: SyncBslArguments,
}

RESULT_MODELS: dict[AgentOperationKind, type[BaseModel]] = {
    AgentOperationKind.CREATE_INSTANCE: NoResult,
    AgentOperationKind.UPDATE_INSTANCE: NoResult,
    AgentOperationKind.UPGRADE_INSTANCE: NoResult,
    AgentOperationKind.RUN_JOB_COMMAND: NoResult,
    AgentOperationKind.VELERO_BACKUP: VeleroBackupResult,
    AgentOperationKind.VELERO_RESTORE: VeleroRestoreResult,
    AgentOperationKind.SYNC_BSL: NoResult,
}


def validate_arguments(kind: AgentOperationKind, arguments: Any) -> dict[str, Any]:
    """Validate ``arguments`` against the kind's model and return them as JSON."""
    return ARGUMENTS_MODELS[kind].model_validate(arguments).model_dump(mode="json")


def validate_result(kind: AgentOperationKind, result: Any) -> dict[str, Any]:
    """Validate ``result`` against the kind's model and return it as JSON."""
    return RESULT_MODELS[kind].model_validate(result or {}).model_dump(mode="json")


# ---------------------------------------------------------------------------
# Checkpoints (resumable kinds)
# ---------------------------------------------------------------------------


class VeleroBackupCheckpoint(str, Enum):
    """Checkpoints of ``velero_backup``, in order. Written ahead of the work."""

    BACKUP_CREATE_REQUESTED = "backup_create_requested"
    BACKUP_CREATED = "backup_created"
    BACKUP_TERMINAL = "backup_terminal"


class VeleroRestoreCheckpoint(str, Enum):
    """Checkpoints of ``velero_restore``, in order. Written ahead of the work."""

    NAMESPACE_DELETE_REQUESTED = "namespace_delete_requested"
    NAMESPACE_DELETED = "namespace_deleted"
    RESTORE_CREATE_REQUESTED = "restore_create_requested"
    RESTORE_CREATED = "restore_created"
    RESTORE_TERMINAL = "restore_terminal"
    FINALIZE_REQUESTED = "finalize_requested"
    FINALIZED = "finalized"


CHECKPOINTS_BY_KIND: dict[AgentOperationKind, tuple[str, ...]] = {
    AgentOperationKind.VELERO_BACKUP: tuple(c.value for c in VeleroBackupCheckpoint),
    AgentOperationKind.VELERO_RESTORE: tuple(c.value for c in VeleroRestoreCheckpoint),
}


def checkpoints_for(kind: AgentOperationKind) -> tuple[str, ...]:
    """The checkpoint names of ``kind``, in order. Empty for a kind that is not resumable."""
    return CHECKPOINTS_BY_KIND.get(kind, ())


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


class VeleroBackupObservation(_Strict):
    """What the agent reads from the cluster when it resumes a ``velero_backup``."""

    kind: Literal[AgentOperationKind.VELERO_BACKUP] = AgentOperationKind.VELERO_BACKUP
    #: A Velero Backup labelled ``styrmin.io/backup-id`` with the stored name exists.
    backup_present: bool
    backup_phase: str | None = None


class VeleroRestoreObservation(_Strict):
    """What the agent reads from the cluster when it resumes a ``velero_restore``."""

    kind: Literal[AgentOperationKind.VELERO_RESTORE] = AgentOperationKind.VELERO_RESTORE
    namespace_present: bool
    namespace_terminating: bool = False
    #: A Velero Restore labelled ``styrmin.io/restore-id`` with the stored name exists.
    restore_present: bool
    restore_phase: str | None = None
    #: The status phase of the restored ``StyrminDeployment``, when present.
    styrmin_deployment_phase: str | None = None


#: The facts an agent reports for a resumed operation (research R5).
RecoveryObservation = VeleroBackupObservation | VeleroRestoreObservation


class RecoveryDecision(_Strict):
    """The server's decision for a resumed operation. Exactly one field is set."""

    continue_from: str | None = None
    fail: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> RecoveryDecision:
        if (self.continue_from is None) == (self.fail is None):
            raise ValueError("A recovery decision continues or fails, not both")
        return self

    @classmethod
    def continue_at(cls, stage: str) -> RecoveryDecision:
        return cls(continue_from=stage)

    @classmethod
    def fail_with(cls, reason: str) -> RecoveryDecision:
        return cls(fail=reason)
