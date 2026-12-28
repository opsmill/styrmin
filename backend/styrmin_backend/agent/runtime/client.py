"""Authenticated client of the agent API (research R2, R12).

Every request the agent makes to the server carries the token of the built-in
``styrmin-agent`` user and the protocol header. The token is read from the
file named by ``STYRMIN_AGENT_TOKEN_FILE``, never from the environment, so the
processes the agent starts do not inherit it. The file is read again on each
request, so a token that Kubernetes updates in the mounted Secret is picked up
without a restart.

Each GraphQL operation lives in its own file under ``graphql/`` next to this
module.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from styrmin_backend import config
from styrmin_backend.domain.agent_operations import (
    AGENT_PROTOCOL_HEADER,
    AGENT_PROTOCOL_VERSION,
    AgentOperationKind,
    AgentOperationStatus,
)
from styrmin_backend.domain.models import StepEvent, StepKind
from styrmin_backend.services.exceptions import (
    AgentLeaseInvalidError,
    AgentProtocolMismatchError,
    ServiceError,
)

_GRAPHQL_DIR = Path(__file__).resolve().parent / "graphql"
#: Bounds how long the agent waits on one request.
REQUEST_TIMEOUT_SECONDS = 30.0
#: Credential values shorter than this are not added to the redaction list.
MIN_REDACTED_LENGTH = 4
#: HTTP statuses after which a request may succeed when sent again.
_TRANSIENT_HTTP_STATUSES = frozenset({408, 429})


def load_query(name: str) -> str:
    """Load the GraphQL operation ``name`` from ``agent/runtime/graphql/``."""
    return (_GRAPHQL_DIR / f"{name}.graphql").read_text()


class AgentTokenUnavailableError(ServiceError):
    """The agent has no token: ``STYRMIN_AGENT_TOKEN_FILE`` is unset, missing or empty."""

    error_code = "AGENT_TOKEN_UNAVAILABLE"
    default_message = (
        "The agent token is not available. Set STYRMIN_AGENT_TOKEN_FILE to the file "
        "that holds the token of the styrmin-agent user."
    )


class AgentApiError(ServiceError):
    """The server refused or failed an agent request for a reason other than the lease."""

    error_code = "AGENT_API_ERROR"
    default_message = "The agent API request failed"

    def __init__(self, message: str = "", code: str | None = None) -> None:
        #: The ``extensions.code`` of the GraphQL error, or the HTTP status.
        self.code = code
        super().__init__(message)

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {} if self.code is None else {"code": self.code}

    @property
    def transient(self) -> bool:
        """Whether the same request may succeed when sent again.

        An HTTP 5xx, 408 or 429 is transient; any other HTTP error is not. A
        GraphQL error with a code is the server's answer to the request and is
        not transient; one without a code (an unexpected server error) is.
        """
        if self.code is None:
            return True
        if self.code.isdigit():
            status = int(self.code)
            return status >= 500 or status in _TRANSIENT_HTTP_STATUSES
        return False


def is_transient(exc: BaseException) -> bool:
    """Whether a failed agent request may succeed when sent again.

    A connection error or timeout, and a transient :class:`AgentApiError`,
    are. A lost lease, a protocol mismatch and every other error are not.
    """
    if isinstance(exc, LeaseLost):
        return False
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, AgentApiError) and exc.transient


class LeaseLost(AgentLeaseInvalidError):
    """The server answered ``AGENT_LEASE_INVALID``: the agent no longer owns the operation.

    The operation is no longer the agent's to change. The agent stops the work
    and writes nothing more about it (FR-018, critique E1).
    """


def read_agent_token(token_file: Path | None = None) -> str:
    """The token in ``token_file``, by default the file of ``STYRMIN_AGENT_TOKEN_FILE``."""
    path = token_file or config.SETTINGS.agent.token_file
    if path is None:
        raise AgentTokenUnavailableError()
    try:
        token = Path(path).read_text().strip()
    except OSError as exc:
        raise AgentTokenUnavailableError(
            f"The agent token file {path} cannot be read: {exc.strerror or exc}"
        ) from exc
    if not token:
        raise AgentTokenUnavailableError(f"The agent token file {path} is empty")
    return token


def agent_headers(token_file: Path | None = None) -> dict[str, str]:
    """The headers of every agent request: the bearer token and the protocol version."""
    return {
        "Authorization": f"Bearer {read_agent_token(token_file)}",
        AGENT_PROTOCOL_HEADER: AGENT_PROTOCOL_VERSION,
    }


def raise_for_agent_response(response: httpx.Response) -> None:
    """Raise :class:`AgentProtocolMismatchError` on HTTP 426, then on any other HTTP error."""
    if response.status_code == 426:
        raise AgentProtocolMismatchError(
            expected=AGENT_PROTOCOL_VERSION,
            received=AGENT_PROTOCOL_VERSION,
            message=_detail(response)
            or "The server does not speak this agent's protocol version",
        )
    response.raise_for_status()


def _detail(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("detail") if isinstance(body, dict) else None


class _Camel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, frozen=True
    )


class AgentOperationLease(_Camel):
    """An operation the agent claimed, and the lease under which it runs it."""

    operation_id: UUID
    lease_id: UUID
    #: None when this agent does not know the kind the server sent; see ``kind_name``.
    kind: AgentOperationKind | None
    #: The kind as the server sent it.
    kind_name: str = ""
    deployment_id: UUID | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    attempt: int = 1
    checkpoint: str | None = None
    lease_expires_at: datetime
    counts_toward_capacity: bool = True

    @model_validator(mode="before")
    @classmethod
    def _kind_from_enum_name(cls, data: Any) -> Any:
        # GraphQL sends the enum name (UPDATE_INSTANCE); the domain enum uses the value.
        if not isinstance(data, dict):
            return data
        raw = data.get("kind")
        given_name = data.get("kindName") or data.get("kind_name")
        if raw is None or isinstance(raw, AgentOperationKind):
            name = raw.name if raw is not None else "UNKNOWN"
            return {**data, "kindName": given_name or name}
        known = raw in AgentOperationKind.__members__
        return {
            **data,
            "kind": AgentOperationKind[raw] if known else None,
            "kindName": given_name or str(raw),
        }


class AgentOperationCredentials(_Camel):
    access_key_id: str | None = None
    secret_access_key: str | None = None
    env: list[dict[str, Any]] | None = None

    def values(self) -> list[str]:
        """The credential values to redact.

        Only values: the ``value`` of each environment variable, never its
        ``name``. A value shorter than :data:`MIN_REDACTED_LENGTH` is left
        out, because replacing it everywhere would mangle ordinary text (a
        value ``1`` would turn ``line 1`` into ``line <redacted>``).
        """
        found = [self.access_key_id, self.secret_access_key]
        for item in self.env or ():
            value = item.get("value")
            if value is not None:
                found.append(str(value))
        return [value for value in found if value and len(value) >= MIN_REDACTED_LENGTH]


class AgentOperationInput(_Camel):
    instance: dict[str, Any] | None = None
    instance_sequence: int | None = None
    previous_instance: dict[str, Any] | None = None
    actions_source: str | None = None
    velero_body: dict[str, Any] | None = None
    counterpart_crd_body: dict[str, Any] | None = None


class RecoveryDecision(_Camel):
    continue_from: str | None = None
    fail_reason: str | None = None


class AgentChildTask(_Camel):
    task_id: UUID | None = None
    started: bool


class AgentTaskState(_Camel):
    id: UUID
    status: str
    error: str | None = None


class AgentDeploymentStatusTarget(_Camel):
    id: UUID
    status: str
    active_instance_id: UUID | None = None


class AgentApiClient:
    """Calls the agent API as ``styrmin-agent``. Use it as an async context manager."""

    def __init__(
        self,
        graphql_url: str | None = None,
        *,
        token_file: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self._graphql_url = graphql_url or config.SETTINGS.url.graphql
        self._token_file = token_file
        self._transport = transport
        self._timeout = timeout
        self._http: httpx.AsyncClient | None = None

    async def __aenter__(self) -> Self:
        self._http = httpx.AsyncClient(transport=self._transport, timeout=self._timeout)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def execute(
        self, operation: str, variables: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run the GraphQL operation in ``graphql/<operation>.graphql`` and return its data.

        Raises :class:`LeaseLost` when an error has code ``AGENT_LEASE_INVALID``,
        :class:`AgentProtocolMismatchError` on HTTP 426 and :class:`AgentApiError`
        on any other error.
        """
        if self._http is None:
            raise RuntimeError("AgentApiClient is used outside its async context")
        response = await self._http.post(
            self._graphql_url,
            json={"query": load_query(operation), "variables": dict(variables or {})},
            headers=agent_headers(self._token_file),
        )
        try:
            raise_for_agent_response(response)
        except httpx.HTTPStatusError as exc:
            raise AgentApiError(
                f"{operation}: HTTP {response.status_code}",
                code=str(response.status_code),
            ) from exc
        payload = response.json()
        if errors := payload.get("errors"):
            _raise_graphql_error(operation, errors, variables or {})
        return payload["data"]

    # -- operations ---------------------------------------------------------

    async def claim(
        self, top_level_capacity: int, holder: str
    ) -> list[AgentOperationLease]:
        data = await self.execute(
            "claim_agent_operations",
            {"input": {"topLevelCapacity": top_level_capacity, "holder": holder}},
        )
        return [
            AgentOperationLease.model_validate(item)
            for item in data["claimAgentOperations"]
        ]

    async def renew(self, operation_id: UUID, lease_id: UUID) -> datetime:
        data = await self.execute(
            "renew_agent_operation_lease", _lease(operation_id, lease_id)
        )
        return datetime.fromisoformat(data["renewAgentOperationLease"])

    async def complete(
        self,
        operation_id: UUID,
        lease_id: UUID,
        *,
        succeeded: bool,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        error_code: str | None = None,
    ) -> AgentOperationStatus:
        data = await self.execute(
            "complete_agent_operation",
            {
                "input": {
                    **_lease(operation_id, lease_id),
                    "succeeded": succeeded,
                    "result": result,
                    "error": error,
                    "errorCode": error_code,
                }
            },
        )
        return AgentOperationStatus(data["completeAgentOperation"].lower())

    async def record_checkpoint(
        self, operation_id: UUID, lease_id: UUID, checkpoint: str
    ) -> None:
        await self.execute(
            "record_agent_operation_checkpoint",
            {"input": {**_lease(operation_id, lease_id), "checkpoint": checkpoint}},
        )

    async def observe(
        self, operation_id: UUID, lease_id: UUID, facts: dict[str, Any]
    ) -> RecoveryDecision:
        data = await self.execute(
            "observe_agent_operation",
            {"input": {**_lease(operation_id, lease_id), "facts": facts}},
        )
        return RecoveryDecision.model_validate(data["observeAgentOperation"])

    async def record_step(
        self,
        operation_id: UUID,
        lease_id: UUID,
        *,
        key: str,
        event: StepEvent,
        name: str | None = None,
        kind: StepKind | None = None,
        error: str | None = None,
        output: str | None = None,
        output_truncated: bool = False,
        occurred_at: datetime | None = None,
    ) -> UUID:
        """Record one step event; returns the id of the step."""
        record: dict[str, Any] = {
            **_lease(operation_id, lease_id),
            "key": key,
            "event": event.name,
            "outputTruncated": output_truncated,
        }
        optional = {
            "name": name,
            "kind": kind.name if kind is not None else None,
            "error": error,
            "output": output,
            "occurredAt": occurred_at.isoformat() if occurred_at else None,
        }
        record |= {
            field: value for field, value in optional.items() if value is not None
        }
        data = await self.execute("record_agent_operation_step", {"input": record})
        return UUID(data["recordAgentOperationStep"])

    async def start_child_task(
        self,
        operation_id: UUID,
        lease_id: UUID,
        *,
        step_id: UUID,
        kind: str,
        components: list[str] | None = None,
        target_version: str | None = None,
    ) -> AgentChildTask:
        data = await self.execute(
            "start_agent_child_task",
            {
                "input": {
                    **_lease(operation_id, lease_id),
                    "stepId": str(step_id),
                    "kind": kind,
                    "components": components,
                    "targetVersion": target_version,
                }
            },
        )
        return AgentChildTask.model_validate(data["startAgentChildTask"])

    async def get_task(
        self, operation_id: UUID, lease_id: UUID, task_id: UUID
    ) -> AgentTaskState:
        data = await self.execute(
            "get_agent_task", {**_lease(operation_id, lease_id), "taskId": str(task_id)}
        )
        return AgentTaskState.model_validate(data["agentTask"])

    async def credentials(
        self, operation_id: UUID, lease_id: UUID
    ) -> AgentOperationCredentials:
        data = await self.execute(
            "get_agent_operation_credentials", _lease(operation_id, lease_id)
        )
        return AgentOperationCredentials.model_validate(
            data["agentOperationCredentials"]
        )

    async def environment_services(self, environment_id: str) -> list[dict[str, str]]:
        """The ``resolved_name`` and ``deployment_id`` of each service of the environment.

        Read by the service alias step of an instance operation (#503), with the
        agent token instead of an action token.
        """
        data = await self.execute(
            "agent_list_environment_services", {"environmentId": environment_id}
        )
        return [
            {
                "resolved_name": svc["resolvedName"],
                "deployment_id": str(svc["deploymentId"]),
            }
            for svc in data["environmentServices"]
        ]

    async def operation_input(
        self, operation_id: UUID, lease_id: UUID
    ) -> AgentOperationInput:
        data = await self.execute(
            "get_agent_operation_input", _lease(operation_id, lease_id)
        )
        return AgentOperationInput.model_validate(data["agentOperationInput"])


def _lease(operation_id: UUID, lease_id: UUID) -> dict[str, str]:
    return {"operationId": str(operation_id), "leaseId": str(lease_id)}


def _raise_graphql_error(
    operation: str, errors: list[dict[str, Any]], variables: Mapping[str, Any]
) -> None:
    for error in errors:
        extensions = error.get("extensions") or {}
        if extensions.get("code") == AgentLeaseInvalidError.error_code:
            operation_id = extensions.get("operation_id") or _operation_id(variables)
            raise LeaseLost(operation_id, error.get("message", ""))
    first = errors[0]
    raise AgentApiError(
        f"{operation}: {first.get('message', first)}",
        code=(first.get("extensions") or {}).get("code"),
    )


def _operation_id(variables: Mapping[str, Any]) -> str | None:
    found = variables.get("operationId")
    if found is None and isinstance(variables.get("input"), Mapping):
        found = variables["input"].get("operationId")
    return found
