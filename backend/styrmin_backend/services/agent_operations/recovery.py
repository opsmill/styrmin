"""The server's decision for a resumed agent operation (research R5).

PLACEHOLDER: T082 (specs/agent-without-prefect/tasks.md) replaces this module
with the decision tables of ``contracts/operation-kinds.md``. Until then every
observation fails the operation with ``RECOVERY_AMBIGUOUS``, which is the safe
answer: the agent changes nothing more and a person recovers by hand.
"""

from __future__ import annotations

from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    RecoveryDecision,
    RecoveryObservation,
)

#: The reason given when the server cannot tell how far the operation got.
MANUAL_RECOVERY_REQUIRED = (
    "The server cannot tell how far the interrupted operation got. "
    "Manual recovery is required."
)


def decide(
    kind: AgentOperationKind,
    checkpoint: str | None,
    observation: RecoveryObservation,
    in_place: bool,
) -> RecoveryDecision:
    """Decide whether a resumed operation continues, and from which stage.

    Placeholder until T082: always fails with ``RECOVERY_AMBIGUOUS``.
    """
    del kind, checkpoint, observation, in_place
    return RecoveryDecision.fail_with(MANUAL_RECOVERY_REQUIRED)
