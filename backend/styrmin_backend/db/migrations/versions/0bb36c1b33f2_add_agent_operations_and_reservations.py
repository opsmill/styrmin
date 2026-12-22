"""add agent operations, deployment reservations and stored action source

Revision ID: 0bb36c1b33f2
Revises: 859c9d31dc11
Create Date: 2026-12-20 00:00:00.000000

Agent without Prefect (specs/agent-without-prefect/data-model.md):

- the ``agentoperation`` table, the work the server delegates to an agent;
- the ``deploymentreservation`` table, one top-level state-changing operation
  per deployment;
- ``applicationdriverversion.actions_source``, the stored text of ``actions.py``.

The ``agentoperation`` check constraints refuse impossible combinations of
status, lease, finish time, error and result (added to this unreleased
revision during review, rather than in a new one).

The enum types are created once up front and dropped explicitly in
``downgrade``, as in ``c0d1e2f3a4b5`` and ``e2f3a4b5c6d7``. The check
constraints use ``CASE`` instead of ``num_nonnulls`` so SQLite accepts them.
"""

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

# revision identifiers, used by Alembic.
revision: str = "0bb36c1b33f2"
down_revision: Union[str, Sequence[str], None] = "859c9d31dc11"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_KIND = (
    "agentoperationkind",
    (
        "CREATE_INSTANCE",
        "UPDATE_INSTANCE",
        "UPGRADE_INSTANCE",
        "RUN_JOB_COMMAND",
        "VELERO_BACKUP",
        "VELERO_RESTORE",
        "SYNC_BSL",
    ),
)
_STATUS = ("agentoperationstatus", ("PENDING", "RUNNING", "SUCCEEDED", "FAILED"))
_RECOVERY = ("agentoperationrecovery", ("FAIL", "RESUME"))
_HOLDER_KIND = ("deploymentreservationholderkind", ("TASK", "BACKUP", "RESTORE"))
_ENUMS = (_KIND, _STATUS, _RECOVERY, _HOLDER_KIND)

#: Mirrors ``AGENT_OPERATION_AT_MOST_ONE_PARENT_CHECK`` in ``db/models.py``.
_AT_MOST_ONE_PARENT_CHECK = (
    "(CASE WHEN task_id IS NULL THEN 0 ELSE 1 END)"
    " + (CASE WHEN backup_id IS NULL THEN 0 ELSE 1 END)"
    " + (CASE WHEN restore_id IS NULL THEN 0 ELSE 1 END) <= 1"
)
#: Mirrors ``AGENT_OPERATION_ATTEMPT_CHECK`` in ``db/models.py``.
_ATTEMPT_CHECK = "attempt >= 1 AND attempt <= 3"

# The status checks mirror ``AGENT_OPERATION_*_CHECK`` in ``db/models.py``:
# they refuse the combinations of status, lease, finish time, error and
# result that the repository never writes. Only an operation failed with
# ``PARENT_ENDED`` keeps ``lease_expires_at`` after it stops running.
_STATUS_CHECKS = (
    (
        "ck_agentoperation_lease_id",
        "(status = 'RUNNING' AND lease_id IS NOT NULL)"
        " OR (status <> 'RUNNING' AND lease_id IS NULL)",
    ),
    (
        "ck_agentoperation_lease_expiry",
        "(status = 'RUNNING' AND lease_expires_at IS NOT NULL)"
        " OR (status IN ('PENDING', 'SUCCEEDED') AND lease_expires_at IS NULL)"
        " OR (status = 'FAILED' AND (lease_expires_at IS NULL"
        " OR error_code = 'PARENT_ENDED'))",
    ),
    (
        "ck_agentoperation_finished_at",
        "(status IN ('SUCCEEDED', 'FAILED') AND finished_at IS NOT NULL)"
        " OR (status IN ('PENDING', 'RUNNING') AND finished_at IS NULL)",
    ),
    (
        "ck_agentoperation_error",
        "(status = 'FAILED' AND error_code IS NOT NULL)"
        " OR (status <> 'FAILED' AND error_code IS NULL AND error IS NULL)",
    ),
    (
        "ck_agentoperation_result",
        "(status = 'SUCCEEDED' AND result IS NOT NULL)"
        " OR (status <> 'SUCCEEDED' AND result IS NULL)",
    ),
)

_PARENT_INDEXES = (
    ("ix_agentoperation_task_id", "task_id"),
    ("ix_agentoperation_backup_id", "backup_id"),
    ("ix_agentoperation_restore_id", "restore_id"),
)


def _enum(spec: tuple[str, tuple[str, ...]]) -> sa.Enum:
    name, values = spec
    return sa.Enum(*values, name=name)


def _enum_column_type(
    bind: Connection, spec: tuple[str, tuple[str, ...]]
) -> sa.types.TypeEngine:
    """Return the column type for an enum without re-creating the type."""
    if bind.dialect.name == "postgresql":
        name, values = spec
        return postgresql.ENUM(*values, name=name, create_type=False)
    return _enum(spec)


def upgrade() -> None:
    """Create the agent operation tables and the stored action source.

    A server of this release that starts before ``styrmin db migrate`` runs
    creates the new tables with ``metadata.create_all()``, from the same model
    definitions. This revision therefore creates each table, index and column
    only when it is absent, so that the migration still applies afterwards.
    """
    bind = op.get_bind()
    for spec in _ENUMS:
        _enum(spec).create(bind, checkfirst=True)

    inspector = sa.inspect(bind)
    if not inspector.has_table("agentoperation"):
        _create_agentoperation(bind)
    existing_indexes = {
        index["name"] for index in inspector.get_indexes("agentoperation")
    }
    for index_name, columns in (
        ("ix_agentoperation_claim", ["status", "counts_toward_capacity", "created_at"]),
        ("ix_agentoperation_lease", ["status", "lease_expires_at"]),
        *((name, [column]) for name, column in _PARENT_INDEXES),
    ):
        if index_name not in existing_indexes:
            op.create_index(index_name, "agentoperation", columns)

    if not inspector.has_table("deploymentreservation"):
        _create_deploymentreservation(bind)

    driver_version_columns = {
        column["name"] for column in inspector.get_columns("applicationdriverversion")
    }
    if "actions_source" not in driver_version_columns:
        with op.batch_alter_table("applicationdriverversion") as batch_op:
            batch_op.add_column(sa.Column("actions_source", sa.Text(), nullable=True))


def _create_agentoperation(bind: Connection) -> None:
    op.create_table(
        "agentoperation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", _enum_column_type(bind, _KIND), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("backup_id", sa.Uuid(), nullable=True),
        sa.Column("restore_id", sa.Uuid(), nullable=True),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("status", _enum_column_type(bind, _STATUS), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error_code", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("recovery", _enum_column_type(bind, _RECOVERY), nullable=False),
        sa.Column("checkpoint", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("attempt", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "counts_toward_capacity",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
        sa.Column("lease_id", sa.Uuid(), nullable=True),
        sa.Column("lease_holder", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _AT_MOST_ONE_PARENT_CHECK, name="ck_agentoperation_at_most_one_parent"
        ),
        sa.CheckConstraint(_ATTEMPT_CHECK, name="ck_agentoperation_attempt_range"),
        *(sa.CheckConstraint(check, name=name) for name, check in _STATUS_CHECKS),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["deployment.id"],
            name="agentoperation_deployment_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["task.id"],
            name="agentoperation_task_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["backup_id"],
            ["backup.id"],
            name="agentoperation_backup_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["restore_id"],
            ["restore.id"],
            name="agentoperation_restore_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def _create_deploymentreservation(bind: Connection) -> None:
    op.create_table(
        "deploymentreservation",
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("holder_kind", _enum_column_type(bind, _HOLDER_KIND), nullable=False),
        sa.Column("holder_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["deployment.id"],
            name="deploymentreservation_deployment_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("deployment_id"),
    )


def downgrade() -> None:
    with op.batch_alter_table("applicationdriverversion") as batch_op:
        batch_op.drop_column("actions_source")

    op.drop_table("deploymentreservation")

    for index_name, _column in _PARENT_INDEXES:
        op.drop_index(index_name, table_name="agentoperation")
    op.drop_index("ix_agentoperation_lease", table_name="agentoperation")
    op.drop_index("ix_agentoperation_claim", table_name="agentoperation")
    op.drop_table("agentoperation")

    bind = op.get_bind()
    for spec in reversed(_ENUMS):
        _enum(spec).drop(bind, checkfirst=True)
