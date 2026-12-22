"""The bundled drivers' actions in the sandbox format (specs/agent-without-prefect, FR-032).

Each example driver's ``actions.py`` passes the load-time check (FR-031). The
upgrade hooks that run a migration select the component and the version and
pass no image: Styrmin resolves the image from the component profile of the
target version (research R8), so the hooks no longer rebuild an image tag
(018-component-image-overrides FR-012).

``tests/unit/agent/actions/test_monty_host.py`` runs every bundled hook in Monty
and checks its primitive calls in order.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from styrmin_backend.services.driver.loaders import get_local_driver_loader

_EXAMPLES = Path(__file__).resolve().parents[3] / "driver" / "examples"
_DRIVERS = sorted(path.parent.name for path in _EXAMPLES.glob("*/actions.py"))
_MIGRATING_DRIVERS = ["infrahub", "infrahub-enterprise", "simple-app"]


def _calls(driver: str, name: str) -> list[ast.Call]:
    tree = ast.parse((_EXAMPLES / driver / "actions.py").read_text())
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == name
    ]


def test_every_example_driver_with_actions_is_listed() -> None:
    assert set(_DRIVERS) == {
        "infrahub",
        "infrahub-enterprise",
        "semaphore",
        "simple-app",
        "slurpit",
    }


@pytest.mark.parametrize("driver", _DRIVERS)
def test_example_driver_loads_with_its_actions(driver: str) -> None:
    # Loading runs the load-time check of actions.py (check_driver_actions).
    loaded = get_local_driver_loader(str(_EXAMPLES / driver)).load_driver()

    assert loaded.actions_source == (_EXAMPLES / driver / "actions.py").read_text()


@pytest.mark.parametrize("driver", _MIGRATING_DRIVERS)
def test_the_migration_runs_as_the_target_server_without_an_image(driver: str) -> None:
    (call,) = _calls(driver, "execute_commands")
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}

    assert set(keywords) == {"component", "version", "commands"}
    assert ast.literal_eval(keywords["component"]) == "server"
    assert ast.literal_eval(keywords["version"]) == "target"


@pytest.mark.parametrize("driver", _MIGRATING_DRIVERS)
def test_the_upgrade_no_longer_reads_the_component_image(driver: str) -> None:
    assert _calls(driver, "get_component_images") == []
