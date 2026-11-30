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

The name of a backup's Velero ``Backup`` object is built from the backup's id
(``styrmin-<id>``), so a rename does not change it. Rows that an earlier
version created with a custom name already have a Velero object with that
name, so the upgrade stores it in ``metadata.velero_backup_name`` for those
rows only.

The older code uses ``backup.name`` as the Velero object name, so the
downgrade sets ``name`` back to ``metadata.velero_backup_name`` wherever that
key is set. A row created with a custom name before the upgrade and renamed
after it therefore stays restorable.

Downgrade limit: a backup created after the upgrade with a custom name, or a
default-named backup renamed after the upgrade, has a Velero object named
``styrmin-<id>``. The older code cannot find that object unless the backup's
name is ``styrmin-<id>``. The downgrade cannot repair this.
"""

from collections import Counter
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


def _set_metadata(bind, backup_id, metadata) -> None:
    bind.execute(
        sa.update(_backup).where(_backup.c.id == backup_id).values(metadata=metadata)
    )


def _copy_deployment_ids(bind) -> None:
    """Set ``backup.deployment_id`` to the deployment of each backup's instance."""
    bind.execute(
        sa.update(_backup).values(
            deployment_id=sa.select(_instance.c.deployment_id)
            .where(_instance.c.id == _backup.c.instance_id)
            .scalar_subquery()
        )
    )
    # A backup always has an instance, but SQLite does not enforce foreign keys,
    # so name any row without one instead of failing on NOT NULL below.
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


def upgrade() -> None:
    bind = op.get_bind()

    op.add_column("backup", sa.Column("description", sa.Text(), nullable=True))
    with op.batch_alter_table("backup") as batch_op:
        batch_op.add_column(sa.Column("deployment_id", sa.Uuid(), nullable=True))

    _copy_deployment_ids(bind)

    # A Python loop rather than SQL JSON functions, so it runs on PostgreSQL and SQLite.
    updated = 0
    for backup_id, name, metadata in bind.execute(
        sa.select(_backup.c.id, _backup.c.name, _backup.c.metadata)
    ).all():
        if name == f"styrmin-{backup_id}":
            continue
        current = metadata if isinstance(metadata, dict) else {}
        _set_metadata(bind, backup_id, {**current, _VELERO_NAME_KEY: name})
        updated += 1
    logger.info(
        f"Stored {_VELERO_NAME_KEY} on {updated} backup(s) created with a custom name"
    )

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

    with op.batch_alter_table("backup") as batch_op:
        batch_op.alter_column("deployment_id", existing_type=sa.Uuid(), nullable=False)
        batch_op.create_foreign_key(
            _DEPLOYMENT_FK_NAME, "deployment", ["deployment_id"], ["id"]
        )

    op.create_index(_INDEX_NAME, "backup", ["deployment_id", "name"], unique=True)


def downgrade() -> None:
    """Restore ``UNIQUE (name)`` across all backups and drop ``deployment_id``.

    See the module docstring: names come back from ``metadata.velero_backup_name``,
    and backups created or renamed after the upgrade without that key cannot be
    restored by the older code after this downgrade.
    """
    bind = op.get_bind()

    # Compute the names the rows will have first, so the duplicate check covers
    # names the rewrite produces and a refused downgrade changes nothing.
    rows = bind.execute(
        sa.select(_backup.c.id, _backup.c.name, _backup.c.metadata)
    ).all()
    rewrites = {}
    names = Counter()
    for backup_id, name, metadata in rows:
        if isinstance(metadata, dict) and _VELERO_NAME_KEY in metadata:
            rest = {k: v for k, v in metadata.items() if k != _VELERO_NAME_KEY}
            name = metadata[_VELERO_NAME_KEY]
            rewrites[backup_id] = (name, rest or None)
        names[name] += 1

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
