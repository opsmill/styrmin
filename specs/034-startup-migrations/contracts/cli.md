# Contract: CLI commands

Commands of the `styrmin` CLI that this feature changes. Every command keeps its `--config-file` option.

## `styrmin server start`

| | Before | After |
| --- | --- | --- |
| Database step | None in the command; the application start ran `create_all` | Runs `migrate_database(apply=STYRMIN_DB_MIGRATE_ON_START)` before `uvicorn.run()`; the function waits for the database on its own engine and never touches the application's cached engine |
| On a `DatabaseMigrationError` | Not applicable | Prints the error message in red, exits with code 1, uvicorn does not start |
| Options | `--host`, `--port`, `--workers`, `--reload`, `--config-file` | Unchanged |

## `styrmin db migrate`

| | Before | After |
| --- | --- | --- |
| Behaviour | `alembic upgrade head` | `migrate_database(apply=True)`: every state of [server-start.md](server-start.md) with the setting on, whatever `STYRMIN_DB_MIGRATE_ON_START` says |
| Database without a recorded revision, v0.1.48 index present | Fails: tables already exist | Records `859c9d31dc11`, applies the pending revisions, exits 0 |
| Database without a recorded revision, index missing | Fails: tables already exist | Prints the `DatabaseTooOldError` message, changes nothing, exits 1 |
| Unknown revision | Alembic error, exits 1 | Prints the warning, changes nothing, exits 0 |
| Failed revision | Prints the error, exits 1 | Prints the `RevisionFailedError` message, database unchanged, exits 1 |
| Success message | "All migrations applied successfully." | Unchanged, plus the recorded revision |

## `styrmin db init`

Same as `styrmin db migrate` (the two commands already ran the same `upgrade head`). Messages keep their "Initializing database…" wording.

## `styrmin db stamp REVISION`

| | Before | After |
| --- | --- | --- |
| Arguments | None; always records `head` | `REVISION` positional and required (any revision id, `head` or `base` that Alembic accepts) |
| Without `REVISION` | Records `head` | Usage error from Cyclopts, exits non-zero, writes nothing |
| `styrmin db stamp 859c9d31dc11` on a database built by `create_all` | Not possible | Records `859c9d31dc11`; `styrmin db status` shows it |
| Help text | "Stamp the database at the latest migration version" | Says it records the given revision without running migrations, and that the server does this by itself for a database built before this release |

This is a change of the command's interface; the changelog fragment `641.changed.md` states it.

## `styrmin db status`, `styrmin db downgrade`

No change. They keep calling Alembic's command API, and `env.py` keeps its `asyncio.run()` path when no connection is passed.
