# ADR-093: Driver Actions Run in the Monty Sandbox in the Agent, From Source Stored With the Driver Version

**Status**: Accepted; amended by [ADR-097](0097-stafett-replaces-prefect.md) (2026-12-28): a primitive that changes the deployment starts a
child run on the server instead of calling `startAgentChildTask`
**Date**: 2026-12-20
**Source**: [specs/agent-without-prefect/research.md](../../specs/agent-without-prefect/research.md)
(R7 and its Monty feasibility notes, R10),
[contracts/action-primitives.pyi](../../specs/agent-without-prefect/contracts/action-primitives.pyi),
[critique E8 and P3](../../specs/agent-without-prefect/critiques/critique-20261220-1900.md)
**Related**: supersedes [ADR-079](0079-driver-actions-import-only-from-their-driver-directory.md),
[ADR-080](0080-action-deployments-keyed-by-driver-directory.md) and
[ADR-081](0081-local-driver-actions-check-their-files-at-the-driver-path.md);
[ADR-053](0053-driver-version-provenance-fingerprint.md) (provenance fingerprint),
[ADR-091](0091-agent-work-as-agent-operations-under-a-lease.md) (agent operations),
[ADR-094](0094-component-profiles-for-previous-and-target.md) (component profiles)

## Context

Driver actions were Prefect flows. Each action of a driver version had a Prefect deployment on
`user-work-pool` (ADR-080), a git action cloned the repository and ran from the driver directory
(ADR-079), and a local action checked its files at the driver path (ADR-081). The agent's Prefect
process worker ran each action as a process in the agent pod with the agent's whole environment.

Without Prefect on the agent (ADR-091), actions need another way to run. The code of an action is
written by the driver author, so it must not reach the agent's token, files, environment or
network, and must not stop the event loop that the operator and the status reporter share.

## Decision drivers

- An action cannot read the agent token, the agent's files or environment, or open a connection.
- A slow or hostile action cannot block the agent's event loop or use unbounded memory or time.
- The agent never clones a driver repository and needs no repository credentials (FR-020).
- A driver that the agent cannot run is refused when it is loaded, with the action, the file,
  the line and the reason (FR-031).
- The bundled drivers keep their behaviour after a format change (FR-032).

## Considered options

1. Run each hook in `pydantic-monty`, an interpreter for a subset of Python, in worker processes
   of one pool in the agent.
2. Run each action in CPython in a short-lived Kubernetes Job, with a service account without
   permissions, a NetworkPolicy and a token for one operation.
3. Run actions in CPython in the agent process.

## Decision

Option 1, with `pydantic-monty` pinned to `1.7.0`.

- **Format.** A hook is a plain `async def` or `def` in `actions.py`, with the signature
  `(context)` for a setup hook and `(context, target_version: str)` for an upgrade hook. It has
  no decorator and imports its primitives from `styrmin_backend.actions`. It writes to its hook
  step with `print`. No primitive takes a `context`, a deployment, a namespace or an image: the
  agent binds every primitive to the deployment of the running operation.
- **Stored source.** When a driver version is loaded, the server reads `actions.py` and stores
  its text as `application_driver_version.actions_source`. The agent gets it with
  `agentOperationInput`. Prefect deployments for actions, `ensure_action_registrations`, the
  `directory/` tags and the local fingerprint check are removed.
- **Load-time check** (`services/driver/action_checks.py`). An AST check refuses a Prefect import,
  a relative import, a decorator, an import from `styrmin_backend` other than
  `styrmin_backend.actions`, and an import of any module other than the standard modules Monty
  provides (`asyncio`, `base64`, `binascii`, `bisect`, `collections`, `copy`, `csv`,
  `dataclasses`, `datetime`, `decimal`, `functools`, `hashlib`, `itertools`, `json`, `math`,
  `random`, `re`, `statistics`, `time`, `typing`). Monty's type check against the stub of the
  primitives (`agent/actions/sandbox_actions.pyi`) refuses unknown primitives, wrong arguments and
  unknown context attributes. A refusal raises `INCOMPATIBLE_DRIVER_ACTION`, which names the
  action, the file, the line and the reason, and links to the "Migrating driver actions" page.
  A driver in the earlier format is refused; Styrmin offers no conversion.
- **Pool.** One `AsyncMonty` pool per agent, with 16 worker processes: one for each of the
  8 `create_instance` and 8 `upgrade_instance` operations that Stafett lets run at once
  (`HOOK_OPERATIONS_AT_ONCE`). The interpreter runs in those processes, not on the agent's event loop.
- **Limits of one hook.**
  - memory: `agent.actions.maxMemoryMb`, default 64 MiB;
  - interpreter time: `agent.actions.maxCpuSeconds`, default 30 s;
  - total sleep: 60 s;
  - primitive calls: 500;
  - wall-clock time: `agent.actions.timeoutSeconds`, default 3600 s;
  - printed output kept for the hook step: the last 64 KiB, redacted.
- **Context.** The hook gets a read-only copy of the instance context, built from its JSON form.
  A change the hook makes stays in the sandbox, and no primitive reads it.
- **Errors.** A primitive failure reaches the hook as a built-in exception (`ValueError`,
  `LookupError`, `PermissionError`, `RuntimeError`, `TimeoutError`) with a redacted message. The
  hook step fails with `ACTION_LIMIT_EXCEEDED` when a limit is exceeded, with `ACTION_REFUSED`
  when the sandbox refuses a module, a file, the environment or a dunder name, or a primitive
  refuses the scope, and with `HANDLER_ERROR` for any other error.
- **Agent NetworkPolicy.** The agent chart creates a NetworkPolicy
  (`agent.networkPolicy.enabled`, default `true`) that allows egress from the agent pod only to
  DNS, the Styrmin API and the Kubernetes API server. It is a second layer in case an action gets
  out of the interpreter.

Option 2 runs real CPython with a process and network boundary, but needs a Job, a service
account and a token per hook, and adds pod start time to every hook. It is recorded in research
R7 as the fallback if Monty fails a later review. Option 3 gives every action the agent's token,
files and network.

## Consequences

- Good, because in the trial every hostile probe (`os.environ`, `open`, `socket`, `subprocess`,
  `importlib`, `ctypes`, `__import__`, `__globals__`, `__subclasses__`, `__builtins__`) was refused,
  and an endless loop, a 1 GB allocation, deep recursion and a long sleep were stopped by limits.
- Good, because the agent needs no driver repository access, and the code that runs is the code
  that was checked at load time.
- Good, because errors in an action are found at load time with a file and a line.
- Bad, because every driver with actions must be migrated; this is a breaking change for driver
  authors. Generators, `Exception` subclasses, and the `logging`, `shlex`, `string` and
  `textwrap` modules are not available, and an action can no longer import other files of its
  driver directory or installed packages.
- Bad, because Styrmin depends on a young project (11 months, 45 releases at the time of the
  trial). The exact pin and the load-time type check limit the effect of a change of behaviour.
- Bad, because the worker processes run as the agent's user without a seccomp filter. Isolation
  depends on the interpreter, with the process boundary and the NetworkPolicy as further layers.
- Bad, because the NetworkPolicy takes effect only when the cluster's network plugin enforces
  NetworkPolicies.
- Known limit, accepted (critique E8): a Kubernetes Job that a hook starts with
  `execute_commands` runs as a pod of the deployment, with no NetworkPolicy from Styrmin, so it can
  reach the services of other deployments over the network.
- An action's `image:` field has no effect: the hook runs in the agent, and the commands it starts
  run in the image of the component profile (ADR-094).

## Confirmation

- `backend/tests/unit/services/driver/test_action_load_checks.py` covers the load-time refusals.
- `backend/tests/unit/agent/actions/test_monty_host.py` and `test_monty_hostile.py` run real
  Monty with stub primitives and hostile hooks.
- The E2E test `test_malicious_action_contained.py` loads a fixture driver with hostile hooks and
  checks that each is refused or stopped.
