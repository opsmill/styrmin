"""Shared output formatting and parsing utilities for styrminctl."""

from __future__ import annotations

import json
from collections.abc import Collection, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from rich.cells import cell_len
from rich.console import Console
from rich.table import Table
from rich.text import Text
from styrmin_sdk.exceptions import ResourceAlreadyExistsError, ResourceNotFoundError, StyrminError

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
    """Print one ``  label: value`` line of a ``get`` command, with ``value`` printed literally.

    The later lines of a value with several lines, and the lines Rich wraps a
    long value into, start under the first line of the value, not at column 0.
    """
    field = Table.grid(padding=(0, 1, 0, 0))
    field.add_column(no_wrap=True)
    field.add_column(overflow="fold")
    field.add_row(Text(f"  {label}:"), literal(value))
    console.print(field)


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


def _text_width(header: str, values: list[str]) -> int:
    """The width of the longest line of a column's header and values."""
    return max(cell_len(line) for text in (header, *values) for line in (text.splitlines() or [""]))


def print_table(
    rows: list[dict[str, Any]],
    columns: list[str],
    title: str = "",
    *,
    whole: Collection[str] = (),
    shrink_first: str | None = None,
) -> None:
    """Print a list of objects as a Rich table.

    Each cell is printed literally: a value with ``[...]`` in it is not read as markup.

    When the table is wider than the console, Rich wraps or cuts the widest
    columns first. A column in ``whole`` is never wrapped or cut, so that a
    value such as an id can be copied. The ``shrink_first`` column gives up its
    width before the other columns, down to the width of its header.
    """
    cells = {col: [str(row.get(col, "")) for row in rows] for col in columns}
    widths = {col: _text_width(col, cells[col]) for col in columns}
    # Rich's default box draws a line at each edge and between columns, and pads each cell with one space on each side.
    excess = sum(widths.values()) + 3 * len(columns) + 1 - console.width
    table = Table(title=title)
    for col in columns:
        if col in whole:
            table.add_column(col, style="cyan", no_wrap=True, min_width=widths[col])
        elif col == shrink_first and excess > 0:
            table.add_column(col, style="cyan", max_width=max(cell_len(col), widths[col] - excess))
        else:
            table.add_column(col, style="cyan")
    for index in range(len(rows)):
        table.add_row(*[Text(cells[col][index]) for col in columns])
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
    When a backup name is taken, the server returns the id of the backup that has
    it as ``existing_backup_id``; it is printed on its own line, so it can be copied.
    """
    try:
        yield
    except (StyrminError, ValueError) as e:
        print_error(str(e))
        if not_found_hint and isinstance(e, ResourceNotFoundError):
            console.print(not_found_hint, markup=False)
        if isinstance(e, ResourceAlreadyExistsError) and (existing_backup_id := e.extensions.get("existing_backup_id")):
            console.print(literal(f"Id of the backup that already has this name: {existing_backup_id}"))
        raise SystemExit(1) from e
