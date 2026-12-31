# Alignment check: Agent without Prefect

## Source

- The Notion brief [Styrmin — Agent without Prefect · Idea brief](https://app.notion.com/p/opsmill/Styrmin-Agent-without-Prefect-Idea-brief-43c228b8302581edb20bdb6f90feb895), status "Ready for specification", fetched on 2026-12-20 at 18:05 UTC.
- Compared against [spec.md](spec.md) at the tasks commit `7f7d265e`, including the critique updates.

## Verdict

⚠️ MINOR DRIFT (proceeding)

## What matches

- **Requirements.** All 28 functional requirements of the brief (FR-001 to FR-028) are in the spec with the same identifiers, meaning and verification method.
- **Success criteria.** All nine (SC-001 to SC-009) are present, with the same 60-second threshold in SC-007. So is the benchmark note with no gating threshold.
- **Journeys.** All four P1 journeys are present, with the brief's Given/When/Then and the instruction to verify upgrade, backup and restore independently and together.
- **Recovery.** The interruption table is reproduced row for row.
- **Boundary and concepts.** The responsibility boundary, the definitions of agent operation and lease, and "no separate operation history" are present.
- **Delivery.** The one-release cutover, the intentionally breaking driver format, the seven delivery steps, the governance gates (including issue #396) and every out-of-scope item are present.
- **Open questions.** The brief's three open planning questions (sandbox feasibility, agent identity, cutover) are recorded as assumptions that the plan resolves. The plan resolves them in [research.md](research.md) R7, R2 and R12.

## Findings

| Severity | Category | PRD reference | Spec reference | Description |
| --- | --- | --- | --- | --- |
| Minor | added | "Driver actions" section; delivery step 5 | FR-029 to FR-032 | Four requirements state explicitly what the brief says in prose: action source stored with the driver version, a restricted and bounded runtime, explicit rejection of incompatible driver code, and migration of the five bundled drivers. They are expansions of the brief's own statements, not new scope. |
| Minor | changed | "Trust boundary": "The guarantee covers the primitives they call and the Kubernetes Jobs they launch." | Direction, "Known limit" paragraph | The critique (E8) found that Styrmin's existing NetworkPolicies admit traffic from the same environment on service ports. A Job launched by an action can therefore connect to the services of other deployments in its environment. The spec records this as a known limit. FR-003, FR-008 and the isolation journey are unchanged: no Styrmin or Kubernetes API path to another deployment exists. The brief does not say whether network reach counts as "control of another deployment". This needs a human decision; see Action. |
| Minor | added | FR-005 "every agent request" | FR-005 | The spec names the operator and the status reporter alongside the agent, because they run in the agent pod and call the server without credentials today. The brief's governance section includes the agent-related work of issue #396, which lists those calls. |
| Minor | added | Concurrency: "one top-level state-changing operation per deployment" | research R4 (plan level, not the spec) | The plan counts `runJob` as state-changing, because a Job's commands are arbitrary. The brief does not list which operations are state-changing. Flagged as critique question P5. |

No requirement, goal, non-goal or acceptance criterion of the brief is missing, weakened or contradicted.

## Action

Proceed. No remediation pass was run (0 of 2 used).

Two items are left for human review before implementation. Both are also listed in the critique report and at the end of [tasks.md](tasks.md):

1. Whether the network reach of action Jobs within an environment is acceptable under the brief's trust boundary. If not, a NetworkPolicy for action Jobs is added to scope.
2. Whether `runJob` takes the deployment reservation.
