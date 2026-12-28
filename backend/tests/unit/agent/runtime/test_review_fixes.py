"""Review fixes in the agent runtime: transient errors and redaction.

- ``AgentApiError.transient`` tells a failure worth retrying from a refusal.
- ``AgentOperationCredentials.values`` adds only values of at least four
  characters to the redaction list, never environment variable names
  (code-reviewer M1).
"""

from __future__ import annotations

import httpx
import pytest

from styrmin_backend.agent.redaction import redact
from styrmin_backend.agent.runtime.client import (
    AgentApiError,
    AgentOperationCredentials,
    LeaseLost,
    is_transient,
)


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
