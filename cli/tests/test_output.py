"""Tests for the shared output helpers of styrminctl."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from styrmin_sdk.exceptions import StyrminError
from styrminctl.output import print_error, print_field, print_success, print_table, print_warning, styrmin_error_handler

if TYPE_CHECKING:
    from collections.abc import Callable

#: Text that Rich reads as markup, as an emoji code, or as an escape when it prints a string.
LITERAL_TEXTS = [
    pytest.param("[prod] copy before upgrade", id="markup-tag"),
    pytest.param("Data copied from [/var/lib/pg]", id="closing-tag"),
    pytest.param("[bold]not bold[/bold]", id="style-tags"),
    pytest.param(":warning: taken before the upgrade", id="emoji-code"),
    pytest.param("copied to C:\\backups\\", id="trailing-backslash"),
]


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep Rich from wrapping the printed lines."""
    monkeypatch.setenv("COLUMNS", "200")


@pytest.mark.parametrize(
    ("helper", "prefix"),
    [
        pytest.param(print_error, "Error:", id="error"),
        pytest.param(print_success, "Success:", id="success"),
        pytest.param(print_warning, "Warning:", id="warning"),
    ],
)
@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_message_helpers_print_the_message_literally(
    capsys: pytest.CaptureFixture[str], helper: Callable[[str], None], prefix: str, text: str
) -> None:
    message = f"Backup '{text}' created"

    helper(message)

    assert capsys.readouterr().out == f"{prefix} {message}\n"


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_print_field_prints_the_value_literally(capsys: pytest.CaptureFixture[str], text: str) -> None:
    print_field("Description", text)

    assert capsys.readouterr().out == f"  Description: {text}\n"


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_print_table_prints_each_cell_literally(capsys: pytest.CaptureFixture[str], text: str) -> None:
    print_table([{"name": text, "description": f"notes: {text}"}], columns=["name", "description"])

    row = next(line for line in capsys.readouterr().out.splitlines() if "notes:" in line)
    cells = [cell.strip() for cell in row.strip("│ ").split("│")]
    assert cells == [text, f"notes: {text}"]


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_error_handler_prints_a_server_message_literally(capsys: pytest.CaptureFixture[str], text: str) -> None:
    message = f'A backup named "{text}" already exists for this deployment. Choose a different name.'

    with pytest.raises(SystemExit) as exc, styrmin_error_handler():
        raise StyrminError(message)

    assert exc.value.code == 1
    assert capsys.readouterr().out == f"Error: {message}\n"
