"""Actions of the Slurpit driver.

Each action runs in the Styrmin agent's sandbox. It imports only
``styrmin_backend.actions`` and writes to its hook step with ``print``.
"""

from styrmin_backend.actions import (
    GlobalContext,
    start_components,
    stop_components,
    upgrade_deployment_version,
)

#: The application components; the databases keep running during an upgrade.
APPLICATION_COMPONENTS = ["portal", "warehouse", "scanner", "scraper"]


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Starting Slurpit upgrade to {target_version}...")

    await stop_components(components=APPLICATION_COMPONENTS)
    await upgrade_deployment_version(target_version=target_version)
    await start_components(components=APPLICATION_COMPONENTS)

    print(f"Slurpit upgrade to {target_version} complete.")


def pre_setup(context: GlobalContext) -> None:
    print("Executing Slurpit pre-setup...")


def post_setup(context: GlobalContext) -> None:
    print("Executing Slurpit post-setup...")
