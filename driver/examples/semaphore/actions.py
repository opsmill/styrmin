"""Actions of the Semaphore driver.

Each action runs in the Styrmin agent's sandbox. It imports only
``styrmin_backend.actions`` and writes to its hook step with ``print``.
"""

from styrmin_backend.actions import (
    GlobalContext,
    start_components,
    stop_components,
    upgrade_deployment_version,
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Starting Semaphore upgrade to {target_version}...")

    await stop_components(components=["server"])
    await upgrade_deployment_version(target_version=target_version)
    await start_components(components=["server"])

    print(f"Semaphore upgrade to {target_version} complete.")


def pre_setup(context: GlobalContext) -> None:
    print("Executing Semaphore pre-setup...")


def post_setup(context: GlobalContext) -> None:
    print("Executing Semaphore post-setup...")
