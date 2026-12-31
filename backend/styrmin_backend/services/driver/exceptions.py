from typing import Any, Literal

from styrmin_sdk.driver_format.errors import (
    DeserializationError as DeserializationError,
    DriverDefinitionError as DriverDefinitionError,
    DriverError,
    DriverLoadingError as DriverLoadingError,
    MissingDriverSpecificationError as MissingDriverSpecificationError,
    ParsingError as ParsingError,
    ValidationError as ValidationError,
)

from styrmin_backend.services.driver.models.resources.actions import HookKind


class ActionSourceMissingError(DriverError):
    """A driver version declares an action for a hook and mode, and its ``actions.py`` is not stored.

    Raised by hook resolution (``services/driver/hooks.py``). The agent runs a
    hook from the ``actions.py`` text stored with the driver version
    (``actions_source``, research R10). A driver version loaded before Styrmin
    stored that text has none, so its hooks cannot run until the driver is loaded
    again. ``hook`` and ``mode`` name the hook step that cannot run.
    """

    error_code = "ACTION_SOURCE_MISSING"
    default_message = "The actions.py of the driver version is not stored"

    def __init__(
        self,
        *,
        driver_name: str,
        driver_version_label: str,
        actions: list[str],
        hook: HookKind,
        mode: Literal["pre", "core", "post"],
        load_command: str,
    ) -> None:
        self.driver_name = driver_name
        self.driver_version_label = driver_version_label
        self.actions = actions
        self.hook = hook
        self.mode = mode
        self.load_command = load_command
        super().__init__(
            f"Driver version {driver_name} {driver_version_label} declares the action "
            f"{', '.join(actions)} for the {hook.value} hook, mode {mode}, but Styrmin "
            "has not stored its actions.py, so the hook cannot run. Load the driver "
            f"again: {load_command}. Then request the change again; a deployment whose "
            "creation failed must be deleted and created again."
        )

    @property
    def error_metadata(self) -> dict[str, Any]:
        return {
            "driver": self.driver_name,
            "driver_version": self.driver_version_label,
            "actions": self.actions,
            "hook": self.hook.value,
            "mode": self.mode,
        }
