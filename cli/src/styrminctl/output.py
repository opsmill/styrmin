"""Shared output formatting and parsing utilities for styrminctl."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text
from styrmin_sdk.exceptions import ResourceNotFoundError, StyrminError

console = Console()


def literal(value: object) -> Text:
    """Return ``value`` as text that the console prints exactly as given.

    Rich reads ``[...]`` in a printed string as markup and ``:name:`` as an
    emoji code: ``[prod] copy before upgrade`` would print without
    ``[prod]``, and ``Data copied from [/var/lib/pg]`` would raise
    ``MarkupError``. Print every value that comes from a user or from the
    server through this function. The console's highlighter still colours
    numbers and ids, as it does for a printed string.
    """
    return console.highlighter(str(value))


def print_field(label: str, value: object) -> None:
    """Print one ``  label: value`` line of a ``get`` command, with ``value`` printed literally."""
    console.print(Text.assemble(f"  {label}: ", literal(value)))


def parse_json_argument(value: str | None) -> Any | None:  # noqa: ANN401
    """Parse a JSON argument that can be either a file path (prefixed with @) or inline JSON.

    Args:
        value: The raw string from the CLI argument. None if not provided.

    Returns:
        Parsed JSON as a Python object, or None.

    Raises:
        ValueError: If the JSON is invalid or file cannot be read.
    """
    if value is None:
        return None

    if value.startswith("@"):
        file_path = Path(value[1:])
        if not file_path.exists():
            raise ValueError(f"Config file not found: {file_path}")
        try:
            return json.loads(file_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON in file {file_path}: {e}") from e

    try:
        return json.loads(value)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON: {e}") from e


def print_table(rows: list[dict[str, Any]], columns: list[str], title: str = "") -> None:
    """Print a list of objects as a Rich table.

    Each cell is printed literally: a value with ``[...]`` in it is not read as markup.
    """
    table = Table(title=title)
    for col in columns:
        table.add_column(col, style="cyan")
    for row in rows:
        table.add_row(*[Text(str(row.get(col, ""))) for col in columns])
    console.print(table)


def print_error(message: str) -> None:
    """Print an error message, after a red ``Error:``. The message is printed literally."""
    console.print(Text.assemble(("Error:", "red"), " ", literal(message)))


def print_success(message: str) -> None:
    """Print a success message, after a green ``Success:``. The message is printed literally."""
    console.print(Text.assemble(("Success:", "green"), " ", literal(message)))


def print_warning(message: str) -> None:
    """Print a warning message, after a yellow ``Warning:``. The message is printed literally."""
    console.print(Text.assemble(("Warning:", "yellow"), " ", literal(message)))


@contextmanager
def styrmin_error_handler(not_found_hint: str = "") -> Generator[None]:
    """Catch StyrminError and ValueError, print a friendly message, and exit.

    ``not_found_hint`` is printed on its own line after a not-found error from the server.
    """
    try:
        yield
    except (StyrminError, ValueError) as e:
        print_error(str(e))
        if not_found_hint and isinstance(e, ResourceNotFoundError):
            console.print(not_found_hint, markup=False)
        raise SystemExit(1) from e
