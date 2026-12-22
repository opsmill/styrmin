"""Review fixes in the agent runtime: checkpoint retries, transient errors, redaction.

- ``OperationContext.checkpoint`` retries a transient failure with backoff
  (silent H5); a lost lease and a refusal raise at once.
- ``AgentApiError.transient`` tells a failure worth retrying from a refusal.
- ``AgentOperationCredentials.values`` adds only values of at least four
  characters to the redaction list, never environment variable names
  (code-reviewer M1).
"""

from __future__ import annotations

from typing import cast

import httpx
import pytest

from styrmin_backend.agent.redaction import redact
from styrmin_backend.agent.runtime.client import (
    AgentApiClient,
    AgentApiError,
    AgentOperationCredentials,
    LeaseLost,
    is_transient,
)
from styrmin_backend.agent.runtime.context import CHECKPOINT_ATTEMPTS, OperationContext
from styrmin_backend.agent.steps.reporter import StepReporter
from styrmin_backend.domain.agent_operations import UpdateInstanceArguments
from tests.helpers.agent_api import FakeAgentApi, make_lease


def _context(api: FakeAgentApi) -> OperationContext:
    lease = make_lease()
    client = cast(AgentApiClient, api)
    return OperationContext(
        client=client,
        lease=lease,
        arguments=UpdateInstanceArguments.model_validate(lease.arguments),
        reporter=StepReporter(client, lease.operation_id, lease.lease_id),
        checkpoint_retry_delay=0.0,
    )


def _unavailable() -> AgentApiError:
    return AgentApiError("recordAgentOperationCheckpoint: HTTP 503", code="503")


async def test_a_transient_checkpoint_failure_is_retried() -> None:
    api = FakeAgentApi()
    api.checkpoint_errors = [_unavailable(), httpx.ConnectError("refused")]

    await _context(api).checkpoint("BACKUP_CREATED")

    assert api.checkpoint_calls == 3
    assert api.checkpoints == ["BACKUP_CREATED"]


async def test_checkpoint_retries_are_bounded() -> None:
    api = FakeAgentApi()
    api.checkpoint_errors = [_unavailable() for _ in range(CHECKPOINT_ATTEMPTS)]

    with pytest.raises(AgentApiError):
        await _context(api).checkpoint("BACKUP_CREATED")

    assert api.checkpoint_calls == CHECKPOINT_ATTEMPTS


@pytest.mark.parametrize(
    "error",
    [
        LeaseLost("operation", "lease expired"),
        AgentApiError("not a checkpoint of this kind", code="VALIDATION_ERROR"),
    ],
    ids=["lease-lost", "refused"],
)
async def test_a_lost_lease_or_a_refusal_stops_the_checkpoint_at_once(
    error: Exception,
) -> None:
    api = FakeAgentApi()
    api.checkpoint_errors = [error]

    with pytest.raises(type(error)):
        await _context(api).checkpoint("BACKUP_CREATED")

    assert api.checkpoint_calls == 1


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (AgentApiError("x", code="503"), True),
        (AgentApiError("x", code="429"), True),
        (AgentApiError("x", code=None), True),
        (httpx.ReadTimeout("slow"), True),
        (AgentApiError("x", code="400"), False),
        (AgentApiError("x", code="VALIDATION_ERROR"), False),
        (LeaseLost("operation", "gone"), False),
        (TypeError("Object of type object is not JSON serializable"), False),
    ],
)
def test_transient_errors_are_told_from_refusals(
    error: Exception, transient: bool
) -> None:
    assert is_transient(error) is transient


def test_credential_values_leave_out_names_and_short_values() -> None:
    credentials = AgentOperationCredentials(
        access_key_id="AKIAEXAMPLEKEY",
        env=[
            {"name": "LINE", "value": "1"},
            {"name": "HOST", "value": "db"},
            {"name": "DB_PASSWORD", "value": "s3cr3t-value"},
            {"name": "FROM_SECRET", "valueFrom": {"secretKeyRef": {"name": "x"}}},
        ],
    )

    values = credentials.values()

    assert sorted(values) == ["AKIAEXAMPLEKEY", "s3cr3t-value"]
    assert redact("line 1 on HOST db", values) == "line 1 on HOST db"
    assert "s3cr3t-value" not in redact("login with s3cr3t-value failed", values)
