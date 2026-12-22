"""Load-time checks of a driver's ``actions.py`` (FR-031, research R7).

The agent runs driver actions in the Monty sandbox, with the primitives of
``styrmin_backend.actions`` as the only host module. When a driver is loaded, the
server refuses an ``actions.py`` that the agent cannot run, before it stores the
driver version:

- an AST check refuses Prefect imports, decorators, and any import other than
  ``styrmin_backend.actions`` and the standard modules that Monty provides;
- Monty's type check, against the stub of the primitives
  (``agent/actions/sandbox_actions.pyi``), refuses unknown primitives, wrong arguments
  and unknown context attributes.

Each refusal raises :class:`IncompatibleDriverActionError`, which names the action,
the file, the line and the reason, and links to the migration page.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pydantic_monty
from styrmin_sdk.driver_format.checks import entrypoint_function_name
from styrmin_sdk.driver_format.models.resources.actions import ActionDefinition

from styrmin_backend.services.exceptions import IncompatibleDriverActionError

MIGRATION_URL = "https://docs.styrmin.app/docs/drivers/migrating-driver-actions"

#: The host module of the primitives, as an action imports it.
PRIMITIVES_MODULE = "styrmin_backend.actions"

#: The stub of the primitives, the same file as ``contracts/action-primitives.pyi``.
PRIMITIVES_STUB_PATH = (
    Path(__file__).resolve().parents[2] / "agent" / "actions" / "sandbox_actions.pyi"
)

#: The standard modules that Monty 1.7.0 provides and an action may import.
#: ``os``, ``pathlib`` and ``sys`` are left out: the sandbox gives them no access to
#: the agent's files or environment, so an action that imports them cannot work.
ALLOWED_STANDARD_MODULES = frozenset(
    {
        "asyncio",
        "base64",
        "binascii",
        "bisect",
        "collections",
        "copy",
        "csv",
        "dataclasses",
        "datetime",
        "decimal",
        "functools",
        "hashlib",
        "itertools",
        "json",
        "math",
        "random",
        "re",
        "statistics",
        "time",
        "typing",
    }
)

#: Limits for running the module body once during the type check. The body of a
#: valid ``actions.py`` only imports and defines functions.
_CHECK_LIMITS = pydantic_monty.ResourceLimits(
    max_memory=64 * 1024 * 1024,
    max_feed_duration_secs=5,
)
_CHECK_REQUEST_TIMEOUT_SECS = 60

_DIAGNOSTIC = re.compile(
    r"^(?P<file>[^:\n]+):(?P<line>\d+):(?P<column>\d+): "
    r"(?P<severity>error|warning)\[(?P<rule>[^\]]+)\] (?P<message>.+)$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class _Refusal:
    line: int | None
    reason: str


def check_driver_actions(
    source: str, actions: list[ActionDefinition], file: str = "actions.py"
) -> None:
    """Refuse an ``actions.py`` that the agent cannot run.

    Args:
        source: The text of ``actions.py``.
        actions: The actions the driver declares in that file.
        file: The file name used in the error.

    Raises:
        IncompatibleDriverActionError: The first refusal, naming the action that
            holds the refused line, or every declared action for a module-level line.
    """
    refusal = _ast_refusal(source) or _type_check_refusal(source, file)
    if refusal is None:
        return
    raise IncompatibleDriverActionError(
        action=_action_at(source, actions, refusal.line),
        file=file,
        line=refusal.line,
        reason=refusal.reason,
        migration_url=MIGRATION_URL,
    )


# ─── AST check ───────────────────────────────────────────────────────


def _ast_refusal(source: str) -> _Refusal | None:
    try:
        tree = ast.parse(source)
    except SyntaxError as err:
        return _Refusal(err.lineno, f"it is not valid Python: {err.msg}")
    for node in ast.walk(tree):
        refusal = _import_refusal(node) or _decorator_refusal(node)
        if refusal is not None:
            return refusal
    return None


def _import_refusal(node: ast.AST) -> _Refusal | None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            refusal = _module_refusal(alias.name, node.lineno)
            if refusal is not None:
                return refusal
        return None
    if not isinstance(node, ast.ImportFrom):
        return None
    if node.level:
        return _Refusal(
            node.lineno,
            "it uses a relative import; an action can import only "
            f"{PRIMITIVES_MODULE} and standard modules",
        )
    module = node.module or ""
    if module == "styrmin_backend":
        names = {alias.name for alias in node.names}
        if names == {"actions"}:
            return None
        return _Refusal(
            node.lineno,
            f"it imports {', '.join(sorted(names - {'actions'}))} from styrmin_backend; "
            f"an action can import only {PRIMITIVES_MODULE}",
        )
    return _module_refusal(module, node.lineno)


def _module_refusal(module: str, line: int) -> _Refusal | None:
    if module == PRIMITIVES_MODULE:
        return None
    root = module.split(".")[0]
    if root == "prefect":
        return _Refusal(
            line,
            f"it imports {module}; driver actions no longer run on Prefect, so the "
            f"action must import its primitives from {PRIMITIVES_MODULE}",
        )
    if root == "styrmin_backend":
        return _Refusal(
            line,
            f"it imports {module}; an action can import only {PRIMITIVES_MODULE} "
            "from styrmin_backend",
        )
    if module in ALLOWED_STANDARD_MODULES:
        return None
    return _Refusal(
        line,
        f"it imports {module}, which the action sandbox does not provide; an action "
        f"can import only {PRIMITIVES_MODULE} and the standard modules "
        f"{', '.join(sorted(ALLOWED_STANDARD_MODULES))}",
    )


def _decorator_refusal(node: ast.AST) -> _Refusal | None:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return None
    if not node.decorator_list:
        return None
    decorator = node.decorator_list[0]
    return _Refusal(
        decorator.lineno,
        f"{node.name} has the decorator @{ast.unparse(decorator)}; actions are plain "
        "functions without decorators",
    )


# ─── Monty type check ────────────────────────────────────────────────


@cache
def _primitives_stub() -> str:
    return PRIMITIVES_STUB_PATH.read_text(encoding="utf-8")


@cache
def _primitive_names() -> tuple[str, ...]:
    tree = ast.parse(_primitives_stub())
    return tuple(
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    )


def _unused_primitive(*_args: object, **_kwargs: object) -> None:
    """Stands for every primitive: the check runs the module body, never a hook."""


def _primitives_module() -> pydantic_monty.ExternalModule:
    attrs = dict.fromkeys(_primitive_names(), _unused_primitive)
    actions = pydantic_monty.ExternalModule(attrs, stubs=_primitives_stub())
    return pydantic_monty.ExternalModule({"actions": actions})


def _type_check_refusal(source: str, file: str) -> _Refusal | None:
    with (
        pydantic_monty.Monty(
            max_processes=1, request_timeout=_CHECK_REQUEST_TIMEOUT_SECS
        ) as pool,
        pool.checkout(
            script_name=file,
            limits=_CHECK_LIMITS,
            type_check=True,
            type_check_format="concise",
            external_modules={"styrmin_backend": _primitives_module()},
        ) as session,
    ):
        try:
            session.feed_run(source, print_callback=lambda _stream, _text: None)
        except pydantic_monty.MontyTypingError as err:
            return _typing_refusal(err.display())
        except pydantic_monty.MontyRuntimeError as err:
            frames = err.traceback()
            return _Refusal(
                frames[-1].line if frames else None,
                f"the module failed when it was loaded: {err.display('type-msg')}",
            )
    return None


def _typing_refusal(diagnostics: str) -> _Refusal:
    match = _DIAGNOSTIC.search(diagnostics)
    if match is None:
        return _Refusal(None, f"the type check failed: {diagnostics.strip()}")
    return _Refusal(
        int(match["line"]),
        f"the type check failed: {match['message']} [{match['rule']}]",
    )


# ─── Naming the action ───────────────────────────────────────────────


def _action_at(source: str, actions: list[ActionDefinition], line: int | None) -> str:
    """The action whose function holds ``line``, or every action for a module-level line."""
    if line is not None:
        try:
            tree = ast.parse(source)
        except SyntaxError:
            tree = None
        if tree is not None:
            functions = {
                node.name: node
                for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            for action in actions:
                node = functions.get(entrypoint_function_name(action))
                if node is None:
                    continue
                first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                if first <= line <= (node.end_lineno or node.lineno):
                    return action.name
    return ", ".join(action.name for action in actions)
