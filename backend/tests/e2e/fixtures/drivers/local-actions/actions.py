"""Actions of the ``local-actions`` E2E driver (spec 029, #372).

The test loads the driver from its path in the Styrmin image,
``/source/backend/tests/e2e/fixtures/drivers/local-actions``
(``docker/Dockerfile`` copies ``backend/`` into ``/source/backend``). Styrmin
stores the text of this file with the driver version when it loads the driver,
and the agent runs each action in its sandbox.

Each action prints a marker, which the test reads in the output of the action's
hook step. The ``upgrade`` action also runs ``execute_commands`` as the
``server`` component of the target version, so each upgrade of a deployment
creates a Job again (#372). Kept in step with
backend/tests/e2e/test_local_driver_actions.py.
"""

from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    upgrade_deployment_version,
)


def pre_setup(context: GlobalContext) -> None:
    print("LOCAL-ACTIONS-MARKER pre_setup code=A")


def post_setup(context: GlobalContext) -> None:
    print("LOCAL-ACTIONS-MARKER post_setup code=A")


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print("LOCAL-ACTIONS-MARKER upgrade code=A")
    await upgrade_deployment_version(target_version=target_version)
    await execute_commands(
        component="server",
        version="target",
        commands=["sh", "-c", f"echo LOCAL-ACTIONS-JOB upgrade {target_version}"],
    )
