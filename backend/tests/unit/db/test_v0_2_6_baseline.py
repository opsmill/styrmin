"""The revisions that recognise a v0.2.6 database stay in the history (spec 034, research R5).

A database without a recorded revision is taken as v0.2.6 when it has the index that revision
``9548830f81cd`` (v0.1.48) creates, and is then recorded at ``V0_2_6_REVISION``.
"""

from alembic.script import ScriptDirectory

from styrmin_backend.db.migrate import MIGRATIONS_DIR, V0_1_48_INDEX, V0_2_6_REVISION
from styrmin_backend.db.models import Backup

V0_1_48_REVISION = "9548830f81cd"


def test_both_revisions_exist_in_the_script_directory() -> None:
    script = ScriptDirectory(str(MIGRATIONS_DIR))

    assert script.get_revision(V0_2_6_REVISION) is not None
    assert script.get_revision(V0_1_48_REVISION) is not None


def test_the_v0_1_48_revision_is_an_ancestor_of_the_v0_2_6_revision() -> None:
    script = ScriptDirectory(str(MIGRATIONS_DIR))

    ancestors = {
        revision.revision
        for revision in script.iterate_revisions(V0_2_6_REVISION, "base")
    }
    assert V0_1_48_REVISION in ancestors


def test_the_backup_model_declares_the_v0_1_48_index() -> None:
    indexes = {
        index.name: tuple(column.name for column in index.columns)
        for index in Backup.__table__.indexes
    }

    assert Backup.__tablename__ == V0_1_48_INDEX.table
    assert indexes[V0_1_48_INDEX.name] == V0_1_48_INDEX.columns
