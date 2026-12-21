"""Unit tests for hook resolution (specs/agent-without-prefect T062, spec 029 FR-005).

The truth table of hook resolution, read through ``resolve_setup_hooks`` and
``resolve_upgrade_hooks``: a hook and mode with no declared action resolves to
None; a declared one resolves to a ``HookCall`` with the action's name and the
function its ``location`` names, which the agent runs from the stored
``actions_source``; a declared one of a driver version without a stored
``actions_source`` raises ``ActionSourceMissingError``, whose message names every
declared action of the pair and the command that loads the driver again. No
Prefect deployment is looked up.
"""

from pathlib import Path
from typing import Literal

import pytest

from styrmin_backend.db.models import Action, ApplicationDriverVersion
from styrmin_backend.domain.agent_operations import HookCall
from styrmin_backend.services.driver import ApplicationDriver
from styrmin_backend.services.driver.exceptions import ActionSourceMissingError
from styrmin_backend.services.driver.hooks import (
    ActionRegistrationKey,
    UpgradeHooks,
    load_command_for,
    resolve_setup_hooks,
    resolve_upgrade_hooks,
)
from styrmin_backend.services.driver.loaders import get_local_driver_loader
from styrmin_backend.services.driver.models.resources.actions import HookKind
from styrmin_backend.services.driver.models.structure.source import GitSource

# Loads drivers whose actions.py is still in the Prefect format (until T063-T065).
pytestmark = pytest.mark.usefixtures("old_format_driver_actions_allowed")

_REPOSITORY_ROOT = Path(__file__).resolve().parents[5]
_SIMPLE_APP = _REPOSITORY_ROOT / "driver" / "examples" / "simple-app"

DRIVER = "my-app"
SUPPORTED_VERSIONS = ">=1.0.0"
CONTENT_HASH = "0a7d3f1" + "e" * 57
COMMIT_SHA = "9b1e2c4" + "f" * 33
LOCAL_PATH = "/styrmin/drivers/my-app"
REPOSITORY = "https://github.com/opsmill/drivers"
SOURCE = "async def pre_setup(context):\n    print('ready')\n"

Mode = Literal["pre", "core", "post"]


def _local_version(source: str | None = SOURCE) -> ApplicationDriverVersion:
    return ApplicationDriverVersion(
        version="1",
        application_supported_versions=SUPPORTED_VERSIONS,
        source_type="local",
        source_repository="",
        source_path=LOCAL_PATH,
        content_hash=CONTENT_HASH,
        actions_source=source,
    )


def _git_version(
    driver_directory: str | None = None, source: str | None = SOURCE
) -> ApplicationDriverVersion:
    return ApplicationDriverVersion(
        version="1",
        application_supported_versions=SUPPORTED_VERSIONS,
        source_type="git",
        source_repository=REPOSITORY,
        source_branch="main",
        source_path=driver_directory,
        source_commit_sha=COMMIT_SHA,
        actions_source=source,
    )


async def _declare(
    uow, driver_version: ApplicationDriverVersion, *actions: tuple[str, str, str]
) -> None:
    """Store the ``(name, hook, mode)`` actions that ``driver_version`` declares.

    Each action's function is ``run_<name>``.
    """
    for name, hook, mode in actions:
        await uow.actions.create(
            Action(
                name=name,
                description=name,
                location=f"actions.py::run_{name}",
                hook=hook,
                mode=mode,
                application_driver_version_id=driver_version.id,
            )
        )


def _call(name: str) -> HookCall:
    return HookCall(action_name=name, function=f"run_{name}")


# --- The truth table --------------------------------------------------------


async def test_no_declared_action_resolves_to_none(uow) -> None:
    driver_version = _local_version()
    # Actions of another hook and mode, and of another driver version, do not count.
    await _declare(uow, driver_version, ("post_setup", "setup", "post"))
    await _declare(uow, _local_version(), ("pre_setup", "setup", "pre"))

    pre, post = await resolve_setup_hooks(driver_version, DRIVER, uow=uow)

    assert (pre, post) == (None, _call("post_setup"))


async def test_declared_action_resolves_to_its_function(uow) -> None:
    driver_version = _local_version()
    await _declare(uow, driver_version, ("pre_setup", "setup", "pre"))

    pre, post = await resolve_setup_hooks(driver_version, DRIVER, uow=uow)

    assert (pre, post) == (_call("pre_setup"), None)


async def test_declared_action_without_a_stored_source_raises_naming_every_action(
    uow,
) -> None:
    driver_version = _local_version(source=None)
    await _declare(
        uow,
        driver_version,
        ("warm_cache", "upgrade", "core"),
        ("migrate_schema", "upgrade", "core"),
        ("pre_upgrade", "upgrade", "pre"),
    )

    with pytest.raises(ActionSourceMissingError) as raised:
        await resolve_upgrade_hooks(driver_version, DRIVER, uow=uow)

    error = raised.value
    message = str(error)
    assert error.error_code == "ACTION_SOURCE_MISSING"
    assert error.hook is HookKind.UPGRADE
    assert error.mode == "core"
    assert sorted(error.actions) == ["migrate_schema", "warm_cache"]
    for part in (
        DRIVER,
        "1@0a7d3f1",
        "migrate_schema",
        "warm_cache",
        "upgrade hook",
        "mode core",
        "Load the driver again",
        f"styrminctl drivers load-local-version {LOCAL_PATH}",
        "request the change again",
    ):
        assert part in message
    # An action of another mode of the hook is not named.
    assert "pre_upgrade" not in message


async def test_without_any_declared_action_a_missing_source_is_not_an_error(
    uow,
) -> None:
    driver_version = _git_version(source=None)

    assert await resolve_setup_hooks(driver_version, DRIVER, uow=uow) == (None, None)
    assert await resolve_upgrade_hooks(driver_version, DRIVER, uow=uow) is None


# --- resolve_setup_hooks ----------------------------------------------------


async def test_setup_hooks_resolve_pre_and_post(uow) -> None:
    driver_version = _git_version()
    await _declare(
        uow,
        driver_version,
        ("pre_setup", "setup", "pre"),
        ("post_setup", "setup", "post"),
    )

    hooks = await resolve_setup_hooks(driver_version, DRIVER, uow=uow)

    assert hooks == (_call("pre_setup"), _call("post_setup"))


async def test_setup_hooks_name_pre_first_when_the_source_is_missing(uow) -> None:
    """The failed hook step is the same on every run: ``pre`` before ``post``."""
    driver_version = _git_version(source=None)
    await _declare(
        uow,
        driver_version,
        ("pre_setup", "setup", "pre"),
        ("post_setup", "setup", "post"),
    )

    with pytest.raises(ActionSourceMissingError) as raised:
        await resolve_setup_hooks(driver_version, DRIVER, uow=uow)

    assert raised.value.hook is HookKind.SETUP
    assert raised.value.mode == "pre"


# --- resolve_upgrade_hooks --------------------------------------------------


async def test_upgrade_hooks_are_none_without_a_declared_core_action(uow) -> None:
    """A version without ``upgrade``/``core`` is upgraded as a plain update (R-012)."""
    driver_version = _git_version(source=None)
    await _declare(
        uow,
        driver_version,
        ("pre_upgrade", "upgrade", "pre"),
        ("post_upgrade", "upgrade", "post"),
        ("pre_setup", "setup", "pre"),
    )

    assert await resolve_upgrade_hooks(driver_version, DRIVER, uow=uow) is None


async def test_upgrade_hooks_resolve_core_pre_and_post(uow) -> None:
    driver_version = _git_version()
    await _declare(
        uow,
        driver_version,
        ("upgrade", "upgrade", "core"),
        ("pre_upgrade", "upgrade", "pre"),
        ("post_upgrade", "upgrade", "post"),
    )

    hooks = await resolve_upgrade_hooks(driver_version, DRIVER, uow=uow)

    assert hooks == UpgradeHooks(
        core=_call("upgrade"), pre=_call("pre_upgrade"), post=_call("post_upgrade")
    )


async def test_upgrade_hooks_with_core_only(uow) -> None:
    driver_version = _git_version()
    await _declare(uow, driver_version, ("upgrade", "upgrade", "core"))

    hooks = await resolve_upgrade_hooks(driver_version, DRIVER, uow=uow)

    assert hooks == UpgradeHooks(core=_call("upgrade"), pre=None, post=None)


def test_key_of_a_loaded_local_driver_equals_the_key_of_its_stored_version() -> None:
    """The load registers under the key that hook resolution looks up (FR-006)."""
    driver_object = get_local_driver_loader(str(_SIMPLE_APP)).load_driver()
    assert driver_object.content_hash is not None
    stored = ApplicationDriverVersion(
        version=driver_object.driver_spec.spec.version,
        application_supported_versions=driver_object.driver_spec.spec.supported_versions,
        source_type="local",
        source_repository="",
        source_path=str(_SIMPLE_APP),
        content_hash=driver_object.content_hash,
    )

    key = ActionRegistrationKey.key_for_driver_object(driver_object)

    assert key == ActionRegistrationKey.key_for_version(
        stored, driver_object.driver_spec.metadata.name
    )
    assert key.directory == str(_SIMPLE_APP)
    assert key.fingerprint == driver_object.content_hash[:7]


@pytest.mark.parametrize("driver_directory", [None, "drivers/simple-app"])
def test_key_of_a_loaded_git_driver_equals_the_key_of_its_stored_version(
    driver_directory: str | None,
) -> None:
    local = get_local_driver_loader(str(_SIMPLE_APP)).load_driver()
    driver_object = ApplicationDriver(
        source=GitSource(
            repository=REPOSITORY,
            branch="main",
            token="token",
            driver_directory=driver_directory,
        ),
        driver_spec=local.driver_spec,
        values_template=local.values_template,
        source_commit_sha=COMMIT_SHA,
    )
    stored = ApplicationDriverVersion(
        version=local.driver_spec.spec.version,
        application_supported_versions=local.driver_spec.spec.supported_versions,
        source_type="git",
        source_repository=REPOSITORY,
        source_branch="main",
        source_path=driver_directory,
        source_commit_sha=COMMIT_SHA,
    )

    key = ActionRegistrationKey.key_for_driver_object(driver_object)

    assert key == ActionRegistrationKey.key_for_version(
        stored, local.driver_spec.metadata.name
    )
    assert key.directory == driver_directory
    assert key.fingerprint == COMMIT_SHA[:7]


# --- the load command in the error ------------------------------------------


@pytest.mark.parametrize(
    ("driver_version", "command"),
    [
        pytest.param(
            _local_version(),
            f"styrminctl drivers load-local-version {LOCAL_PATH}",
            id="local",
        ),
        pytest.param(
            _git_version(),
            f"styrminctl drivers load-version {REPOSITORY} main",
            id="git-repository-root",
        ),
        pytest.param(
            _git_version("drivers/my-app"),
            f"styrminctl drivers load-version {REPOSITORY} main"
            " --driver-directory drivers/my-app",
            id="git-driver-directory",
        ),
    ],
)
def test_load_command_has_the_form_of_the_source(
    driver_version: ApplicationDriverVersion, command: str
) -> None:
    assert load_command_for(driver_version) == command


def test_load_command_quotes_a_path_with_a_space() -> None:
    driver_version = _local_version()
    driver_version.source_path = "/srv/my drivers/my-app"

    assert (
        load_command_for(driver_version)
        == "styrminctl drivers load-local-version '/srv/my drivers/my-app'"
    )


def test_load_command_removes_the_user_info_of_the_repository() -> None:
    driver_version = _git_version()
    driver_version.source_repository = "https://user:secret@github.com/opsmill/drivers"

    command = load_command_for(driver_version)

    assert "secret" not in command
    assert command == f"styrminctl drivers load-version {REPOSITORY} main"
