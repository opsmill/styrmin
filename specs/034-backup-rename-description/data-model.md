# Data Model: Rename Backups and Add a Description

## Backup (table `backup`)

Changed fields only. All other fields stay as they are in `backend/styrmin_backend/db/models.py`.

| Field | Type | Change | Rules |
|-------|------|--------|-------|
| `name` | `str`, not null | No longer unique across all backups. Unique per `deployment_id` (changed on 2026-11-30 from per `instance_id`, see research R3). | 1–255 characters after leading and trailing whitespace is removed. Default `styrmin-<id>`. |
| `deployment_id` | `UUID \| None`, foreign key to `deployment.id` | New | Nullable for one release (changed on 2026-12-22, see research R3). The deployment of `instance_id`, copied when the backup is created. `NULL` only on a backup that the previous release created after the migration. Never changes, because an instance never moves to another deployment. Exists only for the unique index; the backup history still joins through the instances (ADR-062). Not exposed in GraphQL. |
| `description` | `str \| None`, text, nullable | New | At most 2,000 characters. Empty or whitespace-only input is stored as `NULL`. |
| `metadata_["velero_backup_name"]` | `str`, optional key in the existing JSON column | New key in `BackupMetadata` | Written by the migration, for rows that existed before this feature and have a custom name, and by the first rename of a custom-named row without a deployment. |

### Constraints and indexes

| Before | After |
|--------|-------|
| `backup_name_key`: `UNIQUE (name)` (unnamed in the initial schema, so PostgreSQL named it `backup_name_key`) | Dropped |
| — | `ix_backup_deployment_id_name`: `UNIQUE (deployment_id, name)` |
| — | `backup_deployment_id_fkey`: `FOREIGN KEY (deployment_id) REFERENCES deployment (id)` |
| `ix_backup_instance_id` on `(instance_id)` | Kept, because the new index does not start with `instance_id` |

The model declares the new index in `__table_args__`, so that `metadata.create_all()` builds the same schema for fresh databases and test fixtures.

### Derived value: the Velero object name

`velero_backup_name(backup)`, in `services/backup/metadata.py`:

```text
metadata_.velero_backup_name  if set                    (a row that an earlier version created with a custom name)
backup.name                   if deployment_id is NULL  (a row that the previous release created after the migration)
"styrmin-" + str(backup.id)   otherwise                 (every new row, and old rows with the default name)
```

This is the only place that builds the name of a backup's Velero `Backup` object.

### State transitions

None change. Updates to `name` and `description` are allowed in every `BackupStatus`.

## Alembic revision

One revision whose parent is the current head (`859c9d31dc11`, check with `alembic heads` before you write it):

1. Add the column `backup.description` (`sa.Text`, nullable), and the column `backup.deployment_id` (`sa.Uuid`, nullable).
2. Copy `applicationinstance.deployment_id` into `backup.deployment_id`. Names are unique across all backups before this revision, so the copy cannot create two backups of one deployment with the same name. A backup whose instance does not exist stops the upgrade with an error that lists it.
3. Drop the unique constraint on `backup.name`. Find it by inspection, as `c9d0e1f2a3b4_deployment_name_scoped_uniqueness.py` does. On SQLite, use `batch_alter_table` with a naming convention.
4. Backfill: for each row where `name != 'styrmin-' || id`, set `metadata.velero_backup_name = name`. Write it as a short Python loop over `SELECT id, name, metadata`, which works on both PostgreSQL and SQLite, so that it does not depend on the JSON functions of one database. The same loop gives back what a downgrade kept (see below); it runs after step 3 because a name it gives back can be used by a backup of another deployment.
5. Add the foreign key `backup_deployment_id_fkey` (batch mode on SQLite). The column stays nullable; a later release makes it required.
6. Create the unique index `ix_backup_deployment_id_name` on `(deployment_id, name)`.

Downgrade:

1. Compute each row's new name: the name of its Velero object, which is `metadata.velero_backup_name` when set (the key is removed), the current name when `deployment_id` is `NULL`, else `styrmin-<id>`. The older code uses the name as the Velero object name. When the name changes, keep the old one in `metadata.name_before_downgrade`. Keep a description in `metadata.description_before_downgrade`.
2. Refuse to run if any two rows would share a name, because the old constraint would reject them.
3. Drop the index, then write the new names and metadata.
4. Re-create `UNIQUE (name)`.
5. Drop `deployment_id` with its foreign key, and drop `description`.

A later upgrade stores `velero_backup_name` from `name` when it is not `styrmin-<id>`, as for any row the older code wrote, gives back the kept name and description, and removes the two keys. If another backup of the same deployment got the kept name while the database was downgraded, the backup keeps `styrmin-<id>` and the upgrade logs a warning with its id. These changes happen before the unique index is created.

## Velero Backup object (Kubernetes, not stored by Styrmin)

| Attribute | Before | After |
|-----------|--------|-------|
| `metadata.name` | `backup.name` at flow run time | `velero_backup_name(backup)` |
| label `styrmin.io/backup-id` | absent | `<backup id>` on new objects |

## Not changed

- `Restore.name` and the name of the Velero `Restore` object (`restore.name`). Restores cannot be renamed.
- `EnvironmentBackup.name`.
- `BackupSchedule`. See research R10.
