"""Run driver hooks in the Monty sandbox (specs/agent-without-prefect research R7).

The agent runs each hook of a driver's ``actions.py`` in a worker process of one
``AsyncMonty`` pool. The pool has one process for each operation that can run a hook
at once (``HOOK_OPERATIONS_AT_ONCE`` for each kind), so no operation waits for a
process while it uses a slot of the agent. Each hook gets its own session, checked out with the limits of research R7:

- ``max_memory``: ``agent.actions.maxMemoryMb``;
- ``max_feed_duration_secs``: ``agent.actions.maxCpuSeconds`` of interpreter time;
- ``max_total_sleep_secs``: 60;
- ``max_suspensions``: 500 primitive calls;
- the pool's ``request_timeout``, and a wall-clock limit around the whole hook:
  ``agent.actions.timeoutSeconds``.

The hook imports its primitives from ``styrmin_backend.actions``, a nested
``ExternalModule`` that also exports ``GlobalContext`` for the annotations. The
context reaches the hook as a read-only copy: a recursive ``ClassInstance`` wrapper
over the context's JSON form. A change the hook makes to it stays in the sandbox,
and no primitive reads it (FR-008).

Printed output is kept up to 64 KiB, redacted and written to the hook step. An
exception a primitive raises reaches the hook as a built-in type (``ValueError``,
``LookupError``, ``PermissionError``, ``RuntimeError``, ``TimeoutError``), with a
redacted message. A hook that exceeds a limit fails with ``ACTION_LIMIT_EXCEEDED``.
A hook fails with ``ACTION_REFUSED`` when the sandbox refuses what it asks for (a
module, a file, the environment, a name like ``__globals__``) or a primitive
refuses its scope (``PermissionError``, for example for an argument that names
another deployment). Any other error fails with ``HANDLER_ERROR``.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pydantic_monty
from pydantic import BaseModel, RootModel

from styrmin_backend import config
from styrmin_backend.agent.runtime.client import AgentApiError, LeaseLost
from styrmin_backend.agent.steps.reporter import StepRecorder
from styrmin_backend.domain.agent_operations import (
    HOOK_OPERATION_KINDS,
    HOOK_OPERATIONS_AT_ONCE,
)
from styrmin_backend.domain.steps import MAX_OUTPUT_BYTES, truncate_output
from styrmin_backend.services.exceptions import (
    ActionFailedError,
    ActionLimitExceededError,
    ActionRefusedError,
    AgentLeaseInvalidError,
    ComponentNotInVersionError,
    ComponentProfileNotReadyError,
    DeploymentScopeViolationError,
    RequiredSecretMissingError,
)

logger = logging.getLogger(__name__)

#: The file name the hook's tracebacks and errors give.
SCRIPT_NAME = "actions.py"
#: The host module of the primitives, as an action imports it.
PACKAGE = "styrmin_backend"
MODULE = "actions"
#: Limits of research R7 that are not agent settings.
MAX_TOTAL_SLEEP_SECONDS = 60
MAX_SUSPENSIONS = 500
#: Printed output the host keeps for the hook step.
OUTPUT_LIMIT_BYTES = MAX_OUTPUT_BYTES

#: Errors of the agent API that mean the server refused the request's scope.
_REFUSED_API_CODES = frozenset(
    {
        DeploymentScopeViolationError.error_code,
        "FORBIDDEN",
        "UNAUTHENTICATED",
        "PERMISSION_DENIED",
    }
)
#: Built-in exception types that cross into the sandbox with their own type.
_BUILTIN_TYPES: tuple[type[Exception], ...] = (
    ValueError,
    TypeError,
    LookupError,
    PermissionError,
    TimeoutError,
    RuntimeError,
)
#: Sandbox errors that mean the sandbox refused what the hook asked for.
_REFUSAL_TYPES = frozenset({"ModuleNotFoundError", "ImportError", "PermissionError"})
#: A name like ``__globals__`` or ``__import__``, quoted in a sandbox error. The
#: sandbox has none of these, so a hook that reaches for one is refused.
_DUNDER_NAME = re.compile(r"'__\w+__'")


Primitive = Callable[..., Awaitable[Any]]


# ─── Output ──────────────────────────────────────────────────────────


class HookOutput:
    """The output of one hook: what it prints and what its commands write.

    Keeps the last ``OUTPUT_LIMIT_BYTES`` bytes. :meth:`flush` writes the kept
    text, redacted, to the hook step; each write replaces the previous one.
    """

    def __init__(
        self,
        reporter: StepRecorder,
        step_id: UUID | None,
        redact: Callable[[str], str] = lambda text: text,
    ) -> None:
        self._reporter = reporter
        self.step_id = step_id
        self._redact = redact
        self._parts: list[str] = []
        self._size = 0
        self._cut = False

    def append(self, text: str) -> None:
        if not text:
            return
        self._parts.append(text)
        self._size += len(text)
        # Characters bound bytes from below, so keeping twice the limit in
        # characters always keeps at least the limit in bytes.
        if self._size > 2 * OUTPUT_LIMIT_BYTES:
            kept = "".join(self._parts)[-OUTPUT_LIMIT_BYTES:]
            self._parts = [kept]
            self._size = len(kept)
            self._cut = True

    def print_callback(self, _stream: str, text: str) -> None:
        """The sandbox's ``print_callback``."""
        self.append(text)

    @property
    def text(self) -> str:
        return "".join(self._parts)

    def kept(self) -> tuple[str, bool]:
        """The redacted end of the output, and whether earlier output was cut."""
        text, cut = truncate_output(self._redact(self.text))
        return text, cut or self._cut

    async def flush(self) -> None:
        """Write the kept output to the hook step, when there is any."""
        if not self._parts:
            return
        text, truncated = self.kept()
        await self._reporter.record_output(self.step_id, text, truncated)


# ─── Context ─────────────────────────────────────────────────────────


_VIEW_CLASSES: dict[str, type] = {}


def _view_class(name: str) -> type:
    """A plain class named after the model, so ``type(context).__name__`` reads well."""
    found = _VIEW_CLASSES.get(name)
    if found is None:
        found = type(name, (), {"__module__": f"{PACKAGE}.{MODULE}"})
        _VIEW_CLASSES[name] = found
    return found


def _to_sandbox(value: Any, dumped: Any) -> Any:
    """``dumped`` (the JSON form of ``value``), with each model wrapped as an object."""
    if isinstance(value, RootModel):
        return _to_sandbox(value.root, dumped)
    if isinstance(value, BaseModel):
        return _model_view(value, dumped)
    if isinstance(value, Mapping) and isinstance(dumped, Mapping):
        return {
            key: _to_sandbox(item, dumped[key])
            for (key, item) in zip(dumped, value.values(), strict=False)
        }
    if isinstance(value, list | tuple) and isinstance(dumped, list):
        return [
            _to_sandbox(item, dumped_item)
            for item, dumped_item in zip(value, dumped, strict=False)
        ]
    return dumped


def _model_view(model: BaseModel, dumped: Mapping[str, Any]) -> Any:
    view = _view_class(type(model).__name__)()
    for name in type(model).model_fields:
        if name in dumped:
            setattr(view, name, _to_sandbox(getattr(model, name), dumped[name]))
    return pydantic_monty.ClassInstance(view, eager_attrs="all")


def context_for_sandbox(context: BaseModel) -> Any:
    """The read-only view of ``context`` that a hook receives (research R7).

    A recursive ``ClassInstance`` wrapper over ``context.model_dump(mode="json")``:
    models become objects with attribute access, mappings and lists keep their
    form, and every value is in its JSON form. The sandbox works on a copy, so a
    change to it reaches neither the host nor a primitive.
    """
    return _model_view(context, context.model_dump(mode="json"))


# ─── Errors ──────────────────────────────────────────────────────────


def builtin_error(exc: Exception, redact: Callable[[str], str]) -> Exception:
    """The built-in exception the sandbox sees for a primitive's ``exc``.

    Custom exception classes reach the sandbox as plain ``Exception``, so each
    error is mapped to the built-in type of the contract in
    ``agent/actions/sandbox_actions.pyi``, with a redacted message.
    """
    message = redact(str(exc))
    if isinstance(exc, ComponentNotInVersionError | RequiredSecretMissingError):
        return LookupError(message)
    if isinstance(exc, ComponentProfileNotReadyError):
        return TimeoutError(message)
    if isinstance(exc, DeploymentScopeViolationError | AgentLeaseInvalidError):
        return PermissionError(message)
    if isinstance(exc, AgentApiError) and exc.code in _REFUSED_API_CODES:
        return PermissionError(message)
    if type(exc) in _BUILTIN_TYPES:
        return type(exc)(message)
    if isinstance(exc, TimeoutError):
        return TimeoutError(message)
    return RuntimeError(
        f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    )


def _is_limit(name: str, message: str) -> bool:
    return (
        name in ("MemoryError", "RecursionError")
        or (name == "TimeoutError" and "limit exceeded" in message)
        or (name == "RuntimeError" and "suspension limit" in message)
    )


def _is_refusal(name: str, message: str) -> bool:
    return (
        name in _REFUSAL_TYPES
        or "is not supported in this environment" in message
        or (
            name in ("AttributeError", "NameError")
            and _DUNDER_NAME.search(message) is not None
        )
    )


def _unexpected_keywords(
    signature: inspect.Signature | None, kwargs: Mapping[str, Any]
) -> list[str]:
    """The keyword arguments of ``kwargs`` that ``signature`` does not take."""
    if signature is None:
        return []
    parameters = signature.parameters.values()
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters):
        return []
    accepted = {
        p.name for p in parameters if p.kind is not inspect.Parameter.POSITIONAL_ONLY
    }
    return sorted(set(kwargs) - accepted)


def _location(err: pydantic_monty.MontyRuntimeError) -> str:
    frames = [
        frame for frame in err.traceback() if frame.filename.endswith(SCRIPT_NAME)
    ]
    if not frames:
        return ""
    return f" ({SCRIPT_NAME}, line {frames[-1].line})"


# ─── Host ────────────────────────────────────────────────────────────


@dataclass
class HookRun:
    """One hook to run: the function of ``actions.py`` and what it is called with."""

    action_name: str
    function: str
    source: str
    context: BaseModel
    output: HookOutput
    primitives: Mapping[str, Primitive]
    #: The hook's target version; None for a setup hook, which takes the context only.
    target_version: str | None = None
    #: Redacts what the host writes about the hook.
    redact: Callable[[str], str] = lambda text: text


@dataclass
class _CallState:
    """What the host functions of one hook saw, to classify how the hook ended."""

    host_errors: list[tuple[str, str]] = field(default_factory=list)
    lease_lost: LeaseLost | None = None


def _is_async_function(source: str, function: str) -> bool:
    """Whether ``function`` of ``source`` is ``async def``; raises when it is not defined."""
    try:
        tree = ast.parse(source)
    except SyntaxError as err:
        raise ActionRefusedError(
            f"{SCRIPT_NAME} is not valid Python (line {err.lineno}): {err.msg}"
        ) from None
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == function:
            return True
        if isinstance(node, ast.FunctionDef) and node.name == function:
            return False
    raise ActionFailedError(f"{SCRIPT_NAME} defines no function {function!r}")


class MontyHost:
    """One ``AsyncMonty`` pool and the rules for running a hook in it."""

    def __init__(
        self,
        *,
        max_processes: int,
        max_memory_mb: int,
        max_cpu_seconds: float,
        timeout_seconds: float,
    ) -> None:
        self.max_processes = max_processes
        self.timeout_seconds = timeout_seconds
        self.limits = pydantic_monty.ResourceLimits(
            max_memory=max_memory_mb * 1024 * 1024,
            max_feed_duration_secs=max_cpu_seconds,
            max_total_sleep_secs=MAX_TOTAL_SLEEP_SECONDS,
            max_suspensions=MAX_SUSPENSIONS,
        )
        self._pool = pydantic_monty.AsyncMonty(
            max_processes=max_processes, request_timeout=timeout_seconds
        )
        self._entered = False
        self._lock = asyncio.Lock()

    @classmethod
    def from_settings(cls) -> MontyHost:
        agent = config.SETTINGS.agent
        return cls(
            max_processes=HOOK_OPERATIONS_AT_ONCE * len(HOOK_OPERATION_KINDS),
            max_memory_mb=agent.actions_max_memory_mb,
            max_cpu_seconds=agent.actions_max_cpu_seconds,
            timeout_seconds=agent.actions_timeout_seconds,
        )

    async def start(self) -> None:
        """Start the pool's workers, once."""
        async with self._lock:
            if not self._entered:
                await self._pool.__aenter__()
                self._entered = True

    async def close(self) -> None:
        """Stop the pool's workers, when they were started."""
        async with self._lock:
            if self._entered:
                self._entered = False
                await self._pool.__aexit__(None, None, None)

    async def __aenter__(self) -> MontyHost:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def run_hook(self, run: HookRun) -> None:
        """Run ``run.function`` of ``run.source`` and write its output to the hook step.

        Raises:
            ActionLimitExceededError: The hook exceeded a limit.
            ActionRefusedError: The sandbox refused something the hook asked for.
            ActionFailedError: The hook raised, or a primitive it called failed.
            LeaseLost: The agent lost the operation's lease while a primitive ran.
        """
        if not run.function.isidentifier():
            raise ActionFailedError(f"{run.function!r} is not a function name")
        is_async = _is_async_function(run.source, run.function)
        await self.start()
        state = _CallState()
        try:
            async with asyncio.timeout(self.timeout_seconds):
                await self._run(run, is_async, state)
        except TimeoutError:
            if state.lease_lost is not None:
                raise state.lease_lost from None
            raise ActionLimitExceededError(
                f"Hook {run.function} of action {run.action_name} ran longer than "
                f"{self.timeout_seconds:g} s"
            ) from None
        finally:
            await run.output.flush()

    async def _run(self, run: HookRun, is_async: bool, state: _CallState) -> None:
        arguments = (
            "context" if run.target_version is None else "context, target_version"
        )
        call = f"{'await ' if is_async else ''}{run.function}({arguments})"
        inputs: dict[str, Any] = {"context": context_for_sandbox(run.context)}
        if run.target_version is not None:
            inputs["target_version"] = run.target_version
        try:
            async with self._pool.checkout(
                script_name=SCRIPT_NAME,
                limits=self.limits,
                external_modules={PACKAGE: self._module(run, state)},
            ) as session:
                await session.feed_run(
                    run.source, print_callback=run.output.print_callback
                )
                await session.feed_run(
                    call, inputs=inputs, print_callback=run.output.print_callback
                )
        except pydantic_monty.MontyRuntimeError as err:
            if state.lease_lost is not None:
                raise state.lease_lost from None
            raise self._classify(run, err, state) from None
        except pydantic_monty.MontyCrashedError as err:
            if state.lease_lost is not None:
                raise state.lease_lost from None
            if err.timed_out:
                raise ActionLimitExceededError(
                    f"Hook {run.function} of action {run.action_name} ran longer than "
                    f"{self.timeout_seconds:g} s without returning to the agent"
                ) from None
            raise ActionFailedError(
                f"Hook {run.function} of action {run.action_name} stopped: "
                f"{run.redact(str(err))}"
            ) from None
        except pydantic_monty.MontySyntaxError as err:
            raise ActionRefusedError(
                f"Hook {run.function} of action {run.action_name}: {SCRIPT_NAME} is not "
                f"valid Python: {run.redact(err.display('type-msg'))}"
            ) from None
        except pydantic_monty.MontyError as err:
            raise ActionFailedError(
                f"Hook {run.function} of action {run.action_name} failed: "
                f"{type(err).__name__}: {run.redact(str(err))}"
            ) from None
        if state.lease_lost is not None:
            raise state.lease_lost

    def _module(self, run: HookRun, state: _CallState) -> pydantic_monty.ExternalModule:
        attrs: dict[str, Any] = {
            name: self._host_function(name, primitive, run, state)
            for name, primitive in run.primitives.items()
        }
        # Annotations are evaluated at run time, so the name must exist.
        attrs["GlobalContext"] = pydantic_monty.ClassType(_view_class("GlobalContext"))
        return pydantic_monty.ExternalModule(
            {MODULE: pydantic_monty.ExternalModule(attrs)}
        )

    @staticmethod
    def _host_function(
        name: str, primitive: Primitive, run: HookRun, state: _CallState
    ) -> Primitive:
        try:
            signature: inspect.Signature | None = inspect.signature(primitive)
        except TypeError, ValueError:
            signature = None

        async def call(*args: Any, **kwargs: Any) -> Any:
            if state.lease_lost is not None:
                raise RuntimeError("The agent no longer runs this operation")
            # An argument the primitive does not take, such as another
            # deployment's id or context, is refused before the primitive runs
            # (FR-008): every primitive acts on the running operation only.
            if refused := _unexpected_keywords(signature, kwargs):
                message = (
                    f"{name} does not accept the argument "
                    f"{', '.join(refused)}: a primitive acts only on the deployment "
                    "of the running operation"
                )
                state.host_errors.append(("PermissionError", message))
                raise PermissionError(message)
            try:
                return await primitive(*args, **kwargs)
            except LeaseLost as exc:
                state.lease_lost = exc
                raise RuntimeError("The agent no longer runs this operation") from None
            except Exception as exc:  # noqa: BLE001 - every failure reaches the hook
                mapped = builtin_error(exc, run.redact)
                state.host_errors.append((type(mapped).__name__, str(mapped)))
                logger.info("Primitive %s failed: %s", name, mapped)
                raise mapped from None

        call.__name__ = name
        return call

    @staticmethod
    def _classify(
        run: HookRun, err: pydantic_monty.MontyRuntimeError, state: _CallState
    ) -> Exception:
        raised = err.exception()
        name = type(raised).__name__
        message = str(raised)
        text = (
            f"Hook {run.function} of action {run.action_name} failed: "
            f"{run.redact(err.display('type-msg'))}{_location(err)}"
        )
        if (name, message) in state.host_errors:
            # A primitive raises PermissionError when the agent or the server
            # refuses the request's scope (agent/actions/sandbox_actions.pyi).
            if name == "PermissionError":
                return ActionRefusedError(text)
            return ActionFailedError(text)
        if _is_limit(name, message):
            return ActionLimitExceededError(text)
        if _is_refusal(name, message):
            return ActionRefusedError(text)
        return ActionFailedError(text)


# ─── The agent's pool ────────────────────────────────────────────────

_shared: MontyHost | None = None


async def shared_monty_host() -> MontyHost:
    """The agent's one pool, started on first use with the agent settings."""
    global _shared
    if _shared is None:
        _shared = MontyHost.from_settings()
    await _shared.start()
    return _shared


async def close_shared_monty_host() -> None:
    """Stop the agent's pool, when it was started."""
    global _shared
    host, _shared = _shared, None
    if host is not None:
        await host.close()
