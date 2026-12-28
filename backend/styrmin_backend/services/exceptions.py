from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from styrmin_sdk.driver_format.errors import (
    CONTAINER_OVERRIDES_MIGRATION_GUIDE_URL as CONTAINER_OVERRIDES_MIGRATION_GUIDE_URL,
    ENV_VARS_MIGRATION_GUIDE_URL as ENV_VARS_MIGRATION_GUIDE_URL,
    RetiredTemplateFilter as RetiredTemplateFilter,
    RetiredTemplateFilterError as RetiredTemplateFilterError,
    ServiceError,
    UnknownComponentInConfigError as UnknownComponentInConfigError,
    retired_filter_load_message as retired_filter_load_message,
)


class NoInstanceError(ServiceError):
    """The application instance was not found."""

    error_code = "NOT_FOUND"
    default_message = "Application instance not found"


class InvalidCredentialsError(ServiceError):
    """Authentication failed: nonexistent user, wrong password, or deactivated account."""

    error_code = "INVALID_CREDENTIALS"
    default_message = "Invalid credentials"


class PasswordPolicyError(ServiceError):
    """Password fails the length policy (12-256 chars)."""

    error_code = "VALIDATION_ERROR"
    default_message = "Password does not meet the password policy"


class ServiceUnexpectedError(ServiceError):
    """An unexpected error occurred."""

    error_code = "INTERNAL_ERROR"
    default_message = "An unexpected error occurred"


class InvalidContextError(ServiceError):
    """The context configuration is invalid."""

    error_code = "VALIDATION_ERROR"
    default_message = "The context configuration is invalid"


class ApplicationDriverNotFoundError(ServiceError):
    """The application was not found."""

    error_code = "NOT_FOUND"
    default_message = "Application driver not found"


class ClusterLimitReachedError(ServiceError):
    """The maximum number of clusters has been reached."""

    error_code = "CLUSTER_LIMIT_REACHED"
    default_message = "Only one cluster is allowed. Delete the existing cluster before creating a new one."


class ClusterAlreadyExistsError(ServiceError):
    """The cluster already exists."""

    error_code = "ALREADY_EXISTS"
    default_message = "A cluster with that name already exists"


class ClusterNotFoundError(ServiceError):
    """The cluster was not found."""

    error_code = "NOT_FOUND"
    default_message = "Cluster not found"


class ClusterInUseError(ServiceError):
    """Cannot delete a cluster that still has environments."""

    error_code = "IN_USE"
    default_message = "Cluster still has one or more environments"

    def __init__(
        self, cluster_name: str, environment_names: list[str], message: str = ""
    ) -> None:
        self.environment_names = environment_names
        super().__init__(
            message
            or f"Cluster '{cluster_name}' still has environments: "
            f"{', '.join(environment_names)}. "
            "Delete them before deleting the cluster."
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"environment_names": self.environment_names}


class EnvironmentAlreadyExistsError(ServiceError):
    """The environment already exists."""

    error_code = "ALREADY_EXISTS"
    default_message = "An environment with that name already exists"


class EnvironmentNotFoundError(ServiceError):
    """The environment was not found."""

    error_code = "NOT_FOUND"
    default_message = "Environment not found"


class InvalidChartValuesError(ServiceError):
    """The chart values are invalid."""

    error_code = "VALIDATION_ERROR"
    default_message = "The chart values are invalid"


class ChartValuesTemplateRenderingError(ServiceError):
    """The chart values are invalid."""

    error_code = "VALIDATION_ERROR"
    default_message = "Chart values template rendering failed"


class ApplicationDriverVersionNotFoundError(ServiceError):
    """The application driver version was not found."""

    error_code = "NOT_FOUND"
    default_message = "Application driver version not found"


class ApplicationDriverVersionAlreadyExistsError(ServiceError):
    """The application already exists."""

    error_code = "ALREADY_EXISTS"
    default_message = "The application driver version already exists"


class InstanceNotFoundError(ServiceError):
    """The application instance was not found."""

    error_code = "NOT_FOUND"
    default_message = "Application instance not found"


class InconsistentStateError(ServiceError):
    """The application instance is in an inconsistent state."""

    error_code = "OPERATION_FAILED"
    default_message = "Application instance is in an inconsistent state"


class InvalidVersionError(ServiceError):
    """The version is invalid."""

    error_code = "VALIDATION_ERROR"
    default_message = "The version is invalid"


class InvalidVersionSyntaxError(ServiceError):
    """The version syntax is invalid."""

    error_code = "VALIDATION_ERROR"
    default_message = "The version syntax is invalid"


class DriverVersionNotFoundError(ServiceError):
    """The pinned application driver version was not found."""

    error_code = "NOT_FOUND"
    default_message = "Application driver version not found"


class UnupgradableApplicationInstanceError(ServiceError):
    """The application instance is not upgradable."""

    error_code = "OPERATION_FAILED"
    default_message = "The application instance is not upgradable"


class TaskNotFoundError(ServiceError):
    """The task was not found."""

    error_code = "NOT_FOUND"
    default_message = "Task not found"


class UnknownTaskStateError(ServiceError):
    """The task state is unknown."""

    error_code = "OPERATION_FAILED"
    default_message = "The task state is unknown"


class InstanceNameUnavailableError(ServiceError):
    """Every generated name for a new instance is already in use."""

    error_code = "OPERATION_FAILED"
    default_message = (
        "Could not find an unused name for the new instance. Retry the operation."
    )


class DeploymentNotFoundError(ServiceError):
    """The deployment was not found."""

    error_code = "NOT_FOUND"
    default_message = "Deployment not found"


class DeploymentRestoringError(ServiceError):
    """Deletion was attempted on a deployment that is currently restoring."""

    error_code = "DEPLOYMENT_RESTORING"
    default_message = (
        "Cannot delete a deployment while a restore is in progress. "
        "Wait for the restore to finish or fail before retrying."
    )


class DeploymentRolloutInProgressError(ServiceError):
    """Deletion was requested before the flow of a change wrote the deployment's ``StyrminDeployment``.

    The flow can still write the ``StyrminDeployment`` after the request, so
    the deletion cannot count the deployment as already removed.
    """

    error_code = "ALREADY_IN_PROGRESS"
    default_message = (
        "Cannot delete the deployment yet: Styrmin is still applying a change to "
        "it. Delete it again when its status is running or failed."
    )

    def __init__(
        self, *, deployment_id: UUID, deployment_name: str, status: str
    ) -> None:
        self.deployment_id = deployment_id
        self.deployment_name = deployment_name
        self.status = status
        super().__init__(
            f"Cannot delete deployment {deployment_name} yet: Styrmin is still "
            f"applying a change to it (status {status}). Delete it again when its "
            "status is running or failed."
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "deploymentId": str(self.deployment_id),
            "deploymentName": self.deployment_name,
            "status": self.status,
        }


class DeploymentNameValidationError(ServiceError):
    """The deployment name is invalid."""

    error_code = "VALIDATION_ERROR"
    default_message = "The deployment name is invalid"


class DeploymentNameConflictError(ServiceError):
    """A deployment with that name already exists."""

    error_code = "ALREADY_EXISTS"
    default_message = "A deployment with that name already exists"


class IngressControllerNotHealthyError(ServiceError):
    """The ingress controller is not healthy."""

    error_code = "OPERATION_FAILED"
    default_message = "The dedicated ingress controller is not healthy"


class InternalDeploymentError(ServiceError):
    """Operation not allowed on internal deployments."""

    error_code = "OPERATION_DENIED"
    default_message = "Operation not allowed on internal (system-managed) deployments"


class DeletedDeploymentRestoreError(ServiceError):
    """A restore was attempted into a deleted (tombstoned) deployment."""

    error_code = "OPERATION_DENIED"
    default_message = (
        "Cannot restore into a deleted deployment. A deleted deployment's "
        "backups can be listed but not restored."
    )


class ServiceNameConflictError(ServiceError):
    """A service name conflicts with an existing service in the environment."""

    error_code = "ALREADY_EXISTS"
    default_message = "Service name conflicts with an existing service"

    def __init__(
        self,
        message: str = "",
        conflicting_name: str = "",
        existing_deployment_name: str = "",
    ) -> None:
        self.conflicting_name = conflicting_name
        self.existing_deployment_name = existing_deployment_name
        super().__init__(message)

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "conflicting_name": self.conflicting_name,
            "existing_deployment_name": self.existing_deployment_name,
        }


class InvalidServiceOverrideError(ServiceError):
    """A service name override references a non-existent driver service."""

    error_code = "VALIDATION_ERROR"
    default_message = "Invalid service name override"

    def __init__(
        self,
        message: str = "",
        invalid_service_name: str = "",
        available_service_names: list[str] | None = None,
    ) -> None:
        self.invalid_service_name = invalid_service_name
        self.available_service_names = available_service_names or []
        super().__init__(message)

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "invalid_service_name": self.invalid_service_name,
            "available_service_names": self.available_service_names,
        }


class BackupNotFoundError(ServiceError):
    """The backup was not found."""

    error_code = "NOT_FOUND"
    default_message = "Backup not found"


class BackupAlreadyInProgressError(ServiceError):
    """A backup is already in progress for this instance."""

    error_code = "ALREADY_IN_PROGRESS"
    default_message = "A backup is already in progress for this instance"

    def __init__(self, existing_backup_id: str, message: str = "") -> None:
        self.existing_backup_id = existing_backup_id
        super().__init__(message or f"Backup already in progress: {existing_backup_id}")

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"existing_backup_id": self.existing_backup_id}


class BackupDuringUpgradeError(ServiceError):
    """Cannot create a backup while an upgrade is in progress."""

    error_code = "ALREADY_IN_PROGRESS"
    default_message = "Cannot create a backup while an upgrade is in progress"


class BackupDeletionError(ServiceError):
    """Failed to delete backup."""

    error_code = "OPERATION_FAILED"
    default_message = "Failed to delete backup"


class RestoreNotFoundError(ServiceError):
    """The restore was not found."""

    error_code = "NOT_FOUND"
    default_message = "Restore not found"


class RestoreAlreadyInProgressError(ServiceError):
    """A restore is already in progress."""

    error_code = "ALREADY_IN_PROGRESS"
    default_message = "A restore is already in progress"

    def __init__(self, existing_restore_id: str, message: str = "") -> None:
        self.existing_restore_id = existing_restore_id
        super().__init__(
            message
            or (
                f"Restore already in progress: {existing_restore_id}. Wait until "
                "it completes or fails, then start this restore again. The "
                "deployment's Backups tab and 'styrminctl backups restore-get "
                f"{existing_restore_id}' show its status."
            )
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"existing_restore_id": self.existing_restore_id}


class BackupScheduleNotFoundError(ServiceError):
    """The backup schedule was not found."""

    error_code = "NOT_FOUND"
    default_message = "Backup schedule not found"


class EnvironmentBackupNotFoundError(ServiceError):
    """The environment backup was not found."""

    error_code = "NOT_FOUND"
    default_message = "Environment backup not found"


class EnvironmentRestoreNotFoundError(ServiceError):
    """The environment restore was not found."""

    error_code = "NOT_FOUND"
    default_message = "Environment restore not found"


class EnvironmentOperationInProgressError(ServiceError):
    """An environment-level backup or restore is already in progress.

    Only one environment-level operation may be in flight per environment
    (research.md D6). ``operation_kind`` names which one is holding the
    environment: ``"environment_backup"`` or ``"environment_restore"``.
    """

    error_code = "ALREADY_IN_PROGRESS"
    default_message = (
        "An environment-level operation is already in progress for this environment"
    )

    def __init__(
        self, operation_id: str, operation_kind: str, message: str = ""
    ) -> None:
        self.operation_id = operation_id
        self.operation_kind = operation_kind
        super().__init__(
            message or f"An {operation_kind} is already in progress: {operation_id}"
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "operation_kind": self.operation_kind,
        }


class EnvironmentBackupNotRestorableError(ServiceError):
    """The environment backup's derived status does not permit a restore."""

    error_code = "OPERATION_DENIED"
    default_message = (
        "Environment backup is not restorable: its derived status is neither "
        "completed nor partial"
    )


class EnvironmentCloneNotFoundError(ServiceError):
    """The environment clone record was not found.

    Also raised *inside* the clone flow when the record vanished mid-flight:
    deleting the source environment deletes its non-terminal clone records
    (010 research D9), exactly like ``RestoreNotFoundError`` ends the restore
    flow quietly instead of crashing it.
    """

    error_code = "NOT_FOUND"
    default_message = "Environment clone not found"


class EnvironmentBackupInUseByCloneError(ServiceError):
    """Cannot delete an environment backup a clone is still capturing into.

    The guard is scoped to the **capture window** (010 spec FR-008, research
    D9): the only window in which deleting the backup would strand work that
    can no longer be attributed to anything. Once the capture is terminal,
    deletion is allowed on purpose — it is the documented escape hatch for a
    clone whose flow died, and it drives a non-terminal clone to ``FAILED``
    with the deletion attributed.

    Precedent for the shape: :class:`BackupStorageLocationInUseError`.
    """

    error_code = "IN_USE"
    default_message = (
        "Environment backup is in use by a clone whose capture is still in flight"
    )

    def __init__(self, clone_id: str, clone_name: str, message: str = "") -> None:
        self.clone_id = clone_id
        self.clone_name = clone_name
        super().__init__(
            message
            or (
                f"Environment backup is being captured by clone {clone_name!r} "
                f"({clone_id}); it can be deleted once that capture is terminal"
            )
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"clone_id": self.clone_id, "clone_name": self.clone_name}


class UnknownEnvironmentConfigFieldError(ServiceError):
    """A named environment-config field does not exist.

    Raised by the clone's config merge when ``clearConfigFields`` names
    something that is not a top-level ``EnvironmentConfig`` field (010
    research D7). The known field names travel in the metadata so the caller
    can render the valid set rather than guessing.
    """

    error_code = "VALIDATION_ERROR"
    default_message = "Unknown environment config field"

    def __init__(
        self, fields: list[str], known_fields: list[str], message: str = ""
    ) -> None:
        self.fields = fields
        self.known_fields = known_fields
        super().__init__(
            message
            or (
                f"Unknown environment config field(s): {', '.join(sorted(fields))}. "
                f"Known fields: {', '.join(sorted(known_fields))}"
            )
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"fields": self.fields, "known_fields": self.known_fields}


class InvalidCloneDeploymentSelectionError(ServiceError):
    """The requested clone selection names deployments that cannot be cloned.

    The ids are unknown, or belong to another environment (010
    contracts/graphql.md — ``NOT_FOUND``, upfront, zero side effects). A
    selected deployment that exists but is *ineligible* is not an error: it is
    attributed as ``skipped`` on the clone record (spec FR-004).
    """

    error_code = "NOT_FOUND"
    default_message = (
        "One or more selected deployments do not exist in this environment"
    )

    def __init__(self, deployment_ids: list[str], message: str = "") -> None:
        self.deployment_ids = deployment_ids
        super().__init__(
            message
            or (
                "These deployments do not exist in the source environment: "
                f"{', '.join(sorted(deployment_ids))}"
            )
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"deployment_ids": self.deployment_ids}


class BackupScheduleAlreadyExistsError(ServiceError):
    """A backup schedule already exists for this deployment."""

    error_code = "ALREADY_EXISTS"
    default_message = "A backup schedule already exists for this deployment"

    def __init__(self, existing_schedule_id: str, message: str = "") -> None:
        self.existing_schedule_id = existing_schedule_id
        super().__init__(message or f"Schedule already exists: {existing_schedule_id}")

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"existing_schedule_id": self.existing_schedule_id}


class BackupNameAlreadyExistsError(ServiceError):
    """Another backup of the same deployment already has this name.

    The other backup can belong to an earlier instance of the deployment.
    """

    error_code = "ALREADY_EXISTS"

    def __init__(self, name: str, existing_backup_id: str, message: str = "") -> None:
        self.name = name
        self.existing_backup_id = existing_backup_id
        super().__init__(
            message
            or f'A backup named "{name}" already exists for this deployment. '
            "Choose a different name."
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"existing_backup_id": self.existing_backup_id}


class AmbiguousIdentifierError(ServiceError):
    """Both or neither identifier was provided for a resource lookup."""

    error_code = "VALIDATION_ERROR"
    default_message = "Provide either an ID or a name, not both"


class InvalidDeploymentLookupArgsError(ServiceError):
    """The deployment(...) query was called with an invalid argument
    combination.

    Exactly one of ``deploymentId`` (alone) or ``name`` + ``environmentId``
    (together) must be provided.
    """

    error_code = "INVALID_DEPLOYMENT_LOOKUP_ARGS"
    default_message = "specify either deploymentId or (name + environmentId), not both"


class BackupStorageLocationNotFoundError(ServiceError):
    """The backup storage location was not found."""

    error_code = "NOT_FOUND"
    default_message = "Backup storage location not found"


class BackupStorageLocationAlreadyExistsError(ServiceError):
    """A backup storage location with that name already exists."""

    error_code = "ALREADY_EXISTS"
    default_message = "A backup storage location with that name already exists"


class BackupStorageLocationInUseError(ServiceError):
    """Cannot delete a backup storage location that is assigned to environments."""

    error_code = "IN_USE"
    default_message = "Backup storage location is in use by one or more environments"

    def __init__(self, environment_names: list[str], message: str = "") -> None:
        self.environment_names = environment_names
        super().__init__(
            message
            or f"Backup storage location is in use by: {', '.join(environment_names)}"
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"environment_names": self.environment_names}


class BackupStorageLocationCleanupError(ServiceError):
    """The removal of a backup storage location's cluster objects could not be submitted.

    Deleting a location submits the Prefect flow that removes its Velero
    object and credentials Secret from the cluster. When Prefect does not
    accept the flow run, the delete is refused and the location is kept,
    because once its row is gone nothing records that the cluster objects
    exist. The cluster was not contacted.
    """

    error_code = "OPERATION_FAILED"

    def __init__(self, name: str, message: str = "") -> None:
        self.name = name
        super().__init__(
            message
            or f"Could not submit the removal of backup storage location '{name}' "
            "to Prefect; it was not deleted. Check that Prefect is running and "
            "reachable, then try again."
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"backup_storage_location_name": self.name}


class InvalidSchedulingConfigError(ServiceError):
    """The scheduling configuration payload failed validation.

    Raised when a level's ``scheduling`` section cannot be parsed into a
    :class:`SchedulingConfig` — typically an unparseable Kubernetes
    quantity, a non-DNS-1123 runtime class, or a structural mistake like
    an affinity term missing both ``label_selector`` and ``deployment_ref``.
    The ``path`` points at the scope that holds the bad payload so the
    API error extension can tell the operator where to look.
    """

    error_code = "VALIDATION_ERROR"
    default_message = "The scheduling configuration is invalid"

    def __init__(self, message: str = "", path: str | None = None) -> None:
        self.path = path
        super().__init__(message)

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"path": self.path} if self.path is not None else {}


class UnresolvableAffinityReferenceError(ServiceError):
    """A deployment_ref in an affinity term cannot be resolved in the environment.

    Raised when an affinity term's ``deployment_ref`` points at a
    deployment that doesn't exist, lives in a different environment, or is
    tombstoned (``deleted=True``, with the deployment's last name).
    The message gives the term's ``path``, the environment when known, the
    reason and, for a tombstoned deployment, how to fix the term, because
    ``styrminctl`` shows the message only. SDK callers also read the
    ``error_metadata`` below in the exception's ``extensions`` (#522).
    """

    error_code = "VALIDATION_ERROR"
    default_message = "Affinity deployment reference cannot be resolved"

    def __init__(
        self,
        message: str = "",
        deployment_id: str | None = None,
        deployment_name: str | None = None,
        path: str | None = None,
        *,
        deleted: bool = False,
        environment_name: str | None = None,
        new_environment: bool = False,
    ) -> None:
        self.deployment_id = deployment_id
        self.deployment_name = deployment_name
        self.path = path
        self.deleted = deleted
        self.environment_name = environment_name
        self.new_environment = new_environment
        super().__init__(message or self._build_message())

    def _build_message(self) -> str:
        term = "Affinity term" if self.path is None else f"Affinity term at {self.path}"
        if self.deleted:
            name = (
                repr(self.deployment_name)
                if self.deployment_name is not None
                else "<unknown>"
            )
            message = f"{term} names deployment {name} ({self.deployment_id}), which was deleted."
            fix = self._fix_for_deleted()
            return f"{message} {fix}" if fix else message
        if self.deployment_name is not None:
            named = f"deployment {self.deployment_name!r}"
        elif self.deployment_id is not None:
            named = f"deployment id {self.deployment_id}"
        else:
            return f"{term} gives no deployment."
        if self.new_environment:
            return (
                f"{term} names {named}, but a new environment has no deployments yet. "
                "Add the term with updateEnvironment once the deployment exists."
            )
        if self.environment_name is not None:
            return f"{term} names {named}, which is not a deployment of environment {self.environment_name!r}."
        return f"{term} names {named}, which is not a deployment of the environment."

    def _fix_for_deleted(self) -> str | None:
        path = self.path or ""
        if path.startswith("environment.config"):
            return (
                "To fix it, change or remove the term in the environment's config "
                "with updateEnvironment, which needs the ADMIN role, or discard the "
                "environment's terms of this kind in the deployment's config with "
                "replace: true."
            )
        if path.startswith("deployment.config"):
            return "To fix it, change or remove the term in the deployment's config."
        if path.startswith("component["):
            return (
                "The term comes from the component definitions of the deployment's "
                "driver version. To fix it, move the deployment to a driver version "
                "whose definitions do not name the deleted deployment."
            )
        return None

    @property
    def error_metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if self.deployment_id is not None:
            meta["deployment_id"] = self.deployment_id
        if self.deployment_name is not None:
            meta["deployment_name"] = self.deployment_name
        if self.path is not None:
            meta["path"] = self.path
        if self.deleted:
            meta["deleted"] = True
        return meta


@dataclass
class UnclonedReference:
    """A deployment that affinity terms of a clone name but the clone does not copy.

    ``deployment_id`` is ``None`` for a name, given by a driver version, that no
    live deployment of the source environment has. ``reason`` says why the clone
    does not copy the deployment, when the request is checked.
    """

    deployment_id: UUID | None
    deployment_name: str | None
    paths: list[str] = field(default_factory=list)
    reason: str | None = None

    def describe(self) -> str:
        name = (
            repr(self.deployment_name)
            if self.deployment_name is not None
            else str(self.deployment_id)
        )
        reason = f" ({self.reason})" if self.reason else ""
        paths = f", named at {', '.join(self.paths)}" if self.paths else ""
        return f"{name}{reason}{paths}"


class UnclonedDeploymentReferenceError(ServiceError):
    """A clone request copies an affinity term whose deployment it leaves out.

    Raised by ``cloneEnvironment`` before any record or backup is created, and by
    the clone flow's ``_create_counterpart`` when a copied term names a deployment
    that has no counterpart; its message is then that deployment's failure reason.
    The clone flow also builds one for the message of the fatal
    ``referenced_deployment_not_cloned`` error. Each entry gives the named
    deployment (last name when tombstoned) and the path of every term that names it.
    ``with_fixes`` adds the three ways to fix a request to the message.
    """

    error_code = "VALIDATION_ERROR"
    default_message = "An affinity term names a deployment that the clone does not copy"
    fixes = (
        "Add the deployment to the selection, leave out the deployments whose terms "
        "name it, or, for a term in the environment's config, clear scheduling or "
        "override it with a scheduling that names no deployment."
    )

    def __init__(
        self,
        deployments: list[UnclonedReference],
        message: str = "",
        *,
        with_fixes: bool = False,
    ) -> None:
        self.deployments = deployments
        if not message and deployments:
            entries = "; ".join(d.describe() for d in deployments)
            message = f"{self.default_message}: {entries}."
            if with_fixes:
                message = f"{message} {self.fixes}"
        super().__init__(message)

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "deployments": [
                {
                    "deployment_id": (
                        str(d.deployment_id) if d.deployment_id is not None else None
                    ),
                    "deployment_name": d.deployment_name,
                    "paths": list(d.paths),
                    "reason": d.reason,
                }
                for d in self.deployments
            ]
        }


class ValidationError(ServiceError):
    """Generic input validation failure (length, charset, enum).

    Used by admin user / group mutations when a free-form input fails a
    shape constraint that does not have a more specific code.
    """

    error_code = "VALIDATION_ERROR"
    default_message = "Input validation failed"


class UserNotFoundError(ServiceError):
    """The user was not found."""

    error_code = "USER_NOT_FOUND"
    default_message = "User not found"


class GroupNotFoundError(ServiceError):
    """The group was not found."""

    error_code = "GROUP_NOT_FOUND"
    default_message = "Group not found"


class DuplicateUsernameError(ServiceError):
    """A user with that username already exists."""

    error_code = "DUPLICATE_USERNAME"
    default_message = "A user with that username already exists"


class DuplicateGroupNameError(ServiceError):
    """A group with that name already exists."""

    error_code = "DUPLICATE_GROUP_NAME"
    default_message = "A group with that name already exists"


class LastAdminError(ServiceError):
    """The requested change would leave zero active admins."""

    error_code = "LAST_ADMIN"
    default_message = "Operation would leave zero active admins"


class UserHasReferencesError(ServiceError):
    """The user cannot be hard-deleted because foreign-key references exist."""

    error_code = "USER_HAS_REFERENCES"
    default_message = "User has foreign-key references and cannot be deleted"


class ActionsServiceAccountError(ServiceError):
    """A request would give a built-in service account a password.

    The accounts are ``styrmin-actions`` (ADR-059) and ``styrmin-agent``
    (research R2).
    """

    error_code = "FORBIDDEN"
    default_message = "A built-in service account cannot have a password"


class PostRenderPatchRenderingError(ServiceError):
    """Failed to serialise a post-renderer patch into YAML.

    Surfaces the failing resource identity (kind + label selector) so the
    deployment status view can point the user at the offending patch.
    """

    error_code = "OPERATION_FAILED"
    default_message = "Failed to serialise post-renderer patch"

    def __init__(
        self,
        message: str = "",
        kind: str | None = None,
        label_selector: str | None = None,
    ) -> None:
        self.kind = kind
        self.label_selector = label_selector
        super().__init__(message)

    @property
    def error_metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if self.kind is not None:
            meta["kind"] = self.kind
        if self.label_selector is not None:
            meta["label_selector"] = self.label_selector
        return meta


class SchedulingPatchRenderingError(PostRenderPatchRenderingError):
    """Failed to serialise a scheduling post-renderer patch into YAML."""

    default_message = "Failed to serialise scheduling post-renderer patch"


# ---------------------------------------------------------------------------
# Agent without Prefect (specs/agent-without-prefect)
# ---------------------------------------------------------------------------


class DeploymentBusyError(ServiceError):
    """Another top-level state-changing operation holds the deployment (FR-022).

    ``holder_kind`` is ``task``, ``backup`` or ``restore``; ``work`` is the
    holder's type of work, for example ``upgrade_instance``. The message names
    all three, so a client that shows only the message still tells the user
    what blocks the request (critique P4).
    """

    error_code = "DEPLOYMENT_BUSY"
    default_message = "Another operation is in progress on this deployment"

    def __init__(
        self,
        deployment_id: UUID | str,
        holder_kind: str,
        holder_id: UUID | str,
        work: str,
        message: str = "",
    ) -> None:
        self.deployment_id = str(deployment_id)
        self.holder_kind = holder_kind
        self.holder_id = str(holder_id)
        self.work = work
        super().__init__(
            message
            or (
                f"The deployment is busy: {holder_kind} {self.holder_id} "
                f"({work}) is in progress on it. Wait until it ends, then "
                "start this request again."
            )
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "deployment_id": self.deployment_id,
            "holder_kind": self.holder_kind,
            "holder_id": self.holder_id,
            "work": self.work,
        }


class AgentLeaseInvalidError(ServiceError):
    """The operation is not running, the lease id differs, or the lease expired (FR-018)."""

    error_code = "AGENT_LEASE_INVALID"
    default_message = "The agent operation lease is not valid"

    def __init__(
        self, operation_id: UUID | str | None = None, message: str = ""
    ) -> None:
        self.operation_id = None if operation_id is None else str(operation_id)
        super().__init__(
            message
            or (
                f"The lease on agent operation {self.operation_id} is not valid"
                if self.operation_id
                else ""
            )
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {} if self.operation_id is None else {"operation_id": self.operation_id}


class AgentProtocolMismatchError(ServiceError):
    """The agent sent no protocol version, or one the server does not speak (HTTP 426)."""

    error_code = "AGENT_PROTOCOL_MISMATCH"
    default_message = "The agent protocol version does not match the server"

    def __init__(self, expected: str, received: str | None, message: str = "") -> None:
        self.expected = expected
        self.received = received
        super().__init__(
            message
            or (
                f"The agent protocol version {received!r} does not match the "
                f"server's {expected!r}. Install the agent of the same release "
                "as the server."
            )
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {"expected": self.expected, "received": self.received}


class DeploymentScopeViolationError(ServiceError):
    """An agent request targets a deployment other than its operation's (FR-008)."""

    error_code = "DEPLOYMENT_SCOPE_VIOLATION"
    default_message = "The request targets a deployment outside the operation"


class ComponentNotInVersionError(ServiceError):
    """A hook selected a component that the instance does not render (FR-014)."""

    error_code = "COMPONENT_NOT_IN_VERSION"
    default_message = "The component is not part of the instance"

    def __init__(
        self,
        component: str,
        instance_id: UUID | str,
        message: str = "",
        version: str | None = None,
    ) -> None:
        self.component = component
        self.instance_id = str(instance_id)
        self.version = version
        selected = f"the {version} version, " if version else ""
        super().__init__(
            message
            or f"Component {component!r} is not part of {selected}instance {self.instance_id}"
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "component": self.component,
            "instance_id": self.instance_id,
            "version": self.version,
        }


class RequiredSecretMissingError(ServiceError):
    """A Secret that a component's environment references does not exist."""

    error_code = "REQUIRED_SECRET_MISSING"
    default_message = "A required Secret is missing"

    def __init__(
        self,
        secret_name: str,
        namespace: str,
        message: str = "",
        key: str | None = None,
    ) -> None:
        self.secret_name = secret_name
        self.namespace = namespace
        self.key = key
        if key is None:
            default = f"Secret {secret_name!r} is missing in namespace {namespace!r}"
        else:
            default = (
                f"Key {key!r} of Secret {secret_name!r} is missing in namespace "
                f"{namespace!r}"
            )
        super().__init__(message or default)

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "secret_name": self.secret_name,
            "namespace": self.namespace,
            "key": self.key,
        }


class ComponentProfileNotReadyError(ServiceError):
    """No component profile exists for the instance within the wait (research R8)."""

    error_code = "COMPONENT_PROFILE_NOT_READY"
    default_message = "The component profile of the instance does not exist yet"


class AgentCredentialsUnavailableError(ServiceError):
    """The running operation has no credentials, or the server cannot read them (FR-017, FR-018).

    The message names the operation and the kind, never a credential value.
    """

    error_code = "AGENT_CREDENTIALS_UNAVAILABLE"
    default_message = "The agent operation has no credentials"


class JobRunAlreadyExistsError(ServiceError):
    """The Job of this ``runJob`` task already exists, so the command is not run again (FR-027).

    A second run of the same task, for example after the agent lost the
    operation, finds the Job named after the task and fails instead of starting
    the command a second time.
    """

    error_code = "JOB_RUN_ALREADY_EXISTS"
    default_message = "The Job of this task already exists"


class IncompatibleDriverActionError(ServiceError):
    """A driver's ``actions.py`` uses the format that the agent no longer runs (FR-031)."""

    error_code = "INCOMPATIBLE_DRIVER_ACTION"
    default_message = "The driver action uses an unsupported format"

    def __init__(
        self,
        action: str,
        file: str,
        line: int | None,
        reason: str,
        migration_url: str = "",
        message: str = "",
    ) -> None:
        self.action = action
        self.file = file
        self.line = line
        self.reason = reason
        self.migration_url = migration_url
        location = file if line is None else f"{file}:{line}"
        see = f" See {migration_url}" if migration_url else ""
        super().__init__(
            message
            or f"Action {action!r} at {location} is not supported: {reason}.{see}"
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "file": self.file,
            "line": self.line,
            "reason": self.reason,
            "migration_url": self.migration_url,
        }


class ActionLimitExceededError(ServiceError):
    """A driver hook exceeded a limit of the action sandbox (research R7).

    The limits are memory, interpreter time, total sleep, the number of primitive
    calls and the hook's wall-clock limit. The hook step fails with the limit that
    was exceeded.
    """

    error_code = "ACTION_LIMIT_EXCEEDED"
    default_message = "The driver hook exceeded a limit of the action sandbox"


class ActionRefusedError(ServiceError):
    """The action sandbox refused something a driver hook asked for (research R7).

    For example an import of a module the sandbox does not provide, or access to
    the agent's files or environment.
    """

    error_code = "ACTION_REFUSED"
    default_message = "The action sandbox refused the driver hook"


class ActionFailedError(ServiceError):
    """A driver hook raised an error, or a primitive it called failed."""

    error_code = "HANDLER_ERROR"
    default_message = "The driver hook failed"


class RecoveryAmbiguousError(ServiceError):
    """The server cannot tell how far an interrupted backup or restore got (research R5).

    The server has already failed the operation when it answered the
    observation, so the agent stops and changes nothing more in the cluster.
    """

    error_code = "RECOVERY_AMBIGUOUS"
    default_message = (
        "The server cannot tell how far the interrupted operation got. "
        "Manual recovery is required."
    )


class VeleroInputMissingError(ServiceError):
    """The server returned no Velero body for a ``velero_backup`` or ``velero_restore``."""

    error_code = "VELERO_INPUT_MISSING"
    default_message = "The server returned no Velero body for the operation"
