# Driver iteration — the no-bump loop

**Status**: shipped in feature 013 (`specs/archive/013-driver-fingerprint/spec.md`).
Design rationale: [ADR-053](../adr/0053-driver-version-provenance-fingerprint.md).

Iterating on an application driver no longer requires bumping the
`spec.version` field in `driver.styrmin.yml`. Reload the driver as often
as you like; Styrmin uses a **provenance fingerprint** to decide whether
the new bytes are the same driver version it already knows or a new
revision worth recording.

See [`CONTEXT.md`](../../CONTEXT.md) for the canonical glossary entry
("Provenance fingerprint") and the related "Driver version" definition.

## tl;dr

- Edit `driver.styrmin.yml`, the values template, or `actions.py`,
  re-run `styrminctl drivers load-local-version <path>`, and Styrmin
  records a new `ApplicationDriverVersion` row.
- Re-run the same command on **unchanged** files and Styrmin returns the
  existing row instead of creating a new one. The one write it can make
  to the row: a row stored before Styrmin kept the driver's logo,
  description and links (`spec.info`, spec `020-driver-info-display`)
  gets those three values from the file, and a row stored before Styrmin
  kept the text of `actions.py` gets that text.
  See [How identity works](#how-identity-works).
- Actions run from the text of `actions.py` stored when the driver
  version was loaded. After editing `actions.py`, load the driver again
  and use the new driver version. No `docker compose build` is needed. See
  [Iterating on the actions of a local driver](#iterating-on-the-actions-of-a-local-driver).
- Every label that mentions a driver version now reads
  `<version>@<short-fingerprint>` (the first 7 hex chars of either the
  content hash or the resolved git commit SHA).

## How identity works

An `ApplicationDriverVersion` row is identified by the tuple:

```text
(application_driver_id, source_type, source_repository, source_branch,
 source_path, version, content_hash, source_commit_sha)
```

Exactly one of `content_hash` / `source_commit_sha` is non-null per row,
and the discriminator is `source_type`:

| `source_type` | Fingerprint column | Computed from |
|---------------|--------------------|---------------|
| `"local"` | `content_hash` | SHA-256 of the canonical concatenation of the three hashed files (see below). |
| `"git"` | `source_commit_sha` | The HEAD commit SHA of the cloned working tree, resolved by `dulwich`. |

A reload that matches every column of the identity tuple returns the
existing row. A reload that differs in any column — including the
fingerprint — creates a new row.

Before it returns the existing row, the load compares the `icon`,
`description` and `links` it parsed from `spec.info` with the stored
values. When any of them differs, it writes all three and commits; no
other column changes. Because the identity tuple pins the file content,
this changes only rows stored before these columns existed (spec
`020-driver-info-display`, research R5).

The driver version stores the text of its `actions.py`
(`actions_source`), and the agent runs that text in its action sandbox.
When the existing row was stored before this column existed, the load
fills it in. See `load_application_driver_from_object` in
`backend/styrmin_backend/services/applications.py` and
[ADR-093](../adr/0093-driver-actions-run-in-monty-in-the-agent.md).

The tuple is also enforced as a `UNIQUE` composite index in Postgres,
using `IS NOT DISTINCT FROM` nullability semantics so that the two
fingerprint columns can each be NULL on the "other" source type without
breaking uniqueness. See `backend/styrmin_backend/db/models.py`
(`ApplicationDriverVersion.__table_args__`) for the live definition.

## What the platform considers "different content"

For local drivers, three files contribute to the content hash:

1. `driver.styrmin.yml` — the driver spec.
2. The values template, whose file name comes from the server setting
   `STYRMIN_DRIVER_VALUES_TEMPLATE` (default `values.j2.yml`). A missing
   values template is hashed as empty bytes.
3. `actions.py`, **only when** `spec.actions` is non-empty. When the
   spec declares no actions, the file is omitted from the hash even if
   it exists on disk.

Each part is framed as its name (`driver.styrmin.yml`,
`values_template` or `actions.py`), a zero byte, and the length of its
bytes as an 8-byte big-endian integer, followed by the bytes. The framed
parts are concatenated and hashed with SHA-256, so a byte that moves
between files cannot give the same hash. The helpers live in
`backend/styrmin_backend/services/driver/hash.py`
(`compute_driver_content_hash`, and `compute_driver_directory_fingerprint`,
which reads the files of a driver directory) and are exercised by
`backend/tests/unit/services/driver/test_hash.py`. The loader calls
`compute_driver_directory_fingerprint` (`services/driver/loaders.py`).

## What it does **not** track

Anything outside the three hashed files is invisible to the fingerprint:

- `README.md`, screenshots, license files, examples
- Build artefacts, lockfiles, `.gitignore`
- Anything in a sub-directory the spec doesn't reference

Editing those files and reloading is a no-op — the row count stays the
same. Conversely, editing a comment in `driver.styrmin.yml` does
produce a new row because every byte of those three files counts.

## Git-sourced drivers

For `source_type = "git"`, Styrmin clones the requested
`(repository, branch)` into a tempdir and asks `dulwich` for the HEAD
commit SHA. That SHA is the fingerprint — the bytes of the working tree
are not re-hashed. Two implications:

- Re-running `drivers load-version` on the same commit returns the
  existing row (see [How identity works](#how-identity-works) for the
  one write it can make).
- A new commit pushed to the same branch produces a new row on the next
  load, even if the diff is whitespace-only.

The provider lives in
`backend/styrmin_backend/services/driver/provider.py`
(`GitDriverProvider.get_resolved_commit_sha`). Unit coverage:
`backend/tests/unit/services/driver/test_provider_commit_sha.py`.

The driver version stores the text of `actions.py` read from the clone at
that commit (`actions_source`), and its actions run from that text. A push
to the branch never changes what an existing driver version runs: load the
new commit and upgrade the deployment to move it.

## Iterating on the actions of a local driver

When a driver version is loaded, the server reads its `actions.py`, checks
that the agent can run it, and stores its text as `actions_source`
(`services/driver/loaders.py`, `services/applications.py`). A file the
agent cannot run fails the load with `INCOMPATIBLE_DRIVER_ACTION`. When an
agent operation runs a hook, the agent gets the stored text with
`agentOperationInput` and runs the hook's function in its action sandbox
([ADR-093](../adr/0093-driver-actions-run-in-monty-in-the-agent.md)). The
agent does not read the driver directory, so the driver does not have to
be in the agent container or pod.

An edit to `actions.py` therefore has no effect on a driver version that
is already loaded. After you edit an action:

1. Load the driver again, for example
   `uv run styrminctl drivers load-local-version /styrmin/drivers/my-app`
   on the dev stack (`docker compose up`, which `uv run invoke dev` runs),
   where the `server` service bind-mounts `./driver/examples` at
   `/styrmin/drivers` (read-only). The edit changes the fingerprint, so the
   load creates a new driver version that stores the edited text.
2. Create a deployment with the new driver version, or upgrade a
   deployment to it.

You do not need `docker compose build`, because the server reads the
edited file through the bind mount when you load the driver. Deployments
that use the driver version loaded before the edit keep running the text
stored with that version.

A driver version that declares an action for a hook and mode, and has no
stored `actions_source`, fails that hook step with `ACTION_SOURCE_MISSING`
(`services/driver/hooks.py`). This happens only for a driver version
loaded before Styrmin stored the text; load the driver again to store it.

On the local demo and in any other Helm install, the server reads a local
driver from its image. After an edit, rebuild the image, roll out the
server, then load the driver again. The agent needs no new image for a
driver edit.

## Row accumulation

Loads create rows; nothing removes them. Two consequences worth
internalising while iterating:

- The driver list will accumulate rows over a long iteration session.
  This is intentional — every row is an addressable identity that an
  existing deployment might be pinned to, so they cannot be silently
  garbage-collected.
- A future `styrminctl drivers prune` command will let operators
  collapse rows that no deployment references. Until that ships, drop
  the dev database (or delete rows manually through the GraphQL API) to
  reset.

If you're iterating against a fresh local dev stack, the simplest reset
is to recreate it — the server applies every Alembic revision when it
starts on an empty database, so a fresh DB gets the latest schema
directly.

## What you'll see in the UI / CLI / SDK

Every surface that renders a driver version now uses the
`format_driver_version_label` helper:

- Backend / SDK / CLI: `backend/styrmin_backend/services/driver/labels.py`
- Frontend: `frontend/src/lib/driverVersion.ts`

Both return `<version>@<short>` (7-character fingerprint) when the row
has a fingerprint, and the bare `version` string as a legacy fallback
when both fingerprint columns are NULL. Detail surfaces show the full
64-hex content hash or the full 40-char commit SHA next to a
copy-to-clipboard control.

Example CLI output after two reloads with one edit between them:

```text
Application driver version '1.0.0@a1b2c3d' loaded (id: 1)
  Content hash: a1b2c3d4e5f6...                       # full 64 chars
  ...
Application driver version '1.0.0@e9f0a1b' loaded (id: 2)
  Content hash: e9f0a1b2c3d4...                       # full 64 chars
```

## Migration / backfill

Both fingerprint columns are nullable, so no backfill is required.

The schema is versioned with **Alembic** — every model change ships a
revision in `backend/styrmin_backend/db/migrations/versions/`, which the
server applies when it starts, or `styrmin db migrate` applies (see
[ADR-001](../adr/0001-alembic-database-migrations.md),
[ADR-091](../adr/0091-server-applies-migrations-at-start.md) and
[`dev/guides/database-migrations.md`](database-migrations.md)).
Test fixtures build their databases with `metadata.create_all()`, which
never evolves an existing database, so a green test suite is not evidence
that a revision is unnecessary.

Legacy rows in pre-013 dev databases keep `content_hash = NULL` /
`source_commit_sha = NULL` and fall through to the legacy label (bare
`version`); reloading any such driver produces a new row with the
fingerprint populated. Operators who want clean labels everywhere should
reload each driver once.

## Related work

- ADR: [`0053-driver-version-provenance-fingerprint.md`](../adr/0053-driver-version-provenance-fingerprint.md)
- Spec: [`specs/archive/013-driver-fingerprint/spec.md`](../../specs/archive/013-driver-fingerprint/spec.md)
- Issue: [opsmill/styrmin#262](https://github.com/opsmill/styrmin/issues/262)
- Glossary: [`CONTEXT.md`](../../CONTEXT.md) — "Provenance fingerprint"
- Future: `styrminctl drivers prune` (planned)
