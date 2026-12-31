"""Subprocess integration tests for import-time log redaction (#573, ADR-016)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TOKEN = "FAKE573-tok-2222"


def test_a_loguru_traceback_shows_no_variable_value(tmp_path: Path) -> None:
    # Loguru's ``diagnose`` prints the value of each variable of a traceback,
    # such as the action token of ``action_api_token`` when its revoke fails.
    # It needs a fresh interpreter because loguru reads LOGURU_DIAGNOSE at first import.
    script = tmp_path / "revoke.py"
    script.write_text(
        "import sys\n"
        "import styrmin_backend\n"
        "from loguru import logger\n"
        "logger.remove()\n"
        "logger.add(sys.stdout, colorize=False)\n"
        "def delete_session(token):\n"
        "    raise RuntimeError('database down')\n"
        "def revoke(token):\n"
        "    delete_session(token)\n"
        "try:\n"
        f"    revoke('{TOKEN}')\n"
        "except RuntimeError:\n"
        "    logger.exception('Could not revoke a driver action token')\n"
    )
    env = {key: value for key, value in os.environ.items() if key != "LOGURU_DIAGNOSE"}

    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )

    assert "RuntimeError: database down" in result.stdout
    assert "delete_session(token)" in result.stdout
    assert TOKEN not in result.stdout.replace(f"revoke('{TOKEN}')", "")
