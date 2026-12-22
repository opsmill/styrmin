"""Prefect's merge of the action token with the work pool's default environment."""

import pytest
from prefect.workers.base import BaseJobConfiguration

from styrmin_backend.agent.tasks.utils import (
    BACKUP_ID_ENV,
    RESTORE_ID_ENV,
    STEP_ID_ENV,
    TASK_ID_ENV,
    action_job_variables,
)
from styrmin_backend.config import API_TOKEN_ENV


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        API_TOKEN_ENV,
        TASK_ID_ENV,
        BACKUP_ID_ENV,
        RESTORE_ID_ENV,
        STEP_ID_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.asyncio
async def test_token_env_merges_with_work_pool_env_defaults() -> None:
    """Prefect adds a flow run's ``env`` to the pool's default env instead of replacing it."""
    base_job_template = {
        "job_configuration": {"env": "{{ env }}", "command": "{{ command }}"},
        "variables": {
            "properties": {
                "env": {
                    "type": "object",
                    "default": {"STYRMIN_URL_API": "http://styrmin:8000"},
                },
                "command": {"type": "string"},
            }
        },
    }
    configuration = await BaseJobConfiguration.from_template_and_values(
        base_job_template=base_job_template,
        values=action_job_variables("action-token", task_id="task-1"),
    )

    assert configuration.env["STYRMIN_URL_API"] == "http://styrmin:8000"
    assert configuration.env[API_TOKEN_ENV] == "action-token"
    assert configuration.env[TASK_ID_ENV] == "task-1"
