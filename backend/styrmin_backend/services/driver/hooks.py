"""Hook resolution: the functions the agent runs for the actions a driver version declares.

A driver version declares an action for a hook and mode with an ``Action`` row.
Resolution reads the declared actions and returns, for each declared hook and
mode, a :class:`HookCall`: the action's name and the function its ``location``
names. The agent runs that function in the action sandbox from the
``actions.py`` text stored with the driver version (``actions_source``,
specs/agent-without-prefect research R7 and R10), so no Prefect deployment is
looked up. A declared pair of a driver version without a stored
``actions_source`` raises :class:`ActionSourceMissingError`, so a hook is never
skipped silently (spec 029, FR-005).

:func:`load_command_for` gives the command that loads a driver version again,
which stores its ``actions_source``.
"""

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from styrmin_backend.services.driver.driver_directory import redact_user_info
from styrmin_backend.domain.agent_operations import HookCall
from styrmin_backend.services.driver.exceptions import ActionSourceMissingError
from styrmin_backend.services.driver.labels import (
    format_driver_version_label,
)
from styrmin_backend.services.driver.models.resources.actions import HookKind

if TYPE_CHECKING:
    from styrmin_backend.db.models import Action, ApplicationDriverVersion
    from styrmin_backend.services.unit_of_work import UnitOfWork

type HookMode = Literal["pre", "core", "post"]


@dataclass(frozen=True)
class UpgradeHooks:
    """The hook calls of the upgrade hook of a driver version that declares ``upgrade``/``core``."""

    core: HookCall
    pre: HookCall | None
    post: HookCall | None


def load_command_for(driver_version: ApplicationDriverVersion) -> str:
    """Return the ``styrminctl`` command that loads ``driver_version`` again.

    Loading the driver again stores the ``actions.py`` text of the actions it
    declares. The three forms of ``contracts/errors.md``:

    - local: ``styrminctl drivers load-local-version <source_path>``;
    - git from the repository root: ``styrminctl drivers load-version <repository> <branch>``;
    - git from a driver directory: the same, then ``--driver-directory <source_path>``.

    Each value is shell-quoted when it needs to be, and the repository URL has
    its user info removed. Raises ``ValueError`` for a source type that
    ``styrminctl`` does not load (``internal``); such driver versions declare
    no action, so hook resolution never asks for their command.
    """
    if driver_version.source_type == "local" and driver_version.source_path:
        return shlex.join(
            ["styrminctl", "drivers", "load-local-version", driver_version.source_path]
        )
    if driver_version.source_type == "git":
        arguments = [
            "styrminctl",
            "drivers",
            "load-version",
            redact_user_info(driver_version.source_repository),
        ]
        if driver_version.source_branch:
            arguments.append(driver_version.source_branch)
        if driver_version.source_path:
            arguments += ["--driver-directory", driver_version.source_path]
        return shlex.join(arguments)
    msg = (
        f"No styrminctl command loads a driver version of source type "
        f"{driver_version.source_type!r}"
    )
    raise ValueError(msg)


def _declared_action_names(
    actions: Sequence[Action], hook: HookKind, mode: HookMode
) -> list[str]:
    """Return the names of the declared actions of one hook and mode, in the order given."""
    return [
        action.name
        for action in actions
        if action.hook == hook.value and action.mode == mode
    ]


def _hook_calls(
    driver_version: ApplicationDriverVersion,
    application_name: str,
    pairs: Sequence[tuple[HookKind, HookMode]],
    *,
    declared: Sequence[Action],
) -> list[HookCall | None]:
    """Resolve each hook and mode pair of ``pairs``, in order, to the function to run.

    A pair with no declared action resolves to None. A declared pair resolves to
    its action's name and the function named by the action's ``location``; the
    agent runs that function from the stored ``actions_source`` (research R7,
    R10). The first declared pair of ``pairs`` raises ``ActionSourceMissingError``
    when the driver version has no stored ``actions_source``, so the error names
    the same hook step on every run.
    """
    calls: list[HookCall | None] = []
    for hook, mode in pairs:
        actions = [
            action
            for action in declared
            if action.hook == hook.value and action.mode == mode
        ]
        if not actions:
            calls.append(None)
            continue
        if not driver_version.actions_source:
            raise ActionSourceMissingError(
                driver_name=application_name,
                driver_version_label=format_driver_version_label(
                    version=driver_version.version,
                    content_hash=driver_version.content_hash,
                    source_commit_sha=driver_version.source_commit_sha,
                ),
                actions=[action.name for action in actions],
                hook=hook,
                mode=mode,
                load_command=load_command_for(driver_version),
            )
        action = actions[0]
        calls.append(
            HookCall(
                action_name=action.name,
                function=action.location.split("::")[-1],
            )
        )
    return calls


async def resolve_setup_hooks(
    driver_version: ApplicationDriverVersion,
    application_name: str,
    *,
    uow: UnitOfWork,
) -> tuple[HookCall | None, HookCall | None]:
    """Return the ``(pre, post)`` hook calls of the setup hook of a driver version.

    Each is None when the driver version declares no action for it. Raises
    ``ActionSourceMissingError`` when one is declared and the driver version has
    no stored ``actions_source``.
    """
    declared = await uow.actions.list_by_driver_version(driver_version.id)
    pre, post = _hook_calls(
        driver_version,
        application_name,
        [(HookKind.SETUP, "pre"), (HookKind.SETUP, "post")],
        declared=declared,
    )
    return pre, post


async def resolve_upgrade_hooks(
    driver_version: ApplicationDriverVersion,
    application_name: str,
    *,
    uow: UnitOfWork,
) -> UpgradeHooks | None:
    """Return the hook calls of the upgrade hook of a driver version.

    None when the driver version declares no ``upgrade``/``core`` action: the
    change is then a plain update, and ``pre`` and ``post`` are not resolved
    (research R-012). Otherwise resolves ``core``, ``pre`` and ``post``, and
    raises ``ActionSourceMissingError`` for ``core`` when the driver version has
    no stored ``actions_source``.
    """
    declared = await uow.actions.list_by_driver_version(driver_version.id)
    if not _declared_action_names(declared, HookKind.UPGRADE, "core"):
        return None
    core, pre, post = _hook_calls(
        driver_version,
        application_name,
        [
            (HookKind.UPGRADE, "core"),
            (HookKind.UPGRADE, "pre"),
            (HookKind.UPGRADE, "post"),
        ],
        declared=declared,
    )
    # ``core`` is declared, so ``_hook_calls`` resolved it or raised.
    assert core is not None
    return UpgradeHooks(core=core, pre=pre, post=post)
