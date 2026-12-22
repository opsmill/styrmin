"""The agent pod, where an action runs, has no server settings and no database (spec 029, critique E1)."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "styrmin_backend.services.driver.exceptions",
        "styrmin_backend.workflows.local_driver",
    ],
)
def test_module_imports_with_an_empty_environment(module: str) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys; import {module}; "
            "assert 'styrmin_backend.config' not in sys.modules; "
            "assert 'sqlalchemy' not in sys.modules",
        ],
        env={"PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
