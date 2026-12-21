"""Load-time checks of a driver's ``actions.py`` (T050, FR-031, critique P3).

Each refused ``actions.py`` raises ``INCOMPATIBLE_DRIVER_ACTION``, naming the
action, the file and the line, and linking to the migration page.
"""

from __future__ import annotations

import ast

from pathlib import Path
from textwrap import dedent

import pytest
from styrmin_sdk.driver_format.models.resources.actions import ActionDefinition

from styrmin_backend.services.driver.action_checks import (
    MIGRATION_URL,
    PRIMITIVES_STUB_PATH,
    check_driver_actions,
)
from styrmin_backend.services.exceptions import IncompatibleDriverActionError

REPO_ROOT = Path(__file__).resolve().parents[5]


def _action(
    name: str, function: str, hook: str = "upgrade", mode: str = "core"
) -> ActionDefinition:
    return ActionDefinition(
        name=name,
        location=f"actions.py::{function}",
        description=name,
        hook=hook,
        mode=mode,
    )


ACTIONS = [
    _action("pre_setup", "pre_setup", hook="setup", mode="pre"),
    _action("upgrade", "upgrade"),
]

VALID = dedent(
    """\
    import json

    from styrmin_backend.actions import (
        GlobalContext,
        execute_commands,
        start_components,
        stop_components,
        upgrade_deployment_version,
    )


    async def pre_setup(context: GlobalContext) -> None:
        print(json.dumps({"instance": context.instance}))


    async def upgrade(context: GlobalContext, target_version: str) -> None:
        await execute_commands(component="server", commands=["prepare"], version="previous")
        await stop_components(components=["server"])
        await upgrade_deployment_version(target_version=target_version)
        await execute_commands(component="server", commands=["migrate"], version="target")
        await start_components(components=["server"])
    """
)


def _refusal(source: str) -> IncompatibleDriverActionError:
    with pytest.raises(IncompatibleDriverActionError) as info:
        check_driver_actions(source, ACTIONS, file="actions.py")
    error = info.value
    assert error.error_code == "INCOMPATIBLE_DRIVER_ACTION"
    assert error.file == "actions.py"
    assert MIGRATION_URL in str(error)
    assert error.migration_url == MIGRATION_URL
    return error


def test_a_new_format_actions_file_is_accepted() -> None:
    check_driver_actions(VALID, ACTIONS)


def test_the_shipped_stub_is_the_contract() -> None:
    contract = REPO_ROOT / "specs/agent-without-prefect/contracts/action-primitives.pyi"
    # The shipped copy is formatted by ruff; the declarations are the same.
    assert ast.dump(ast.parse(PRIMITIVES_STUB_PATH.read_text())) == ast.dump(
        ast.parse(contract.read_text())
    )


def test_an_old_format_prefect_import_is_refused() -> None:
    source = dedent(
        """\
        from styrmin_backend.actions import GlobalContext, stop_components
        from prefect import flow


        @flow
        async def upgrade(context: GlobalContext, target_version: str):
            await stop_components(components=["server"], context=context)
        """
    )

    error = _refusal(source)

    assert error.line == 2
    assert "prefect" in error.reason
    assert "actions.py:2" in str(error)
    # A module-level line names every action of the file.
    assert error.action == "pre_setup, upgrade"


def test_an_old_format_flow_decorator_is_refused() -> None:
    source = dedent(
        """\
        from styrmin_backend.actions import GlobalContext


        def flow(fn):
            return fn


        @flow
        async def upgrade(context: GlobalContext, target_version: str) -> None:
            print(target_version)
        """
    )

    error = _refusal(source)

    assert error.action == "upgrade"
    assert error.line == 8
    assert "@flow" in error.reason
    assert "upgrade" in str(error)


def test_an_import_of_requests_is_refused() -> None:
    source = dedent(
        """\
        from styrmin_backend.actions import GlobalContext


        async def upgrade(context: GlobalContext, target_version: str) -> None:
            import requests

            requests.get("https://example.invalid")
        """
    )

    error = _refusal(source)

    assert error.action == "upgrade"
    assert error.line == 5
    assert "requests" in error.reason


def test_a_call_with_a_wrong_argument_is_refused() -> None:
    source = dedent(
        """\
        from styrmin_backend.actions import GlobalContext, execute_commands


        async def pre_setup(context: GlobalContext) -> None:
            print("ready")


        async def upgrade(context: GlobalContext, target_version: str) -> None:
            await execute_commands(
                component="server",
                commands=["migrate"],
                image="registry.example/app:2.0",
            )
        """
    )

    error = _refusal(source)

    assert error.action == "upgrade"
    assert error.line == 12
    assert "image" in error.reason
    assert "type check" in error.reason


def test_an_unknown_primitive_is_refused() -> None:
    source = dedent(
        """\
        from styrmin_backend.actions import GlobalContext, restart_everything


        async def upgrade(context: GlobalContext, target_version: str) -> None:
            await restart_everything()
        """
    )

    error = _refusal(source)

    assert error.line == 1
    assert "restart_everything" in error.reason


def test_an_unknown_version_selector_is_refused() -> None:
    source = dedent(
        """\
        from styrmin_backend.actions import GlobalContext, execute_commands


        async def upgrade(context: GlobalContext, target_version: str) -> None:
            await execute_commands(component="server", commands=["x"], version="old")
        """
    )

    error = _refusal(source)

    assert error.action == "upgrade"
    assert error.line == 5
