"""Re-export of ``styrmin_sdk.driver_format.context.validation.resources.exceptions``.

The errors live in the SDK, which the server, the agent and styrmin-driver share (ADR-0089).
"""

from styrmin_sdk.driver_format.context.validation.resources.exceptions import (
    InvalidResourceQuantityError,
    ResourceRequestExceedsLimitError,
    UnknownComponentResourceOverrideError,
)

__all__ = [
    "InvalidResourceQuantityError",
    "ResourceRequestExceedsLimitError",
    "UnknownComponentResourceOverrideError",
]
