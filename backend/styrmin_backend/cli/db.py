"""Database management commands for Styrmin CLI."""

import asyncio
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from alembic.util.exc import CommandError
from cyclopts import App
from rich.console import Console

from styrmin_backend import config
from styrmin_backend.db.migrate import MIGRATIONS_DIR, DatabaseState, migrate_database

db_app = App(name="db", help="Database management commands.")
console = Console()

#: Default downgrade target: one revision back.
RELATIVE_ONE_STEP = "-1"


def _get_alembic_config() -> AlembicConfig:
    """Create an Alembic Config object programmatically (no .ini file)."""
    alembic_cfg = AlembicConfig()
    alembic_cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    return alembic_cfg


def _print(text: str, style: str) -> None:
    """Print ``text`` as it is, on one line, so that a command or a link in it can be copied.

    Without ``markup=False``, Rich would read brackets in an error or a revision as markup.
    """
    console.print(text, style=style, markup=False, soft_wrap=True)


def _migrate(success: str, failure: str) -> None:
    """Apply the pending revisions, whatever ``STYRMIN_DB_MIGRATE_ON_START`` says, and print the outcome."""
    try:
        result = asyncio.run(migrate_database(apply=True))
    except Exception as exc:
        _print(f"{failure}: {exc}", "bold red")
        raise SystemExit(1) from exc
    revision = ", ".join(result.recorded_after)
    if result.state == DatabaseState.UNKNOWN_REVISION:
        # migrate_database() has logged the warning that names the unknown revision.
        _print(
            f"Nothing applied. The database is at revision {revision}.", "bold yellow"
        )
    else:
        _print(f"{success} The database is at revision {revision}.", "bold green")


@db_app.command
def init(
    config_file: Path | None = None,
) -> None:
    """Initialize the database by applying all migrations.

    Args:
        config_file: Path to configuration file.
    """
    # Load configuration
    if config_file:
        config.SETTINGS.initialize(str(config_file))
    else:
        config.SETTINGS.initialize()

    console.print("[bold blue]Initializing database...[/bold blue]")
    _migrate("Database initialized successfully.", "Failed to initialize database")


@db_app.command
def migrate(
    config_file: Path | None = None,
) -> None:
    """Apply all pending database migrations.

    Args:
        config_file: Path to configuration file.
    """
    if config_file:
        config.SETTINGS.initialize(str(config_file))
    else:
        config.SETTINGS.initialize()

    console.print("[bold blue]Applying pending migrations...[/bold blue]")
    _migrate("All migrations applied successfully.", "Migration failed")


@db_app.command
def downgrade(
    revision: str = RELATIVE_ONE_STEP,
    config_file: Path | None = None,
) -> None:
    """Rollback database migrations to a target revision.

    Args:
        revision: Target revision to downgrade to. Defaults to ``-1`` (roll
            back a single revision). A relative target cannot be resolved
            across a merge revision — a merge has more than one predecessor,
            so Alembic raises ``Ambiguous walk``. Pass an explicit target in
            that case: one of the merge's parent revisions to un-apply only
            the merge, or ``base`` to un-apply the whole chain.
        config_file: Path to configuration file.
    """
    if config_file:
        config.SETTINGS.initialize(str(config_file))
    else:
        config.SETTINGS.initialize()

    if revision == RELATIVE_ONE_STEP:
        console.print("[bold blue]Rolling back last migration...[/bold blue]")
    else:
        console.print(f"[bold blue]Downgrading to {revision}...[/bold blue]")

    try:
        alembic_cfg = _get_alembic_config()
        alembic_command.downgrade(alembic_cfg, revision)
        console.print("[bold green]Migration rolled back successfully.[/bold green]")
    except CommandError as exc:
        console.print(f"[bold red]Downgrade failed: {exc}[/bold red]")
        if "ambiguous walk" in str(exc).lower():
            console.print(
                "[yellow]The database is at a merge revision, which has more "
                "than one predecessor. Name the target explicitly, e.g. "
                "'styrmin db downgrade <parent-revision>' to un-apply only the "
                "merge, or 'styrmin db downgrade base' to un-apply "
                "everything.[/yellow]"
            )
        raise SystemExit(1) from exc
    except Exception as exc:
        console.print(f"[bold red]Downgrade failed: {exc}[/bold red]")
        raise SystemExit(1) from exc


@db_app.command
def status(
    config_file: Path | None = None,
) -> None:
    """Show current database migration version.

    Args:
        config_file: Path to configuration file.
    """
    if config_file:
        config.SETTINGS.initialize(str(config_file))
    else:
        config.SETTINGS.initialize()

    try:
        alembic_cfg = _get_alembic_config()
        alembic_command.current(alembic_cfg, verbose=True)
    except Exception as exc:
        console.print(f"[bold red]Failed to get migration status: {exc}[/bold red]")
        raise SystemExit(1) from exc


@db_app.command
def stamp(
    revision: str,
    config_file: Path | None = None,
) -> None:
    """Record REVISION as the database's revision, without running migrations.

    When it starts on a database that an older Styrmin built without recording a
    revision, the server records the revision by itself, so an upgrade does not need
    this command. Use it only for a database whose schema you brought to REVISION by hand.

    Args:
        revision: Revision to record: a revision id, ``head`` or ``base``.
        config_file: Path to configuration file.
    """
    if config_file:
        config.SETTINGS.initialize(str(config_file))
    else:
        config.SETTINGS.initialize()

    _print(f"Stamping database at {revision}...", "bold blue")

    try:
        alembic_cfg = _get_alembic_config()
        alembic_command.stamp(alembic_cfg, revision)
        _print(f"Database stamped at {revision}.", "bold green")
    except Exception as exc:
        _print(f"Failed to stamp database: {exc}", "bold red")
        raise SystemExit(1) from exc
