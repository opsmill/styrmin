"""Actions of the ``previous-target`` E2E driver (specs/agent-without-prefect, T066).

The upgrade core hook runs one command as the ``server`` component of the
previous version, before it stops the server, and one as the ``server`` of the
target version, after ``upgrade_deployment_version``. Each command prints a
marker, the image the hook reads from the version's component profile, and the
version of the simple-app package installed in the image the Job runs, so the
test can tell which image each command ran in. Kept in step with
backend/tests/e2e/test_agent_upgrade_previous_target.py.
"""

from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    get_component_images,
    start_components,
    stop_components,
    upgrade_deployment_version,
)

PRE_MARKER = "PREVIOUS-TARGET-MARKER pre_upgrade"
POST_MARKER = "PREVIOUS-TARGET-MARKER post_upgrade"
PREVIOUS_MARKER = "PREVIOUS-TARGET-PREVIOUS"
TARGET_MARKER = "PREVIOUS-TARGET-TARGET"

#: Prints the version of the simple-app package installed in the image.
_PACKAGE_VERSION = (
    "python -c 'import importlib.metadata as m; print(m.version(\"simple-app\"))'"
)


def _print_image(marker: str, image: str) -> list[str]:
    return [
        "sh",
        "-c",
        "echo " + marker + " image=" + image + " package=$(" + _PACKAGE_VERSION + ")",
    ]


def pre_upgrade(context: GlobalContext, target_version: str) -> None:
    print(PRE_MARKER + " " + target_version)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    previous = await get_component_images(component="server", version="previous")
    await execute_commands(
        component="server",
        version="previous",
        commands=_print_image(PREVIOUS_MARKER, previous[0]),
    )

    await stop_components(components=["server"])
    await upgrade_deployment_version(target_version=target_version)

    target = await get_component_images(component="server", version="target")
    await execute_commands(
        component="server",
        version="target",
        commands=_print_image(TARGET_MARKER, target[0]),
    )

    await start_components(components=["server"])


def post_upgrade(context: GlobalContext, target_version: str) -> None:
    print(POST_MARKER + " " + target_version)
