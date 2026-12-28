"""Unit tests for the typed errors of driver actions.

Each test builds an error with sample values and checks that the message
holds every part that a user needs to fix the problem from the message alone.
"""

import pytest

from styrmin_backend.services.driver.exceptions import (
    ActionSourceMissingError,
    DriverError,
)
from styrmin_backend.services.driver.models.resources.actions import HookKind


@pytest.mark.parametrize(
    "load_command",
    [
        pytest.param(
            "styrminctl drivers load-local-version /styrmin/drivers/my-app",
            id="local",
        ),
        pytest.param(
            "styrminctl drivers load-version https://github.com/opsmill/drivers main",
            id="git-repository-root",
        ),
        pytest.param(
            "styrminctl drivers load-version https://github.com/opsmill/drivers main"
            " --driver-directory drivers/my-app",
            id="git-driver-directory",
        ),
    ],
)
def test_action_source_missing_error_names_actions_hook_mode_and_load_command(
    load_command: str,
) -> None:
    error = ActionSourceMissingError(
        driver_name="my-app",
        driver_version_label="1@0123abc",
        actions=["migrate_schema", "warm_cache"],
        hook=HookKind.UPGRADE,
        mode="core",
        load_command=load_command,
    )

    message = str(error)
    assert isinstance(error, DriverError)
    assert error.error_code == "ACTION_SOURCE_MISSING"
    for part in (
        "my-app",
        "1@0123abc",
        "migrate_schema",
        "warm_cache",
        "upgrade hook",
        "mode core",
        "Load the driver again",
        load_command,
        "request the change again",
    ):
        assert part in message
    assert error.hook is HookKind.UPGRADE
    assert error.mode == "core"
    assert error.error_metadata == {
        "driver": "my-app",
        "driver_version": "1@0123abc",
        "actions": ["migrate_schema", "warm_cache"],
        "hook": "upgrade",
        "mode": "core",
    }
