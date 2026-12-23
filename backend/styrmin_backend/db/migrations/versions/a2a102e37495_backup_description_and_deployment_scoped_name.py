"""backup description and a name unique per deployment (#39)

Revision ID: a2a102e37495
Revises: 859c9d31dc11
Create Date: 2026-11-27 00:00:00.000000

Backups can now be renamed and carry a description. A backup's name is unique
among all backups of its deployment, including the backups of the deployment's
earlier instances, because the backup history lists them together (ADR-0062).
The index that enforces this needs the deployment on the backup row, so the
upgrade adds ``backup.deployment_id`` and copies it from the backup's instance.
Names were unique across all backups before this revision, so the copy cannot
create a duplicate.

``backup.deployment_id`` stays nullable for one release. The previous release
does not set it, and its pod keeps creating backups while a rolling update runs
and after a ``helm rollback`` (ADR-0091). A row without a deployment is therefore
a backup that the previous release created on the upgraded database: its Velero
object has the backup's name, and the unique index does not cover it. A later
revision has to give these rows a deployment and a ``velero_backup_name``, and
resolve duplicate names, before it makes the column required.

The name of a backup's Velero ``Backup`` object is built from the backup's id
(``styrmin-<id>``), so a rename does not change it. Rows that an earlier
version created with a custom name already have a Velero object with that
name, so the upgrade stores it in ``metadata.velero_backup_name`` for those
rows only.

Downgrade and a later upgrade: the older code uses ``backup.name`` as the
name of the Velero object, and has no description column. So that every
backup stays restorable by the older code, the downgrade sets each name to the
name of the backup's Velero object: ``metadata.velero_backup_name`` when that
key is set (the key is then removed), the current name when the row has no
deployment, else ``styrmin-<id>``. When this changes
the name, the downgrade keeps the name in ``metadata.name_before_downgrade``.
It keeps a description in ``metadata.description_before_downgrade``. The older
code merges its metadata updates into the existing keys, so both survive.

The next upgrade reads the Velero object name from ``name``, as for any row
the older code wrote, then gives the name and the description back from those
keys and removes them. A backup renamed or created with a custom name after
the first upgrade therefore gets its name back, keeps no
``velero_backup_name``, and its Velero object ``styrmin-<id>`` is found again.

Limits that remain:

- While the database is downgraded, the older code shows ``styrmin-<id>``
  instead of such a backup's name, and shows no description.
- The downgrade refuses to run when two backups would have the same name,
  because the older schema requires names that are unique across all backups.
- If, while the database was downgraded, another backup of the same
  deployment got the kept name, the upgrade leaves the backup's name as
  ``styrmin-<id>`` and logs a warning with the backup's id. The operator can
  rename it.
"""

from collections import Counter, defaultdict
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from loguru import logger


revision: str = "a2a102e37495"
down_revision: Union[str, Sequence[str], None] = "859c9d31dc11"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEX_NAME = "ix_backup_deployment_id_name"
#: The name PostgreSQL gives the model's unnamed foreign key, so a migrated
#: database and one built by ``create_all()`` agree.
_DEPLOYMENT_FK_NAME = "backup_deployment_id_fkey"
_VELERO_NAME_KEY = "velero_backup_name"
#: Kept by the downgrade, given back and removed by the next upgrade.
_NAME_KEY = "name_before_downgrade"
_DESCRIPTION_KEY = "description_before_downgrade"

#: PostgreSQL's implicit name for the unnamed ``UNIQUE (name)`` of the initial schema.
_POSTGRES_CONSTRAINT_NAME = "backup_name_key"

#: SQLite reflects the unnamed constraint with ``name=None``. Batch mode can only
#: drop a named constraint, so the reflected metadata gets this naming
#: convention, as in ``c9d0e1f2a3b4_deployment_name_scoped_uniqueness``.
_SQLITE_NAMING_CONVENTION = {"uq": "uq_%(table_name)s_%(column_0_name)s"}
_SQLITE_DERIVED_CONSTRAINT_NAME = "uq_backup_name"

_backup = sa.table(
    "backup",
    sa.column("id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("description", sa.Text()),
    sa.column("metadata", sa.JSON()),
    sa.column("instance_id", sa.Uuid()),
    sa.column("deployment_id", sa.Uuid()),
)
_instance = sa.table(
    "applicationinstance",
    sa.column("id", sa.Uuid()),
    sa.column("deployment_id", sa.Uuid()),
)


def _find_global_name_constraint(bind) -> tuple[bool, str | None]:
    """Return ``(present, name)`` of the UNIQUE constraint on exactly ``backup.name``."""
    for constraint in sa.inspect(bind).get_unique_constraints("backup"):
        if list(constraint["column_names"]) == ["name"]:
            return True, constraint["name"]
    return False, None


def _metadata_value(metadata: dict):
    """Return ``metadata``, or SQL NULL when it is empty.

    With ``sa.JSON()``, a Python ``None`` is stored as the JSON value ``null``,
    not as SQL NULL, so an empty dict is written as ``sa.null()``.
    """
    return metadata or sa.null()


def _copy_deployment_ids(bind) -> None:
    """Set ``backup.deployment_id`` to the deployment of each backup's instance."""
    bind.execute(
        sa.update(_backup).values(
            deployment_id=sa.select(_instance.c.deployment_id)
            .where(_instance.c.id == _backup.c.instance_id)
            .scalar_subquery()
        )
    )
    # A backup always has an instance, but SQLite does not enforce foreign keys.
    # A row left without a deployment would pass for one that the previous
    # release created after this upgrade.
    orphans = bind.execute(
        sa.select(_backup.c.id).where(_backup.c.deployment_id.is_(None))
    ).all()
    if orphans:
        ids = ", ".join(str(row.id) for row in orphans)
        raise RuntimeError(
            "Cannot set backup.deployment_id: these backups reference an "
            f"application instance that does not exist: {ids}. Delete them or "
            "point them at an existing instance before you upgrade."
        )


def _store_velero_names_and_restore_kept_values(bind) -> None:
    """Record each custom Velero object name, then give back what a downgrade kept.

    A Python loop rather than SQL JSON functions, so it runs on PostgreSQL and
    SQLite. Runs after the global ``UNIQUE (name)`` is dropped, because a name
    given back can be used by a backup of another deployment.
    """
    rows = bind.execute(
        sa.select(
            _backup.c.id, _backup.c.name, _backup.c.deployment_id, _backup.c.metadata
        ).order_by(_backup.c.id)
    ).all()
    taken: defaultdict = defaultdict(set)
    for _, name, deployment_id, _ in rows:
        taken[deployment_id].add(name)

    velero_names = 0
    for backup_id, name, deployment_id, metadata in rows:
        current = metadata if isinstance(metadata, dict) else {}
        rest = {
            key: value
            for key, value in current.items()
            if key not in (_NAME_KEY, _DESCRIPTION_KEY)
        }
        values = {}

        # Before this revision, the Velero object was named after ``name``.
        if name != f"styrmin-{backup_id}":
            rest[_VELERO_NAME_KEY] = name
            velero_names += 1

        if _NAME_KEY in current:
            kept_name = current[_NAME_KEY]
            if kept_name in taken[deployment_id]:
                logger.warning(
                    "Backup {} keeps the name {!r} instead of {!r}: another backup "
                    "of its deployment got that name while the database was "
                    "downgraded. Rename one of the two backups.",
                    backup_id,
                    name,
                    kept_name,
                )
            else:
                values["name"] = kept_name
                taken[deployment_id].add(kept_name)
        if _DESCRIPTION_KEY in current:
            values["description"] = current[_DESCRIPTION_KEY]

        if rest != current:
            values["metadata"] = _metadata_value(rest)
        if values:
            bind.execute(
                sa.update(_backup).where(_backup.c.id == backup_id).values(**values)
            )
    logger.info(
        f"Stored {_VELERO_NAME_KEY} on {velero_names} backup(s) created with a "
        "custom name"
    )


def upgrade() -> None:
    bind = op.get_bind()

    op.add_column("backup", sa.Column("description", sa.Text(), nullable=True))
    with op.batch_alter_table("backup") as batch_op:
        batch_op.add_column(sa.Column("deployment_id", sa.Uuid(), nullable=True))

    _copy_deployment_ids(bind)

    present, constraint_name = _find_global_name_constraint(bind)
    if not present:
        pass
    elif bind.dialect.name == "postgresql":
        op.drop_constraint(
            constraint_name or _POSTGRES_CONSTRAINT_NAME, "backup", type_="unique"
        )
    else:
        with op.batch_alter_table(
            "backup", naming_convention=_SQLITE_NAMING_CONVENTION
        ) as batch_op:
            batch_op.drop_constraint(
                constraint_name or _SQLITE_DERIVED_CONSTRAINT_NAME, type_="unique"
            )

    # Every data change happens before the unique index exists.
    _store_velero_names_and_restore_kept_values(bind)

    with op.batch_alter_table("backup") as batch_op:
        batch_op.create_foreign_key(
            _DEPLOYMENT_FK_NAME, "deployment", ["deployment_id"], ["id"]
        )

    op.create_index(_INDEX_NAME, "backup", ["deployment_id", "name"], unique=True)


def downgrade() -> None:
    """Restore ``UNIQUE (name)`` across all backups and drop the new columns.

    See the module docstring: each name becomes the name of the backup's Velero
    object, and a changed name and a description are kept in the metadata for
    the next upgrade.
    """
    bind = op.get_bind()

    # Compute the names the rows will have first, so the duplicate check covers
    # names the rewrite produces and a refused downgrade changes nothing.
    rows = bind.execute(
        sa.select(
            _backup.c.id,
            _backup.c.name,
            _backup.c.description,
            _backup.c.metadata,
            _backup.c.deployment_id,
        )
    ).all()
    rewrites = {}
    names = Counter()
    for backup_id, name, description, metadata, deployment_id in rows:
        current = metadata if isinstance(metadata, dict) else {}
        rest = {k: v for k, v in current.items() if k != _VELERO_NAME_KEY}
        default_name = name if deployment_id is None else f"styrmin-{backup_id}"
        velero_name = current.get(_VELERO_NAME_KEY, default_name)
        if name != velero_name:
            rest[_NAME_KEY] = name
        if description is not None:
            rest[_DESCRIPTION_KEY] = description
        if velero_name != name or rest != current:
            rewrites[backup_id] = (velero_name, _metadata_value(rest))
        names[velero_name] += 1

    duplicates = {name: n for name, n in names.items() if n > 1}
    if duplicates:
        offenders = ", ".join(
            f"{name!r} ({n} backups)" for name, n in duplicates.items()
        )
        raise RuntimeError(
            "Refusing to downgrade: the older schema requires backup names to be "
            f"unique across all backups, and these names are used more than once: "
            f"{offenders}. Rename the backups before you downgrade."
        )

    op.drop_index(_INDEX_NAME, table_name="backup")

    for backup_id, (name, metadata) in rewrites.items():
        bind.execute(
            sa.update(_backup)
            .where(_backup.c.id == backup_id)
            .values(name=name, metadata=metadata)
        )

    if bind.dialect.name == "postgresql":
        op.create_unique_constraint(_POSTGRES_CONSTRAINT_NAME, "backup", ["name"])
        op.drop_constraint(_DEPLOYMENT_FK_NAME, "backup", type_="foreignkey")
        op.drop_column("backup", "deployment_id")
        op.drop_column("backup", "description")
    else:
        # The table rebuild leaves out the foreign key of the dropped column.
        with op.batch_alter_table("backup") as batch_op:
            batch_op.create_unique_constraint(_POSTGRES_CONSTRAINT_NAME, ["name"])
            batch_op.drop_column("deployment_id")
            batch_op.drop_column("description")
