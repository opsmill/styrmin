# Feature Specification: The server applies pending database migrations when it starts

**Feature Branch**: `feat/641-migrate-at-startup`

**Created**: 2026-12-16

**Status**: Draft

**Input**: User description: "https://github.com/opsmill/styrmin/issues/641 PRD: ~/Projects/styrmin-641-startup-migrations/PRD-641.md (same content as https://app.notion.com/p/438228b830258102ba94eb767c7e67dd). Feature: the Styrmin server applies pending Alembic database migrations at startup instead of create_all; databases without a recorded revision are stamped at 859c9d31dc11 (v0.2.6) after checking the v0.1.48 backup instance index; PostgreSQL advisory lock between processes; startup probe in the chart; setting to turn automatic migration off (still checks revision); styrmin db stamp takes an explicit revision; schema comparison test between revisions and models."

**Sources**: [issue #641](https://github.com/opsmill/styrmin/issues/641); PRD at `~/Projects/styrmin-641-startup-migrations/PRD-641.md`, a copy of the [Notion page](https://app.notion.com/p/438228b830258102ba94eb767c7e67dd) of 2026-12-16 after Fatih Acar's review. The Notion page is the reference if they differ.

## Problem

When a Styrmin release changes the database schema, the person who upgrades Styrmin must run `styrmin db migrate`. The Helm chart never runs it, the server only creates missing tables when it starts (`create_all`), and the user documentation does not mention the command. An install upgraded with `helm upgrade` alone runs code that reads columns the database does not have. [PR #631](https://github.com/opsmill/styrmin/pull/631) is the first release change that would hit this: it adds the column `backup.description` in revision `a2a102e37495`. This is deduced from the code; nobody has reproduced it.

Facts checked in this repository on 2026-12-16 (commit `653c41fe`, release v0.2.6):

- The server calls `init_db()` after the database wait, and `init_db()` runs `SQLModel.metadata.create_all` (`backend/styrmin_backend/server/app.py`, `backend/styrmin_backend/db/utils.py`).
- Only `styrmin db init` and `styrmin db migrate` apply the revisions; `styrmin db stamp` takes no revision and always records `head` (`backend/styrmin_backend/cli/db.py`).
- Revision `9548830f81cd` adds the index `ix_backup_instance_id` on `backup.instance_id`. It first ships in v0.1.48; v0.1.47 does not have it (`git ls-tree` on the tags).
- Revision `859c9d31dc11` first ships in v0.1.50 and is still the latest revision in v0.2.6. No revision file changed between v0.1.50 and v0.2.6 (`git diff v0.1.50 v0.2.6 -- backend/styrmin_backend/db/migrations/versions/` is empty). It changes data only: it rewrites a value in the environment capabilities.
- The `Backup` model declares `instance_id` with `index=True`, so `create_all` on an empty database also builds `ix_backup_instance_id`.

## User Scenarios & Testing *(mandatory)*

Who uses this (PRD, "Who uses this"):

- The person who installs and upgrades Styrmin with the Helm chart:
  - first OpsMill, whose hosted Infrahub runs on new Styrmin installs;
  - then customers who run Styrmin themselves;
  - possibly a few public beta users, whose number is not known.
- Styrmin developers, whose docker compose start on SQLite uses the same start path.
- Authors of database revisions, for whom FR-007 and FR-009 change how revisions are written and checked.

The person who installs and upgrades Styrmin with the Helm chart is called "the person who upgrades Styrmin" below. CONTEXT.md reserves "operator" for the kopf controller in the agent, so this spec does not use that word for a person.

### User Story 1 - A new install records its revision, and later upgrades apply new revisions at start (Priority: P1)

The person who installs Styrmin runs `helm install`. The server builds the schema from the revisions and records the latest revision. When the person later runs `helm upgrade` to a release that adds revisions, the server applies them before it serves requests. No other command is needed.

**Why this priority**: This is the problem of issue #641. Without it, every release that changes the schema needs a manual step that the chart and the documentation do not mention. It must merge before PR #631, whose revision becomes the first that a server applies at start.

**Independent Test**: Start the server on an empty database and check that the latest revision is recorded. Start it on a database one revision behind the latest and check that the database ends at the latest revision.

**Acceptance Scenarios**:

1. **Given** an empty database, **When** the server starts for the first time, **Then** it builds the schema by applying every revision from the first one, records the latest revision, and serves requests.
2. **Given** a database at the revision before the latest, **When** the server starts, **Then** it applies the pending revision, records the latest revision, and only then serves requests.
3. **Given** a database at the latest revision, **When** the server starts, **Then** it applies nothing and serves requests.

---

### User Story 2 - An install created before this release upgrades with `helm upgrade` alone (Priority: P1)

An install created on v0.1.48 to v0.2.6 has a database built by the server's `create_all`, which records no revision. When the person runs `helm upgrade` to the first release with this change, the server records revision `859c9d31dc11` (the revision of every release from v0.1.50 to v0.2.6), applies the pending revisions, and serves requests. An install created before v0.1.48 is refused: the server changes nothing and logs what to do.

**Why this priority**: Every existing chart install is in this state. Fatih Acar asked that existing installs also upgrade without a manual command. Recording the latest revision of the new code instead of `859c9d31dc11` would mark PR #631's revision as applied without running it.

**Independent Test**: Build a database with `create_all` from the v0.2.6 models, with no recorded revision. Start the new server; the latest revision is recorded and the columns of the newer revisions exist. Remove the index `ix_backup_instance_id` from the same kind of database; start exits with a non-zero code and the schema is unchanged.

**Acceptance Scenarios**:

1. **Given** a database with tables, no recorded revision, and the index `ix_backup_instance_id` on `backup.instance_id`, **When** the server starts, **Then** it records `859c9d31dc11`, applies the revisions that follow it, records the latest revision, and serves requests.
2. **Given** a database with tables, no recorded revision, and no index `ix_backup_instance_id`, **When** the server starts, **Then** it exits with a non-zero code, changes nothing in the database, and logs a message that says the database was created before v0.1.48, gives the two ways forward (reinstall with an empty database, or bring the schema to `859c9d31dc11` by hand), and links to the documentation page.
3. **Given** either of the two databases above, **When** the person runs `styrmin db migrate`, **Then** the command behaves like the server start: it records `859c9d31dc11` and applies the pending revisions, or refuses and changes nothing.

---

### User Story 3 - A failed database change leaves the previous version serving (Priority: P2)

When a revision fails at start, the new server exits and the log names the failed revision and the error. The database stays at the revision it had before this start, so the pod of the previous release keeps serving while the person fixes the problem and retries.

**Why this priority**: Applying revisions at start moves a failure from a manual command into a rolling update. The upgrade must not cause an outage or a half-changed database.

**Independent Test**: Add a revision that raises. Start the server; the exit code is not zero, the recorded revision is unchanged, and the log names the revision.

**Acceptance Scenarios**:

1. **Given** a pending revision that fails, **When** the server starts, **Then** it exits with a non-zero code, logs the revision and the error, and does not fall back to `create_all`.
2. **Given** the same failure, **When** the person checks the database, **Then** the recorded revision and the schema are those it had before this start.
3. **Given** any failure at start, **When** the person reads the log, **Then** the log never contains the database URL or the database password.

---

### User Story 4 - Server processes that start together apply each revision once (Priority: P2)

The chart can run up to 10 server pods with autoscaling, and `--workers N` runs N server processes in one pod. When several processes start at the same time on one PostgreSQL database, one process applies the revisions, the others wait, find nothing to apply, and start.

**Why this priority**: Two processes that apply the same revision at the same time fail or corrupt the schema. A multi-replica upgrade must be as safe as a single-replica one.

**Independent Test**: Start three server processes at once on one PostgreSQL database one revision behind. The logs show one migration run, and all three processes serve requests.

**Acceptance Scenarios**:

1. **Given** a PostgreSQL database with pending revisions, **When** three server processes start at the same time, **Then** each pending revision runs once and all three processes start.
2. **Given** a SQLite database, **When** the person reads the documentation, **Then** it says that SQLite supports one server process.

---

### User Story 5 - A long database change finishes without Kubernetes restarting the pod (Priority: P2)

The server does not answer `/health` while it applies revisions, because the web server opens its socket only after the start completes. The chart uses one `/health` for liveness and readiness. Today the liveness probe restarts the pod after about 75 seconds (`initialDelaySeconds: 15`, `periodSeconds: 20`, `failureThreshold: 3`), which would stop a long migration and start it again without end. The chart gets a startup probe that gives the start up to 10 minutes, configurable in the values.

**Why this priority**: Without it, a migration longer than about 75 seconds makes the upgrade loop forever. Today's databases are small, so this is a safeguard and not the common path.

**Independent Test**: Render the chart and check the startup probe and its time budget. Run a start that spends 3 minutes applying revisions in the E2E cluster; the pod is not restarted.

**Acceptance Scenarios**:

1. **Given** the default chart values, **When** the chart is rendered, **Then** the server Deployment has a startup probe whose time budget (`failureThreshold × periodSeconds`, plus `initialDelaySeconds`) is at least 10 minutes.
2. **Given** a start that applies revisions for 3 minutes, **When** it runs in a Kubernetes cluster, **Then** Kubernetes does not restart the pod and the pod becomes Ready after the migration.
3. **Given** custom chart values for the startup probe, **When** the chart is rendered, **Then** the probe uses those values.

---

### User Story 6 - The person who applies migrations separately turns the automatic migration off (Priority: P2)

Some database users cannot create or alter tables, and some teams apply migrations with a separate job. A setting, on by default and with a matching chart value, turns the automatic migration off. When it is off, the server applies nothing but still checks the recorded revision: it starts when the database is at the latest revision or at a revision this code does not know (User Story 7), and otherwise refuses to start and logs the command to run, `styrmin db migrate`.

**Why this priority**: Fatih Acar proposed this setting, "similar to what prefect does". The revision check when the setting is off prevents the server from running on a database that lacks columns, which is the problem of issue #641.

**Independent Test**: Turn the setting off. Start on a database one revision behind; start exits with a non-zero code, the log gives `styrmin db migrate`, and the schema is unchanged. Start on a database at the latest revision; the server serves requests.

**Acceptance Scenarios**:

1. **Given** the setting off and a database at the latest revision, **When** the server starts, **Then** it applies nothing and serves requests.
2. **Given** the setting off and a database behind the latest revision, **When** the server starts, **Then** it exits with a non-zero code, logs `styrmin db migrate` as the command to run, and changes nothing.
3. **Given** the setting off and a database with tables but no recorded revision, **When** the server starts, **Then** it exits with a non-zero code, changes nothing, and logs `styrmin db migrate` as the command to run.
4. **Given** the setting off and an empty database, **When** the server starts, **Then** it exits with a non-zero code, changes nothing, and logs `styrmin db migrate` as the command to run.
5. **Given** the chart value for the setting set to off, **When** the chart is rendered, **Then** the server container receives the setting turned off.

---

### User Story 7 - `helm rollback` to the previous release works without a database step (Priority: P3)

After an upgrade, the person may roll back to the previous release. The database then records a revision that the older code does not know. The older server starts without applying anything and logs a warning that names the revision and says that a rollback of one release is supported. This works because every revision keeps the code of the previous release working (User Story 8).

**Why this priority**: A rollback is the way back from a faulty release. It only matters between two releases that both contain this change, so it has no effect on the first release.

**Independent Test**: Record a revision that this code does not know. Start the server; it serves requests, the warning is in the log, and the recorded revision is unchanged.

**Acceptance Scenarios**:

1. **Given** a database at a revision unknown to the code, **When** the server starts, **Then** it applies nothing, logs a warning that names the revision and says that a rollback of one release is supported, and serves requests.
2. **Given** the same database, **When** the person checks the recorded revision after the start, **Then** it is unchanged.

---

### User Story 8 - Revision authors get a schema check and a written rule (Priority: P3)

Styrmin maintainers who write revisions need two things. A test fails when the schema built by the revisions differs from the schema the models describe, so new installs get the schema the code expects. A written rule says that a revision only adds objects, and that a drop or rename comes one release after the code stopped using the object, so the previous release keeps working during a rolling update and after a rollback.

**Why this priority**: Fresh installs move from `create_all` to the revisions. Any difference between the two becomes a bug on every new install. The rule is what makes User Stories 3 and 7 safe.

**Independent Test**: Apply every revision to an empty database and compare it with the models, on PostgreSQL and on SQLite. The test reports no difference. Introduce a model change without a revision; the test fails.

**Acceptance Scenarios**:

1. **Given** an empty PostgreSQL database and an empty SQLite database, **When** every revision is applied and the result is compared with the models, **Then** the comparison finds no difference.
2. **Given** a model change with no matching revision, **When** the test runs, **Then** it fails and names the difference.
3. **Given** the migrations guide, **When** a revision author reads it, **Then** it states the rule for revisions that drop or rename objects.

---

### User Story 9 - The person who repairs a database by hand records an explicit revision (Priority: P3)

`styrmin db stamp` accepts a revision. Today it takes none and records the latest revision of the image that runs it, and the migrations guide tells people to run it on a database built by `create_all`. Run with the new image, it would record PR #631's revision without applying it. With User Story 2, nobody needs this command in the normal path; it stays for a database repaired by hand.

**Why this priority**: A safety fix for a documented command. It does not block the main path.

**Independent Test**: Build a database with `create_all` from the v0.2.6 models. Stamp it with the new code at `859c9d31dc11`. `styrmin db status` shows `859c9d31dc11`, not the latest revision.

**Acceptance Scenarios**:

1. **Given** a database built by `create_all`, **When** the person runs `styrmin db stamp 859c9d31dc11`, **Then** the recorded revision is `859c9d31dc11`.
2. **Given** the migrations guide, **When** the person reads the section on databases built by `create_all`, **Then** it no longer tells them to stamp the latest revision.

---

### Edge Cases

- **Several server processes on one database.** PostgreSQL: User Story 4. SQLite has no lock between processes; the documentation says SQLite supports one server process. The chart accepts `database.type: sqlite`.
- **A long migration.** User Story 5. The chart uses one `/health` for liveness and readiness, so the server cannot answer liveness during the migration without also declaring itself Ready. This is why the chart changes, and not only the server.
- **A failed revision with one replica.** With the Kubernetes default rolling update (25 % max surge, 25 % max unavailable), the old pod keeps serving while the new pod fails. On PostgreSQL, all pending revisions of one start run in one transaction (Alembic's default `transaction_per_migration=False`); this is deduced from the documentation and must be checked by the tests of User Story 3. SQLite cannot roll back every schema change in a transaction; the plan must state what a failed revision leaves on SQLite.
- **The old pod on the new schema.** During a rolling update, the old pod serves on the new schema until the new pod is Ready (10 to 20 seconds). A revision that drops a column would break the old pod's queries during that time; the rule of User Story 8 prevents it. PR #631's revision adds columns, fills them from existing data and replaces a global unique constraint by a unique index per deployment; it drops no column.
- **A database newer than the code after `helm rollback`.** User Story 7. This happens only between two releases that both contain this change.
- **`helm rollback` from the first release with this change to v0.2.6.** v0.2.6 does not read the recorded revision; it runs `create_all`, which adds nothing to existing tables, and serves on the newer schema. This works without a database step as long as the applied revisions follow FR-007. A later `helm upgrade` finds the database at the latest revision and applies nothing.
- **An old pod's open transaction blocks a revision.** On PostgreSQL, a revision that changes a table waits for the transactions that use the table, and new queries of the old pod queue behind it. The migration gives up after a short lock wait, rolls back, and the new pod restarts and tries again; the old pod keeps serving (FR-004).
- **A pod stopped during the migration** (a Helm timeout with `--atomic`, a node drain). The database rolls back the open transaction, so the recorded revision and the schema are unchanged, as in FR-004.
- **A new task worker before the new server has migrated.** The task worker's init container waits for `/health`, which the old pod answers, so a new task worker can start before the new server has migrated. Today only the daily session clean-up flow reads the database directly. Documented; no code change.
- **A developer's local SQLite database built by `create_all`.** It follows User Story 2 like any other database. A file created before v0.1.48 is refused; the developer guide says to delete it.
- **A database created before v0.1.48.** After several upgrades it has the tables of later releases but not the columns and indexes that later revisions added to older tables, so it matches no single revision (deduced, not checked). The index check of User Story 2 catches it, because `create_all` adds no index to an existing table.
- **A database created on v0.1.48 or v0.1.49.** It has the schema of `859c9d31dc11`, but three revisions of v0.1.50 that change data only never ran on it (deduced from the revisions, not checked). Recording `859c9d31dc11` means they will not run later either. This is already the case today; this change does not make it worse.
- **OpsMill's own installs.** The only remaining OpsMill Styrmin install, for the public sandboxes, was created with chart 0.1.60 on 2026-11-16 ([terraform-config 427291f](https://github.com/opsmill/terraform-config/commit/427291f4cbabda4048762d61bab6ab13fe19a6a3)), so it is in neither of the two cases above. Nobody has checked that its database has the index or matches `859c9d31dc11`.
- **Why a schema comparison cannot replace the fixed revision.** `859c9d31dc11` changes data only, so comparing schemas cannot prove that a database matches it. User Story 2 assumes the revision and checks one index to catch databases created before v0.1.48.

## Requirements *(mandatory)*

### Functional Requirements

Each requirement ends with the test that verifies it. The numbers match the PRD.

- **FR-001**: The server MUST apply the pending revisions before it serves requests. Test: a database at the revision before the latest; after start, it is at the latest.
- **FR-002**: On an empty database, the server MUST build the schema with the revisions, not with `create_all`, and record the latest revision. Test: empty database; after start, `styrmin db status` shows the latest revision.
- **FR-003**: On a database that has tables and no recorded revision, the server MUST record revision `859c9d31dc11`, never the latest revision of its own code, and then apply the pending revisions. Before it records that revision, it MUST check that the index `ix_backup_instance_id` on `backup.instance_id` (added by revision `9548830f81cd` in v0.1.48) exists. When that index is missing, the server MUST refuse to start, change nothing, and log what to do. `styrmin db migrate` MUST behave the same way. Tests: a database built with `create_all` by v0.2.6; after start, the latest revision is recorded and the columns of later revisions exist. The same database without that index; start exits with a non-zero code and the schema is unchanged.
- **FR-004**: When a revision fails at start, the server MUST exit with a non-zero code, log the failed revision and the error, never log the database URL or password, not fall back to `create_all`, and leave the database at the revision it had before this start. Test: a revision that raises; the exit code is not zero, `styrmin db status` is unchanged, the log names the revision.
- **FR-005**: When several server processes start at the same time on one PostgreSQL database, each pending revision MUST run once: one process applies the revisions, the others wait, find nothing to apply, and start. Test: three processes started at once on one database; the logs show one migration run.
- **FR-006**: A server start that applies revisions for up to 10 minutes MUST NOT be stopped by Kubernetes. The chart MUST have a startup probe on the server Deployment, configurable in its values. Test: the rendered chart shows the probe with a budget of at least 10 minutes; in the E2E cluster, a server start that takes 3 minutes and then applies the pending revisions of the upgrade from v0.2.6 completes without a pod restart.
- **FR-007**: A revision MUST keep the code of the previous release working: it only adds objects, and a drop or rename comes one release after the code stopped using the object. Check: code review, with the rule written in the migrations guide.
- **FR-008**: When the recorded revision is unknown to the code, the server MUST start without applying anything and log a warning that names the revision and says that a rollback of one release is supported. Test: a database at a revision this code does not know; the server serves requests, the warning is in the log, the recorded revision is unchanged. This depends on FR-007.
- **FR-009**: The schema that the revisions build MUST match the schema that the models describe, and a test MUST fail when they differ. Test: apply every revision to an empty database and compare it with the models, on PostgreSQL and SQLite; no difference expected. A difference found by this test is fixed in the same change, before fresh installs move to the revisions.
- **FR-010**: Users MUST be able to record an explicit revision with `styrmin db stamp`. Test: a database built with `create_all` on v0.2.6, stamped with the new code at `859c9d31dc11`; `styrmin db status` shows `859c9d31dc11`, not the latest revision.
- **FR-011**: A setting MUST turn the automatic migration off. It is on by default and has a matching chart value. When it is off, the server MUST apply nothing, start when the database is at the latest revision or at a revision unknown to the code (FR-008), and otherwise refuse to start and log the command to run (`styrmin db migrate`). Test: setting off and a database one revision behind; start exits with a non-zero code, the log gives the command, the schema is unchanged.
- **FR-012**: The documentation MUST describe the new behaviour in the same change (Constitution §VII):
  - `AGENTS.md` and `CLAUDE.md`, which say today that `create_all` builds fresh databases at start;
  - the migrations guide: the rule of FR-007, what the server does with a database built by `create_all`, `styrmin db stamp` with a revision, and one server process on SQLite;
  - the beta status page, in place of its TODO about the chart not running migrations;
  - the install pages of the user documentation, and a new upgrade page, `docs/docs/installation/upgrade.md`, served at `https://docs.styrmin.app/docs/installation/upgrade`. It describes the setting of FR-011, the startup probe of FR-006, and the `--timeout` to give `helm upgrade --wait` or `--atomic`, which must be longer than the startup probe budget. It has a section for a database created before v0.1.48, which the refusal message of FR-003 links to;
  - a changelog fragment;
  - an ADR for the decisions of this spec.

### Key Entities

- **Styrmin database** (existing): its recorded revision decides what the server does at start. States at start: empty; tables and no recorded revision, with or without the v0.1.48 index; a recorded revision older than the latest; the latest revision; a revision unknown to the code.
- **Server start** (existing): applies the revisions in place of `create_all`, or only checks the recorded revision when the setting of FR-011 is off.
- **Server Deployment of the Helm chart** (existing): gets a startup probe and a value for the setting of FR-011.

No new domain entity, no new revision, and no glossary change. GraphQL, the frontend and the SDK do not change.

### What the server does for each database state at start

| Database state at start | Automatic migration on | Automatic migration off | Requirement |
| --- | --- | --- | --- |
| Empty | Applies every revision from the first one and records the latest | Refuses to start, changes nothing, logs `styrmin db migrate` | FR-002, FR-011 |
| Recorded revision older than the latest | Applies the pending revisions | Refuses to start, changes nothing, logs `styrmin db migrate` | FR-001, FR-011 |
| Recorded revision is the latest | Applies nothing and starts | Applies nothing and starts | FR-001, FR-011 |
| Recorded revision unknown to this code | Starts, applies nothing, logs a warning | Starts, applies nothing, logs a warning | FR-008 |
| Tables, no recorded revision, v0.1.48 index present | Records `859c9d31dc11`, then applies the pending revisions | Refuses to start, changes nothing, logs `styrmin db migrate` | FR-003, FR-011 |
| Tables, no recorded revision, v0.1.48 index missing | Refuses to start, changes nothing, logs what to do | Refuses to start, changes nothing, logs what to do | FR-003 |

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Upgrading an install created with this release or a later one, to a release that changes the database, takes one command (`helm upgrade`) and no other step. Measured on the upgrade that adds PR #631's revision.
- **SC-002**: During such an upgrade, whether the database change succeeds or fails, a client that calls the API every second gets no error caused by the upgrade, as long as the change follows FR-007.
- **SC-003**: A failed database change leaves the install as it was: same schema, same data, and the previous version keeps serving.
- **SC-004**: An install created on v0.1.48 to v0.2.6 upgrades to the first release with this change with `helm upgrade` alone. Measured on a database built by v0.2.6.
- **SC-005**: A server of the new release changes nothing in a database created before v0.1.48, and its refusal message alone says what to do, with a link to the documentation page.

## Testing and coverage

- Tests check what the server does for each database state, not how the start is built.
- Unit and integration tests run on PostgreSQL and SQLite and cover each state of the table above, the lock between processes, a failed revision, an unknown revision, and the setting turned off. The `stamp` change goes into the existing CLI tests.
- The schema comparison test of FR-009 is new; no test in the repository compares the two schemas today (PRD, searched on 2026-12-16).
- E2E: every E2E shard already installs the chart from scratch. A read-only test on that stack checks that the database records the latest revision and that the server Deployment has the startup probe. It runs in CI.
- E2E of the upgrade from v0.2.6 (User Story 2, User Story 5, SC-004), run locally before the pull request. In its own vCluster, it installs chart and image v0.2.6, creates a record, and runs `helm upgrade` to the new chart with a server start delayed by 3 minutes. It checks four things: `859c9d31dc11` was recorded, the latest revision was reached, the record is still there, and no pod restarted. Constitution §V requires an E2E of the user-visible flow; this is the only upgrade that can run before a second release with this change exists.
- Local proof, described in the pull request: a database built by v0.2.6, then the new code with PR #631's revision added locally only. The server starts, records `859c9d31dc11`, applies PR #631's revision with no manual command, and the backup list works.
- An E2E of a later upgrade (User Story 1, scenario 2) between two releases that both contain this change cannot exist before the first such release is published. It is a follow-up.

## Out of Scope

- Automatic adoption of a database created before v0.1.48. The server refuses it (FR-003).
- A comparison of the whole schema before recording `859c9d31dc11`.
- `strategy: Recreate` for the server Deployment, and answering `/health` during the migration.
- An automatic check of FR-007; code review checks it in the first version.
- An E2E of a later upgrade between two releases that both contain this change, until the first such release is published.
- A downgrade at start. A rollback of more than one release needs `styrmin db downgrade` run by hand with the newer image.
- The Styrmin 1.x high-availability work ([INFP-800](https://opsmill.atlassian.net/browse/INFP-800)), application drivers and the driver model.
- Infrahub's own database migrations in the deployments that Styrmin manages.

## Dependencies and Merge Order

- This change adds no revision. Fatih Acar wants it merged before PR #631.
- Then PR #631 rebases on this change, and its revision `a2a102e37495` becomes the first revision that a server applies at start.
- Then #575, #656 and #568, which change no database schema.
- Whether this change ships in its own release before PR #631 is not decided. With FR-003, installs created on v0.1.48 or later upgrade without a manual command in both cases.

## Assumptions

- The database user of OpsMill's Styrmin installs can create and alter tables. Where it cannot, the setting of FR-011 is turned off and the migrations run separately.
- The public sandboxes' Styrmin database, built by `create_all` with chart 0.1.60, matches revision `859c9d31dc11` and has the v0.1.48 index. Nobody has checked it; reading that database needs a teammate's approval.
- Today's databases are small, so the revisions apply in seconds. This was not measured; FR-006 allows up to 10 minutes.
- The revisions and `create_all` build the same schema. Checked on 2026-12-16 at v0.2.6 with Alembic's `compare_metadata()`: no difference on SQLite or on PostgreSQL 16 (research R10). FR-009 makes this a permanent test.
- Test fixtures keep building their databases with `create_all`, as ADR-001 states. Only the tests of this feature apply revisions.
- The name of the setting of FR-011 is not decided. Proposed default: `STYRMIN_DB_MIGRATE_ON_START`, which follows the `STYRMIN_DB_` prefix of the database settings and mirrors Prefect's `PREFECT_SERVER_DATABASE_MIGRATE_ON_START`.
- No new dependency is expected: Alembic is already a dependency. To check during the implementation.

## Review Status and Open Decisions

- Proposed by Fatih Acar and agreed on 2026-12-16: FR-003 (treat a database without a recorded revision as v0.2.6) and FR-011 (a setting that turns the automatic migration off).
- Answered "ok looks good to me" by Fatih Acar, as a general answer to the first version of the PRD: FR-005, FR-006, FR-007, FR-008, FR-010 and the E2E coverage.
- Added after Fatih Acar's answers and not reviewed by him yet: in FR-003, the fixed revision `859c9d31dc11` and the index check; in FR-011, the revision check when the setting is off.
- Decided for this spec: the E2E that installs v0.2.6 and then upgrades to the new chart (User Story 2) is part of the first version, because Constitution §V requires an E2E of the user-visible flow of a new feature and allows a reviewer to waive it only for bug fixes and small changes. It runs locally, with PASS evidence in the pull request, and not in CI. Open for the reviewer: should it also run in CI? It needs its own shard, because a second Styrmin install cannot share the cluster of an existing shard, and a new shard is a CI change that needs approval.
- Open for Fatih Acar: the three details listed above, and the name of the setting of FR-011.
