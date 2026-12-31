"""Exception types for resource quantities and per-component resource overrides (035, data-model.md).

Every exception subclasses :class:`ServiceError` (Constitution §IV) and carries a stable
``error_code`` that the GraphQL ``StructuredErrorExtension`` projects onto ``extensions.code``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from styrmin_sdk.driver_format.errors import ServiceError


def _deployment_metadata(deployment_id: UUID | None, deployment_name: str | None) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if deployment_id is not None:
        metadata["deployment_id"] = str(deployment_id)
    if deployment_name is not None:
        metadata["deployment_name"] = deployment_name
    return metadata


class UnknownComponentResourceOverrideError(ServiceError):
    """A write adds or changes a resource override on a component the driver version does not declare.

    Not raised for a removal or for the stored override sent again (an orphaned override is kept).
    """

    error_code = "UNKNOWN_COMPONENT_RESOURCE_OVERRIDE"
    default_message = "Resource override targets an unknown component"

    def __init__(
        self,
        message: str = "",
        *,
        component_name: str = "",
        known_components: list[str] | None = None,
        checked_against: str = "",
    ) -> None:
        self.component_name = component_name
        self.known_components = sorted(known_components or [])
        self.checked_against = checked_against
        super().__init__(
            message
            or (
                f"Resource override targets component {component_name!r}, which "
                f"{checked_against or 'the driver version'} does not declare. "
                f"Known components: [{', '.join(self.known_components)}]."
            )
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "component_name": self.component_name,
            "known_components": self.known_components,
            "checked_against": self.checked_against,
        }


class InvalidResourceQuantityError(ServiceError):
    """A submitted resource quantity breaks a write rule, or a stored one cannot be read.

    ``deployment_id`` and ``deployment_name`` say which deployment a stored quantity was compared for.
    """

    error_code = "INVALID_RESOURCE_QUANTITY"
    default_message = "The resource quantity is invalid"

    def __init__(
        self,
        message: str = "",
        *,
        path: str = "",
        value: Any = None,
        reason: str = "",
        deployment_id: UUID | None = None,
        deployment_name: str | None = None,
    ) -> None:
        self.path = path
        self.value = value
        self.deployment_id = deployment_id
        self.deployment_name = deployment_name
        where = f" for deployment {deployment_name!r}" if deployment_name else ""
        super().__init__(message or f"Invalid resource quantity {value!r} at {path}{where}: {reason}.")

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "value": self.value,
            **_deployment_metadata(self.deployment_id, self.deployment_name),
        }


class ResourceRequestExceedsLimitError(ServiceError):
    """A request is above the limit of the same resource.

    ``request_source`` and ``limit_source`` name the level that sets each value: ``environment``,
    ``deployment`` or ``component``. ``without_override`` says that the values are those of the
    workloads of a component that do not get its resource override.
    """

    error_code = "RESOURCE_REQUEST_EXCEEDS_LIMIT"
    default_message = "A resource request is above its limit"

    def __init__(
        self,
        message: str = "",
        *,
        resource: str = "",
        request: str = "",
        limit: str = "",
        request_source: str = "",
        limit_source: str = "",
        component_name: str | None = None,
        deployment_id: UUID | None = None,
        deployment_name: str | None = None,
        without_override: bool = False,
    ) -> None:
        self.resource = resource
        self.request = request
        self.limit = limit
        self.request_source = request_source
        self.limit_source = limit_source
        self.component_name = component_name
        self.deployment_id = deployment_id
        self.deployment_name = deployment_name
        self.without_override = without_override
        super().__init__(message or self._build_default_message())

    def _build_default_message(self) -> str:
        component = f"component {self.component_name!r}" if self.component_name else ""
        deployment = f"deployment {self.deployment_name!r}" if self.deployment_name else ""
        subject = " of ".join(part for part in (component, deployment) if part)
        where = f" for {subject}" if subject else ""
        message = (
            f"The {self.resource} request {self.request} is above the {self.resource} limit {self.limit}{where} "
            f"(request from the {self.request_source} level, limit from the {self.limit_source} level)."
        )
        if self.without_override:
            message += (
                " These are the values of the Job, CronJob, DaemonSet and ReplicaSet workloads, "
                "which do not get the resource override."
            )
        return message

    @property
    def error_metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "resource": self.resource,
            "request": self.request,
            "limit": self.limit,
            "request_source": self.request_source,
            "limit_source": self.limit_source,
        }
        if self.component_name is not None:
            meta["component_name"] = self.component_name
        return meta | _deployment_metadata(self.deployment_id, self.deployment_name)
