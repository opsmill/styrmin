"""Upgrade action of the ``failing-actions`` E2E driver (spec 019).

The target version chooses the failure: ``RAISE_VERSION`` raises an error and
``COMMAND_VERSION`` runs a command that prints two lines and exits with 3. A
version with the local label ``MIGRATE_LABEL`` runs a migration Job that takes
``MIGRATE_SECONDS``, so test_agent_replacement_recovery.py can stop the agent
or the task-worker while the hook waits for it. Every other version succeeds
without doing anything.

The command runs as the ``server`` component of the previous version: the
upgrade core hook runs before Styrmin applies the target version, and these
target versions are not image tags (see values.j2.yml).
"""

from styrmin_backend.actions import GlobalContext, execute_commands

# Kept in step with backend/tests/e2e/test_task_steps.py.
RAISE_VERSION = "0.9.0+raise"
COMMAND_VERSION = "0.9.0+command"
RAISE_MESSAGE = "failing-actions: the upgrade action raised on purpose"
# Kept in step with backend/tests/e2e/test_agent_replacement_recovery.py.
MIGRATE_LABEL = "+migrate"
MIGRATE_SECONDS = 150


async def upgrade(context: GlobalContext, target_version: str) -> None:
    if target_version == RAISE_VERSION:
        raise RuntimeError(RAISE_MESSAGE)
    if target_version == COMMAND_VERSION:
        await execute_commands(
            component="server",
            version="previous",
            commands=["sh", "-c", "echo step-output-1; echo step-output-2; exit 3"],
        )
    if target_version.endswith(MIGRATE_LABEL):
        await execute_commands(
            component="server",
            version="previous",
            commands=[
                "sh",
                "-c",
                "echo migration-started; sleep "
                + str(MIGRATE_SECONDS)
                + "; echo migration-done",
            ],
        )
    print(f"failing-actions: nothing to do for {target_version}")
