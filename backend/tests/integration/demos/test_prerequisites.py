"""The record command's prerequisites check against a port that refuses connections (FR-012)."""

from __future__ import annotations

import shutil
import socket
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

from tests.e2e.demos import prerequisites, stack

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


async def test_a_stack_that_refuses_connections_does_not_respond(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chromium = tmp_path / "chrome"
    chromium.touch()
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        prerequisites, "chromium_path", AsyncMock(return_value=chromium)
    )
    monkeypatch.setattr(stack, "check_kube_context", AsyncMock(return_value=None))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"

    messages = await prerequisites.check(
        url,
        ("admin", "not-a-secret"),
        tmp_path / "missing.yml",
        needs_docker=True,
        empty_stack=False,
    )

    assert messages == [
        f"The demo stack does not respond at {url}. Run 'uv run invoke start' first."
    ]
