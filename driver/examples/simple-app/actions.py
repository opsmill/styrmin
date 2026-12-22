"""Actions of the simple-app driver.

Each action runs in the Styrmin agent's sandbox. It imports only
``styrmin_backend.actions`` and writes to its hook step with ``print``.
"""

from styrmin_backend.actions import (
    GlobalContext,
    execute_commands,
    start_components,
    stop_components,
    upgrade_deployment_version,
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Starting simple-app upgrade to {target_version}...")

    await stop_components(components=["server"])
    await upgrade_deployment_version(target_version=target_version)

    # The migration runs with the image, environment and labels of the target
    # version's server component.
    await execute_commands(
        component="server", version="target", commands=["simple-app-upgrade"]
    )

    await start_components(components=["server"])
    print(f"Simple-app upgrade to {target_version} complete.")


def pre_setup(context: GlobalContext) -> None:
    print("Executing simple-app pre-setup...")


def post_setup(context: GlobalContext) -> None:
    print("Executing simple-app post-setup...")
