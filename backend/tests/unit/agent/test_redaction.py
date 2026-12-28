"""Credentials never reach a completed operation, a step or a log record (T041).

Covers FR-017, FR-019 and SC-006: the agent redacts the known credential values
of the running operation, and the patterns that look like a credential, from
everything it writes about the operation.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from typing import cast

import pytest
from loguru import logger as loguru_logger

from styrmin_backend.agent.redaction import REDACTED, redact
from styrmin_backend.agent.runtime.client import (
    AgentApiClient,
    AgentOperationCredentials,
)
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.loop import OperationLoop
from styrmin_backend.domain.agent_operations import AgentOperationKind
from styrmin_backend.domain.models import StepKind
from tests.helpers.agent_api import FakeAgentApi, make_lease

#: Made-up credentials of the operation under test; not real secrets.
ACCESS_KEY_ID = "AKIATESTKEYID0000000"
SECRET_ACCESS_KEY = "test/secret+access/key/value/0000000000"
JOB_ENV_VALUE = "test-job-env-database-value"
CREDENTIALS = (ACCESS_KEY_ID, SECRET_ACCESS_KEY, JOB_ENV_VALUE)


def test_known_values_are_replaced() -> None:
    text = f"upload with {ACCESS_KEY_ID} and {SECRET_ACCESS_KEY} failed"
    assert redact(text, CREDENTIALS) == f"upload with {REDACTED} and {REDACTED} failed"


def test_a_value_that_holds_another_is_replaced_whole() -> None:
    assert redact("key=abc123", ["abc", "abc123"]) == f"key={REDACTED}"
    assert redact("value abc123 here", ["abc", "abc123"]) == f"value {REDACTED} here"


def test_credential_patterns_are_replaced_without_known_values() -> None:
    text = (
        "connect https://user:pw@db.internal/x password=hunter2 "
        'Authorization: Bearer abc.def {"api_key": "k1"}'
    )
    redacted = redact(text)
    for secret in ("pw@", "hunter2", "abc.def", "k1"):
        assert secret not in redacted
    assert "https://db.internal/x" in redacted


def test_empty_values_are_ignored() -> None:
    assert redact("nothing to hide", ["", ""]) == "nothing to hide"


@pytest.fixture
def loguru_lines() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = loguru_logger.add(lambda message: lines.append(str(message)), level="DEBUG")
    yield lines
    loguru_logger.remove(sink)


async def test_no_credential_reaches_completion_steps_or_logs(
    caplog: pytest.LogCaptureFixture, loguru_lines: list[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    api = FakeAgentApi()
    api.credential_values = AgentOperationCredentials(
        access_key_id=ACCESS_KEY_ID,
        secret_access_key=SECRET_ACCESS_KEY,
        env=[{"name": "DATABASE_URL", "value": JOB_ENV_VALUE}],
    )

    async def leaky_handler(context: OperationContext) -> None:
        found = await context.credentials()
        async with context.reporter.step("command", "Run", StepKind.COMMAND) as step:
            await context.reporter.record_output(
                step.id,
                f"exported AWS_ACCESS_KEY_ID={found.access_key_id} "
                f"secret {found.secret_access_key} env {JOB_ENV_VALUE}",
                truncated=False,
            )
            raise RuntimeError(
                f"upload failed for {found.access_key_id}:{found.secret_access_key} "
                f"with {JOB_ENV_VALUE}"
            )

    loop = OperationLoop(
        cast(AgentApiClient, api),
        max_concurrent_operations=1,
        holder="agent-test",
        handlers={AgentOperationKind.SYNC_BSL: leaky_handler},
    )
    api.batches = [
        [
            make_lease(
                AgentOperationKind.SYNC_BSL,
                arguments={
                    "action": "update_credentials",
                    "bsl_id": str(make_lease().operation_id),
                    "namespace": "velero",
                },
            )
        ]
    ]

    await asyncio.wait_for(asyncio.gather(*await loop.claim_once()), timeout=5)

    (completion,) = api.completions
    assert completion["succeeded"] is False
    assert REDACTED in completion["error"]
    step_texts = [
        text for step in api.steps for text in (step["error"], step["output"]) if text
    ]
    assert step_texts, "the handler recorded an output and a failed step"
    logs = [record.getMessage() for record in caplog.records] + loguru_lines
    assert any("upload failed" in line for line in logs)
    for written in [completion["error"], *step_texts, *logs]:
        for secret in CREDENTIALS:
            assert secret not in written
