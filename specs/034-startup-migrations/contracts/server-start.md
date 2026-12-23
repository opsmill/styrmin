# Contract: the server start and the database

Applies to the application start (`app_initialization`, used by `styrmin server start`, `fastapi dev` and `uvicorn styrmin_backend.server.app:app`) and to the database step that `styrmin server start` runs before uvicorn. States and errors: [data-model.md](../data-model.md).

## Order of the start

1. Configure logging (idempotent).
2. Log the telemetry line (unchanged, before the database wait).
3. Wait for the database (unchanged).
4. `migrate_database(apply=STYRMIN_DB_MIGRATE_ON_START)`. Replaces `init_db()` (`create_all`), which is removed.
5. The rest of the start, unchanged: default admin, install ID, Prefect manager, utilities, internal drivers.

The server opens its HTTP socket, and `/health` answers, only after step 5.

## Outcome per state

`MIGRATE_ON_START=true` (default):

| State | Writes | Log (level: content) | Process |
| --- | --- | --- | --- |
| `EMPTY` | Every revision | INFO: no recorded revision, empty database; INFO per applied revision; INFO: database at `<head>` | Starts |
| `V0_2_6` | Stamp `859c9d31dc11`, then pending revisions | INFO: no recorded revision, v0.1.48 index found, recording `859c9d31dc11` (v0.2.6); INFO per applied revision; INFO: database at `<head>` | Starts |
| `BEFORE_V0_1_48` | Nothing | ERROR: `DatabaseTooOldError` message | Exits non-zero |
| `BEHIND` | Pending revisions | INFO: database at `<recorded>`; INFO per applied revision; INFO: database at `<head>` | Starts |
| `UP_TO_DATE` | Nothing | INFO: database at `<head>`, nothing to apply | Starts |
| `UNKNOWN_REVISION` | Nothing | WARNING: database at `<revision>`, unknown to this version of Styrmin; a rollback of one release is supported; nothing applied. To bring the schema back to this version, run `styrmin db downgrade <head>` with the image of the newer release | Starts |
| Any, a revision raises | Nothing (rolled back) | ERROR: `RevisionFailedError` message, with the revision id, the error and what to do next | Exits non-zero |
| `V0_2_6`, recording `859c9d31dc11` raises | Nothing (rolled back) | ERROR: `StampFailedError` message, which starts with `Recording revision 859c9d31dc11 (v0.2.6) failed` | Exits non-zero |

`MIGRATE_ON_START=false`:

| State | Writes | Log | Process |
| --- | --- | --- | --- |
| `UP_TO_DATE` | Nothing | INFO: database at `<head>` | Starts |
| `UNKNOWN_REVISION` | Nothing | WARNING as above | Starts |
| `EMPTY`, `V0_2_6`, `BEHIND` | Nothing | ERROR: `DatabaseBehindError` message, which names `styrmin db migrate` | Exits non-zero |
| `BEFORE_V0_1_48` | Nothing | ERROR: `DatabaseTooOldError` message | Exits non-zero |

## The database step of `styrmin server start`

It configures logging and logs the telemetry line, then runs `migrate_database()` inside `asyncio.run()` before `uvicorn.run()`, on its own engine. The telemetry line is logged once per process: when uvicorn runs one process, the application start runs in the same process and does not log it again; with `--workers N`, each worker process logs it once. It never uses the application's cached engine (`get_async_engine()`), so no connection of its event loop reaches uvicorn's loop.

## Exit codes

| How the server was started | Exit code on a `DatabaseMigrationError` |
| --- | --- |
| `styrmin server start` (any `--workers`) | 1, before uvicorn starts |
| `uvicorn …:app` or `fastapi dev`, one process | 3 (uvicorn's startup failure code) |

## Several processes

- PostgreSQL: the processes take a transaction-level advisory lock one after the other. A process that finds the lock taken logs at INFO "another server process is applying database revisions; waiting" before it blocks. The first applies the pending revisions; each other process then reads `UP_TO_DATE` and starts. Each revision runs once.
- PostgreSQL: once the lock is held, the transaction sets `lock_timeout` to 10 seconds. A revision that waits longer for a table lock fails with `RevisionFailedError`, everything rolls back, and the process exits non-zero.
- SQLite: no lock. One server process is supported.

## Secrecy

No log line and no error message contains the database URL, the host string with credentials, or the password, in any state or failure. The engine of `migrate_database()` has `hide_parameters=True`, so the message of a failed statement does not list the parameters that a revision binds.
