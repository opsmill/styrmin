# Contract: the module `styrmin_backend.actions` as a driver action sees it in Monty.
#
# The agent provides this module to the sandbox (research R7). The server uses this
# stub to type-check every action when a driver is loaded (FR-031). A driver
# action can import only this module and the standard modules Monty provides.
#
# The agent binds every primitive to the deployment of the running operation. No
# primitive takes a deployment, a namespace, a context or an image (FR-008, FR-009).
# Primitive failures raise built-in exception types inside the sandbox:
#   ValueError       - invalid argument, undeclared component, or `previous` outside an upgrade
#   LookupError      - COMPONENT_NOT_IN_VERSION, REQUIRED_SECRET_MISSING
#   PermissionError  - refused by the server (scope or lease)
#   RuntimeError     - a child task or a Job failed; the message holds the redacted reason
#   TimeoutError     - a wait exceeded its limit
#
# Hook signatures (in the driver's actions.py, no decorators, no other imports):
#   async def <setup hook>(context: GlobalContext) -> None
#   async def <upgrade hook>(context: GlobalContext, target_version: str) -> None
# Plain `def` is also accepted. Use print() to write to the hook step.

from typing import Any, Literal

Version = Literal["previous", "target"]

class GlobalContext:
    """Read-only view of the instance context of the running hook.

    The attributes are those of the existing GlobalContext model
    (python_sdk/src/styrmin_sdk/driver_format/context/models/contexts.py), with
    values in their JSON form. Changing it has no effect on any primitive.
    """

    cluster: Any
    environment: Any
    deployment: Any
    instance: Any
    app: Any
    labels: dict[str, str]
    components: Any
    utilities: list[Any]
    parameters: dict[str, Any]
    services: dict[str, Any]
    deployed_services: list[Any]

async def stop_components(components: list[str]) -> None:
    """Disable the named components through a child task, and wait for it (up to 900 s).

    During an upgrade the child task applies the deployment's desired state, which is
    already the target version, so the target is applied here when it was not yet.
    """

async def start_components(components: list[str]) -> None:
    """Start the named components through a child task, and wait for it (up to 900 s)."""

async def upgrade_deployment_version(target_version: str) -> None:
    """Apply the target instance in the cluster, and wait until its release is ready.

    In an upgrade core hook this is the step that moves the workload to the target
    version (research R8). `target_version` must equal the hook's target_version.
    When the target is already applied (for example by stop_components), it returns.
    """

async def execute_commands(
    component: str, commands: list[str], version: Version = "target"
) -> str:
    """Run `commands` in a Job built from the component profile of the selected version.

    The image, env, envFrom, labels, service account and runtime class come from
    the profile (research R8). Secret references resolve when the Job starts.
    `previous` is accepted only in upgrade hooks. Returns the last 200 lines of
    output; the output is also written to the hook step, redacted.
    """

async def get_component_images(
    component: str, version: Version = "target"
) -> list[str]:
    """Images of the component's containers in the selected version; the component container first."""

async def get_component_labels(
    component: str, version: Version = "target"
) -> dict[str, str]:
    """Pod template labels of the component in the selected version."""
