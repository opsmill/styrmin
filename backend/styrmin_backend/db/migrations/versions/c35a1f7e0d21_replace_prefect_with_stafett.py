"""replace Prefect with Stafett

Revision ID: c35a1f7e0d21
Revises: a2a102e37495
Create Date: 2026-12-28 00:00:00.000000

ADR-097 (specs/035-stafett-orchestration/data-model.md):

- the tables of Stafett, which hold the runs, their events and their schedules;
- ``deploymentreservation``, one top-level state-changing operation per deployment;
- ``jobenvironment``, the environment values of a running ``runJob`` task;
- ``applicationdriverversion.actions_source``, the stored text of ``actions.py``;
- ``task.run_id`` replaces ``task.prefect_flow_run_id``;
- ``backupschedule.prefect_deployment_id`` is dropped. Nothing read it.

Work that Prefect executed when Styrmin was upgraded cannot continue, so the
upgrade ends it as failed. Without this, a pending task would never end.
"""

from datetime import UTC, datetime
from typing import Any, Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection
from stafett import storage

# revision identifiers, used by Alembic.
revision: str = "c35a1f7e0d21"
down_revision: Union[str, Sequence[str], None] = "a2a102e37495"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_HOLDER_KIND = "deploymentreservationholderkind"
_HOLDER_KINDS = ("TASK", "BACKUP", "RESTORE")

_INTERRUPTED = (
    "Styrmin was upgraded to a release without Prefect while this work was in "
    "progress, so it did not finish. Request it again."
)


def _holder_kind(bind: Connection) -> sa.types.TypeEngine:
    if bind.dialect.name == "postgresql":
        return postgresql.ENUM(*_HOLDER_KINDS, name=_HOLDER_KIND, create_type=False)
    return sa.Enum(*_HOLDER_KINDS, name=_HOLDER_KIND)


def _fail_active(
    bind: Connection,
    table: str,
    active: tuple[str, ...],
    details: dict[sa.ColumnClause, Any],
) -> None:
    columns = {column["name"]: column for column in sa.inspect(bind).get_columns(table)}
    status = sa.column("status", columns["status"]["type"])
    target = sa.table(table, status, *details)
    bind.execute(
        target.update()
        # Compared as text: PostgreSQL refuses to use an enum value in the
        # transaction that adds it, as when every revision runs at once.
        .where(sa.cast(target.c.status, sa.Text).in_(active))
        .values({"status": "FAILED", **{c.name: v for c, v in details.items()}})
    )


def _fail_interrupted_work(bind: Connection) -> None:
    """End the work that only Prefect could finish, and its steps."""
    now = datetime.now(UTC)
    error = {"attempt": 1, "message": _INTERRUPTED, "occurred_at": now.isoformat()}
    _fail_active(
        bind, "task", ("PENDING", "RUNNING"), {sa.column("message"): _INTERRUPTED}
    )
    for table in ("backup", "restore"):
        _fail_active(
            bind,
            table,
            ("PENDING", "IN_PROGRESS"),
            {sa.column("error_message"): _INTERRUPTED},
        )
    _fail_active(
        bind,
        "step",
        ("PENDING", "RUNNING"),
        {
            sa.column("errors", sa.JSON): [error],
            sa.column("ended_at", sa.DateTime(timezone=True)): now,
        },
    )
    # The restore that would have ended this state was interrupted.
    _fail_active(bind, "deployment", ("RESTORING",), {})


def upgrade() -> None:
    bind = op.get_bind()
    storage.upgrade(bind)
    _fail_interrupted_work(bind)

    sa.Enum(*_HOLDER_KINDS, name=_HOLDER_KIND).create(bind, checkfirst=True)
    op.create_table(
        "deploymentreservation",
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("holder_kind", _holder_kind(bind), nullable=False),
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
    op.create_table(
        "jobenvironment",
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("env", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["task.id"],
            name="jobenvironment_task_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("task_id"),
    )
    with op.batch_alter_table("applicationdriverversion") as batch_op:
        batch_op.add_column(sa.Column("actions_source", sa.Text(), nullable=True))
    with op.batch_alter_table("task") as batch_op:
        batch_op.alter_column("prefect_flow_run_id", new_column_name="run_id")
    with op.batch_alter_table("backupschedule") as batch_op:
        batch_op.drop_column("prefect_deployment_id")


def downgrade() -> None:
    """Restore the previous tables. The runs and their history are deleted."""
    bind = op.get_bind()
    with op.batch_alter_table("backupschedule") as batch_op:
        batch_op.add_column(
            sa.Column("prefect_deployment_id", sa.Uuid(), nullable=True)
        )
    with op.batch_alter_table("task") as batch_op:
        batch_op.alter_column("run_id", new_column_name="prefect_flow_run_id")
    with op.batch_alter_table("applicationdriverversion") as batch_op:
        batch_op.drop_column("actions_source")
    op.drop_table("jobenvironment")
    op.drop_table("deploymentreservation")
    sa.Enum(*_HOLDER_KINDS, name=_HOLDER_KIND).drop(bind, checkfirst=True)
    storage.Tables().metadata.drop_all(bind)
