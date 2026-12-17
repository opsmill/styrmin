"""Server management commands for Styrmin CLI."""

import asyncio
from pathlib import Path
from typing import Optional

import uvicorn
from cyclopts import App
from rich.console import Console

from styrmin_backend import config
from styrmin_backend.db.migrate import DatabaseMigrationError, migrate_database
from styrmin_backend.server.logging import configure_logging
from styrmin_backend.services.telemetry.state import log_startup_message

server_app = App(name="server", help="Server management commands.")
console = Console()


@server_app.command
def start(
    host: str = "",
    port: int = 8000,
    workers: int = 1,
    reload: bool = False,
    config_file: Optional[Path] = None,
) -> None:
    """Start the Styrmin server.

    Args:
        host: Host to bind to.
        port: Port to bind to.
        workers: Number of worker processes.
        reload: Enable auto-reload for development.
        config_file: Path to configuration file.
    """
    # Load configuration if provided
    if config_file:
        config.SETTINGS.initialize(str(config_file))
    else:
        config.SETTINGS.initialize()

    console.print(f"[bold green]Starting Styrmin server on {host}:{port}[/bold green]")

    if reload:
        console.print("[yellow]Auto-reload enabled (development mode)[/yellow]")

    configure_logging(config.SETTINGS.log_level)
    # Before the database step, which waits for the database, so that the line appears even
    # when the database is down (spec 020, FR-010).
    log_startup_message(config.SETTINGS.telemetry)
    # Before uvicorn starts its processes, so that a failed revision stops the command
    # instead of making uvicorn restart its processes without end (spec 034, research R1).
    try:
        asyncio.run(
            migrate_database(apply=config.SETTINGS.database.db_migrate_on_start)
        )
    except DatabaseMigrationError as exc:
        console.print(str(exc), style="bold red", markup=False, soft_wrap=True)
        raise SystemExit(1) from exc

    uvicorn.run(
        "styrmin_backend.server.app:app",
        host=host,
        port=port,
        workers=workers if not reload else 1,  # Workers not supported with reload
        reload=reload,
    )
