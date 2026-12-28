"""This module serves as the entry point for the Styrmin FastAPI application."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger

from styrmin_backend import config
from styrmin_backend.api import init_graphql_router
from styrmin_backend.api.rest import init_rest_router
from styrmin_backend.db.migrate import DatabaseMigrationError, migrate_database
from styrmin_backend.db.utils import wait_for_database
from styrmin_backend.server.logging import configure_logging
from styrmin_backend.services.agent_operations.sweeper import run_sweeper
from styrmin_backend.services.exceptions import AgentProtocolMismatchError
from styrmin_backend.api.auth.agent_protocol import agent_protocol_mismatch_handler
from styrmin_backend.services.auth.bootstrap import (
    bootstrap_default_admin_from_settings,
    ensure_agent_token_from_settings,
)
from styrmin_backend.services.ingress_controller.driver import (
    initialize_internal_drivers,
)
from styrmin_backend.services.telemetry.install import ensure_install_id
from styrmin_backend.services.telemetry.state import log_startup_message
from styrmin_backend.services.utilities.utilities import initialize_utilities
from styrmin_backend.workflows.dependency import get_manager

# Path to the built frontend assets (relative to repo root)
FRONTEND_DIST = (
    Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "dist"
)


async def app_initialization(_: FastAPI) -> None:
    """Initialize the application by setting up the database and logging.

    This function is called during the application startup phase.
    All necessary setup to be done before the application starts serving requests
    should be included here.
    """

    config.SETTINGS.initialize_and_exit()

    configure_logging(config.SETTINGS.log_level)

    # Before the database wait, so that the line appears even when the database is down (FR-010).
    # A no-op when `styrmin server start` logged it in this process.
    log_startup_message(config.SETTINGS.telemetry)

    await wait_for_database()
    try:
        await migrate_database(apply=config.SETTINGS.database.db_migrate_on_start)
    except DatabaseMigrationError as error:
        # Raised again, so uvicorn stops the start and exits with code 3.
        logger.error("{}", error)
        raise

    # Seed the default admin user (no-op if it already exists). See ADR-016.
    await bootstrap_default_admin_from_settings()

    # Make STYRMIN_AGENT_TOKEN the only session of styrmin-agent, when set (research R2).
    await ensure_agent_token_from_settings()

    # Created whether telemetry is on or off; a failure only logs a warning (spec 020).
    await ensure_install_id()

    # Initialize the Prefect manager
    prefect_manager = get_manager()
    await prefect_manager.initialize()  # type: ignore  # Prefect Flow.__call__ overload resolution

    # Initialize the utilities
    await initialize_utilities()

    # Initialize internal drivers (ingress controller)
    await initialize_internal_drivers()


async def shutdown(_: FastAPI) -> None:
    """Shutdown the application gracefully."""
    logger.info("Application shutdown complete")


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator:
    await app_initialization(application)
    # Expired leases, unclaimed agent operations and reservation repair
    # (specs/agent-without-prefect, research R3); every replica runs one.
    sweeper = asyncio.create_task(run_sweeper(), name="agent-operation-sweeper")
    try:
        yield
    finally:
        sweeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweeper
        await shutdown(application)


def create_app() -> FastAPI:
    app = FastAPI(
        title="OpsMill Styrmin-MVP Platform",
        lifespan=lifespan,
    )

    # CORS middleware for development (Vite dev server)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # An agent of another release gets HTTP 426 on any route (research R12).
    app.add_exception_handler(
        AgentProtocolMismatchError,
        agent_protocol_mismatch_handler,  # type: ignore[arg-type]
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "healthy"}

    # Setup the REST router
    app.include_router(init_rest_router())

    # Setup the GraphQL router
    app.include_router(init_graphql_router(), prefix="/graphql")

    # Serve frontend static files in production
    if FRONTEND_DIST.is_dir():
        # Serve bundled JS/CSS assets (directory may not exist in dev builds)
        assets_dir = FRONTEND_DIST / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        # Serve static files (favicon, etc.)
        app.mount("/static", StaticFiles(directory=FRONTEND_DIST), name="static")

        # SPA catch-all: serve index.html for any unmatched route so client-side
        # routing works on page refresh.
        index_html = FRONTEND_DIST / "index.html"

        @app.get("/{full_path:path}")
        async def spa_fallback(full_path: str) -> FileResponse:  # noqa: ARG001
            return FileResponse(index_html)

    return app


app = create_app()
