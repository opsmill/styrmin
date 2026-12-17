# Data Model: The server applies pending database migrations when it starts

**Feature**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md)

No table, column or revision changes. This page describes the states that `migrate_database()` reads, and the values it returns or raises.

## Database state at start

Read after the lock, inside the transaction (research R5).

| State | How it is recognised |
| --- | --- |
| `EMPTY` | No recorded revision, and none of the tables of `SQLModel.metadata` exists. Tables of other applications are ignored. |
| `V0_2_6` | No recorded revision, some Styrmin tables exist, and the table `backup` has the index `ix_backup_instance_id` on `["instance_id"]`. |
| `BEFORE_V0_1_48` | No recorded revision, some Styrmin tables exist, and the index is missing or the table `backup` does not exist. |
| `UP_TO_DATE` | The recorded revisions equal the heads of the code's script directory. |
| `BEHIND` | The recorded revision is known to the code and is an ancestor of the head. |
| `UNKNOWN_REVISION` | A recorded revision is not in the code's script directory. |

"No recorded revision" covers a missing `alembic_version` table and an empty one.

## Transitions

| From | `apply=True` (setting on, `styrmin db migrate`, `styrmin db init`) | `apply=False` (setting off) |
| --- | --- | --- |
| `EMPTY` | Upgrade from base to head → `UP_TO_DATE` | Raise `DatabaseBehindError(recorded=None)` |
| `V0_2_6` | Stamp `859c9d31dc11`, upgrade to head → `UP_TO_DATE` | Raise `DatabaseBehindError(recorded=None)` |
| `BEFORE_V0_1_48` | Raise `DatabaseTooOldError` | Raise `DatabaseTooOldError` |
| `BEHIND` | Upgrade to head → `UP_TO_DATE` | Raise `DatabaseBehindError(recorded=<revision>)` |
| `UP_TO_DATE` | Nothing | Nothing |
| `UNKNOWN_REVISION` | Nothing, warning | Nothing, warning |

A revision that raises during an upgrade turns any transition into `RevisionFailedError`, after a rollback to the state read at the start.

## Values

### `MigrationResult` (success)

| Field | Type | Meaning |
| --- | --- | --- |
| `state` | `DatabaseState` | The state read at the start |
| `recorded_before` | `tuple[str, ...]` | The recorded revisions before the start (empty when none) |
| `applied` | `tuple[str, ...]` | The revisions applied, in order, not counting the stamp |
| `stamped` | `str \| None` | `859c9d31dc11` when the start recorded it, else `None` |
| `recorded_after` | `tuple[str, ...]` | The recorded revisions after the commit |

Immutable dataclass. `UNKNOWN_REVISION` returns a result with `applied=()` and the warning already logged.

### Errors

All are subclasses of `DatabaseMigrationError(Exception)`. Each message is complete on its own and never contains the database URL. The engine of `migrate_database()` has `hide_parameters=True`, so the message of a failed statement does not list its parameters.

| Error | Raised when | Attributes | The message says |
| --- | --- | --- | --- |
| `DatabaseTooOldError` | `BEFORE_V0_1_48` | none | The database was created before v0.1.48; nothing was changed; either reinstall with an empty database or bring the schema to `859c9d31dc11` by hand and run `styrmin db stamp 859c9d31dc11`; see `https://docs.styrmin.app/docs/installation/upgrade#database-created-before-v0148` |
| `RevisionFailedError` | A revision raised, including a lock timeout | `revision: str`, `__cause__` | Revision `<id>` failed: `<error type>: <error message>`; the database was left at `<recorded before>`. Fix the cause of the error, then restart the server or run `styrmin db migrate`, or go back to the previous release with `helm rollback`. During a `helm upgrade`, the pod of the previous release keeps serving requests. |
| `StampFailedError`, a subclass of `RevisionFailedError` | Recording `859c9d31dc11` on a `V0_2_6` database raised, for example for a user that cannot create a table | as `RevisionFailedError`, with `revision="859c9d31dc11"` | Recording revision `859c9d31dc11` (v0.2.6) failed: `<error type>: <error message>`; the database was left with no recorded revision. Then the same next step |
| `DatabaseBehindError` | `apply=False` and the state is `EMPTY`, `V0_2_6` or `BEHIND` | `recorded: str \| None`, `head: str` | The database is at `<recorded or "no recorded revision">`, the code needs `<head>`; automatic migration is off (`STYRMIN_DB_MIGRATE_ON_START=false`); run `styrmin db migrate` |

### Constants

| Name | Value | Source |
| --- | --- | --- |
| `V0_2_6_REVISION` | `"859c9d31dc11"` | Latest revision of v0.1.50 to v0.2.6 (research R5) |
| `V0_1_48_INDEX` | table `backup`, index `ix_backup_instance_id`, columns `["instance_id"]` | Revision `9548830f81cd` and `Backup.instance_id` (research R5) |
| `MIGRATION_LOCK_KEY` | A fixed 64-bit integer, written as a literal | Research R4 |
| `MIGRATION_LOCK_TIMEOUT` | `"10s"`, set with `SET LOCAL lock_timeout` after the advisory lock | Research R4 |
| `MIGRATIONS_DIR` | The package's `db/migrations` directory; default of `migrate_database(script_location=...)` and of the CLI's Alembic config | Plan, design |
| `UPGRADE_DOCS_URL` | `https://docs.styrmin.app/docs/installation/upgrade#database-created-before-v0148` | Research R13 |

## Configuration

| Setting | Type | Default | Environment variable | Chart value |
| --- | --- | --- | --- | --- |
| `DatabaseSettings.db_migrate_on_start` | `bool` | `True` | `STYRMIN_DB_MIGRATE_ON_START` | `styrmin.database.migrateOnStart` |
