"""Combined agent entrypoint: kopf operator, status reporter and agent worker.

Runs the kopf operator, the status reporter and the agent agent worker in a
single async event loop using asyncio.gather(). Kopf owns signal handling; a
@kopf.on.cleanup handler bridges shutdown to the other services via a shared
asyncio.Event.

The agent does not import the server's workflows:
``backend/tests/integration/agent/test_agent_imports.py`` checks it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import kopf

# Import handler modules so kopf registers the decorated handlers
import styrmin_backend.operator.handlers.helmrelease  # noqa: F401
import styrmin_backend.operator.handlers.styrmin_deployment  # noqa: F401
import styrmin_backend.operator.handlers.utility_resources  # noqa: F401
import styrmin_backend.operator.janitor  # noqa: F401
from styrmin_backend.agent.runtime.worker import run_worker
from styrmin_backend.agent.status.reporter import run_status_reporter
from styrmin_backend import config

logger = logging.getLogger(__name__)

# Shared shutdown signal: set by kopf cleanup, observed by the other services
_shutdown = asyncio.Event()

#: How often kopf checks whether a timer it stopped has ended its run.
TIMER_EXIT_POLLING_SECONDS = 5.0


# --- Kopf lifecycle handlers ---


@kopf.on.startup()
async def on_startup(settings: kopf.OperatorSettings, **_: Any) -> None:
    """Configure kopf operator settings on startup."""
    operator = config.SETTINGS.operator
    settings.peering.name = operator.peering_name
    settings.peering.mandatory = True
    settings.peering.priority = operator.peering_priority
    # Use a shorter, K8s-valid prefix for handler state annotations
    settings.persistence.finalizer = "styrmin.io/kopf-finalizer"
    settings.persistence.progress_storage = kopf.AnnotationsProgressStorage(
        prefix="styrmin.io",
    )
    # When kopf stops a timer whose run has not ended (resource deleted, filters no longer
    # matching, operator pausing), it checks again after this delay instead of 60 s. A deleted
    # CR keeps its finalizer until then (#446, #461).
    settings.background.cancellation_polling = TIMER_EXIT_POLLING_SECONDS
    logger.info(
        "Kopf operator starting with peering=%s priority=%d",
        operator.peering_name,
        operator.peering_priority,
    )


@kopf.on.cleanup()
async def on_cleanup(**_: Any) -> None:
    """Signal the other services to stop when kopf shuts down."""
    logger.info("Kopf cleanup: signaling the other services to stop")
    _shutdown.set()


# --- Main entrypoint ---


async def main(settings: config.Settings, clusterwide: bool = True) -> None:
    """Run the kopf operator, the status reporter and the agent worker."""
    logger.info(
        "Starting combined operator + status reporter + agent worker (clusterwide=%s)",
        clusterwide,
    )
    await asyncio.gather(
        kopf.operator(clusterwide=clusterwide),
        run_status_reporter(
            shutdown_event=_shutdown,
            graphql_url=settings.url.graphql,
            interval=settings.agent.status_poll_interval,
        ),
        run_worker(
            shutdown_event=_shutdown,
            server_url=settings.url.api,
            max_concurrent_operations=settings.agent.max_concurrent_operations,
        ),
    )
