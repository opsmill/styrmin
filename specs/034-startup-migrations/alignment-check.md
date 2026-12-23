# Spec/PRD Alignment Check: The server applies pending database migrations when it starts

**Date**: 2026-12-16
**Spec**: [spec.md](spec.md) (with [plan.md](plan.md) and [tasks.md](tasks.md) where the drift is in the design)

## Source

- PRD file `~/Projects/styrmin-641-startup-migrations/PRD-641.md`, read in full.
- Notion page <https://app.notion.com/p/438228b830258102ba94eb767c7e67dd>, fetched on 2026-12-16 (last edited 2026-12-16T15:06:49Z). It has the same sections and text as the PRD file; only the format of the Slack links differs. The Notion page is the reference.
- [Issue #641](https://github.com/opsmill/styrmin/issues/641), read with `gh issue view 641`. It has no comments. Its one open point ("How Styrmin brings a database under migrations when the server built it with `create_all`") is answered by the PRD's FR-003.

## Verdict

⚠️ MINOR DRIFT (proceeding)

Every user story, functional requirement (FR-001 to FR-011), success criterion (SC-001 to SC-005), edge case, out-of-scope item and dependency of the PRD is in the spec, with the same meaning. The differences below are either a resolved open question or design choices that make a PRD requirement concrete. Three small gaps found during this check were fixed in `spec.md` before this report.

## Findings

| Severity | Category | PRD reference | Spec reference | Description |
| --- | --- | --- | --- | --- |
| Minor | changed | Open questions; Testing decisions, "Whether it is part of the first version is not decided"; Governance gates, "Skipping E2E coverage" | Review Status and Open Decisions; Testing and coverage | The PRD leaves open whether the E2E of the upgrade from v0.2.6 is in the first version. The spec decides that it is, run locally and not in CI, because Constitution §V does not let a reviewer waive the E2E of a new feature's user-visible flow (critique X1). The PRD's open question becomes "should it also run in CI?". This resolves a question rather than contradicting the PRD. |
| Minor | changed | FR-006, "a revision that sleeps 3 minutes completes in the E2E vCluster" | FR-006 | The test of the 10-minute budget delays the server start by 3 minutes during the upgrade E2E, followed by the real migration, instead of adding a revision that sleeps (critique E7). The requirement and the behaviour checked (a 3-minute start is not restarted by Kubernetes) are the same. |
| Minor | changed | Testing decisions, "The existing E2E is extended with read-only checks" | Testing and coverage; tasks T019, T034 | The read-only checks are a new test function in a new file that runs on the existing shard's stack and boots nothing, rather than extra assertions in an existing test function. The coverage and the cost are the ones the PRD describes. |
| Minor | added | Edge cases, "A failed revision"; SC-002 | Edge cases, "An old pod's open transaction blocks a revision"; plan Design step 3 | On PostgreSQL, the migration waits at most 10 seconds for a table lock, then fails, rolls back and retries with the pod's restart (critique E3). The PRD does not mention it. It serves SC-002 (no client error during the upgrade) and FR-004 (a failure leaves the database as it was). |
| Minor | added | Implementation decisions, "`styrmin db stamp` … accepts an explicit revision" | plan, research R8; contracts/cli.md; task T045 | The plan makes the revision a required argument, so `styrmin db stamp` without a revision fails instead of recording the latest revision. The PRD says "accepts"; its own reason for FR-010 is that recording the latest revision is unsafe. A change of the command's interface, stated in `changelog/641.changed.md`. |
| Minor | added | Edge cases, "A database newer than the code after `helm rollback`" | Edge cases, "`helm rollback` from the first release with this change to v0.2.6" | The spec describes the first rollback, to v0.2.6, which the PRD does not cover: it works without a database step when the applied revisions follow FR-007 (critique P4). A clarification, no new requirement. |
| Minor | added | §VII, "the install and upgrade pages of the user documentation" | FR-012 | The spec names a new page, `docs/docs/installation/upgrade.md`, as the target of the refusal message of SC-005, and adds the `--timeout` advice for `helm upgrade --wait` / `--atomic` (critique P1, E5). It expands the PRD's documentation list. |
| Fixed | missing | Dependencies and merge order, "Then #575, #656 and #568" | Dependencies and Merge Order | Added to the spec during this check. |
| Fixed | missing | Who uses this | User Scenarios & Testing, introduction | Added to the spec during this check. |
| Fixed | changed | Assumptions, "The revisions and `create_all` build the same schema. This was not checked" | Assumptions | The spec repeated "not checked", but research R10 ran the check on 2026-12-16 (no difference on SQLite or PostgreSQL 16). Updated to say so. |

## Action

Proceed. No remediation pass is needed (0 of 2 used). The minor items are design choices made during planning and the critique; the pull request description lists them for the reviewer together with the questions for Fatih Acar:

- the details added to FR-003 and FR-011 after his review;
- the name of the setting;
- whether the upgrade E2E should also run in CI.
