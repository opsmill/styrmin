"""Actions of the Infrahub Enterprise driver.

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

UPGRADE_COMMAND = (
    "infrahub upgrade --help && infrahub upgrade"
    " || (infrahub db migrate && infrahub db update-core-schema)"
)


async def upgrade(context: GlobalContext, target_version: str) -> None:
    print(f"Upgrading Infrahub to {target_version}")

    await stop_components(components=["server", "task-worker"])
    await upgrade_deployment_version(target_version=target_version)

    # The migration runs with the image, environment and labels of the target
    # version's server component.
    await execute_commands(
        component="server",
        version="target",
        commands=["sh", "-c", UPGRADE_COMMAND],
    )

    await start_components(components=["server", "task-worker"])
    print(f"Infrahub upgrade to {target_version} complete")


def pre_setup(context: GlobalContext) -> None:
    print("Executing setup user actions before setup action...")


def post_setup(context: GlobalContext) -> None:
    print("Executing setup user actions after setup action...")
