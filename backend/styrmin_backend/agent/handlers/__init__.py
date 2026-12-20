"""Agent operation handlers: one handler per operation kind.

Importing this package registers every handler with
:func:`styrmin_backend.agent.runtime.loop.register_handler`. The operation
loop imports it before it starts, so a kind without a module here fails with
``HANDLER_MISSING``.
"""

from styrmin_backend.agent.handlers import (
    run_job_command,
    sync_bsl,
    update_instance,
)

__all__ = ["run_job_command", "sync_bsl", "update_instance"]
