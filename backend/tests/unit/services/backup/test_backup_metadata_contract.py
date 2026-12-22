"""The ``Backup.metadata_`` key contract, and proof the type checker enforces it.

``Backup.metadata_`` is a plain ``JSON`` column, so nothing in the database tier
can tie the workflow that *writes* a key to the GraphQL resolver that *reads*
it. :class:`BackupMetadata` is that tie, and the failure it exists to prevent is
a spelling one: the Velero result payload the backup flow consumes calls the
expiry ``expiration``, while the persisted key is ``expires_at``. A writer
carrying the upstream spelling through would leave ``Backup.expiresAt`` null
forever — with no runtime error anywhere, because a plain ``dict`` accepts any
key.

So the contract is only worth having if the type checker rejects the misspelling:
``tests/integration/services/backup/test_backup_metadata_contract.py`` runs ``ty`` to prove it.
"""

from __future__ import annotations

from uuid import uuid4

from styrmin_backend.services.backup.metadata import (
    BackupMetadata,
    read_backup_metadata,
    velero_backup_name,
)
from styrmin_backend.db.models import Backup

# Every key the backup pipeline writes or reads, and nothing else. Pinned so
# adding a key is a deliberate edit here as well as in the TypedDict — the
# point of the contract is that writer and reader agree on this exact set.
PIPELINE_KEYS = frozenset(
    {"timeout", "ttl", "ttl_source", "expires_at", "velero_backup_name"}
)

# Velero's own spelling of the expiry, which is what reaches the workflow from
# the Prefect Variable payload. It must NOT be a usable metadata key.
VELERO_EXPIRY_SPELLING = "expiration"


def test_backup_metadata_declares_exactly_the_pipeline_keys() -> None:
    """The TypedDict is the single declaration of the persisted key names.

    Both halves matter: a key missing from the set means a writer cannot
    persist it, and an extra key means something is being written that no
    reader projects.
    """
    assert set(BackupMetadata.__annotations__) == set(PIPELINE_KEYS)


def test_velero_expiry_spelling_is_not_a_metadata_key() -> None:
    """``expiration`` is Velero's field name, not ours — the rename is the trap."""
    assert VELERO_EXPIRY_SPELLING not in BackupMetadata.__annotations__
    assert "expires_at" in BackupMetadata.__annotations__


def test_read_backup_metadata_narrows_without_copying_or_validating() -> None:
    """The reader-side narrowing is a type-level operation only.

    It must not copy (readers compare identity in nothing, but a copy would
    quietly diverge from the row) and must not validate — a hand-edited row
    holding a wrong-typed value has to reach the reader's own degrade-to-null
    guard rather than raising inside a GraphQL resolver.
    """
    raw = {"ttl": "2160h", "ttl_source": "environment"}
    assert read_backup_metadata(raw) is raw

    # ``metadata_`` is NULL on rows written before the column carried anything.
    assert read_backup_metadata(None) == {}

    # A stored value of the wrong type is passed straight through.
    corrupt = {"expires_at": 1234}
    assert read_backup_metadata(corrupt) is corrupt


def test_velero_backup_name_defaults_to_the_backup_id() -> None:
    backup = Backup(
        name="renamed",
        status="completed",
        instance_id=uuid4(),
        deployment_id=uuid4(),
    )
    assert velero_backup_name(backup) == f"styrmin-{backup.id}"


def test_velero_backup_name_is_the_name_of_a_backup_without_a_deployment() -> None:
    """The previous release sets no deployment and names the object after the name."""
    backup = Backup(name="golden", status="completed", instance_id=uuid4())
    assert velero_backup_name(backup) == "golden"


def test_velero_backup_name_uses_the_name_stored_for_a_legacy_backup() -> None:
    backup = Backup(
        name="renamed",
        status="completed",
        instance_id=uuid4(),
        metadata_={"velero_backup_name": "before-upgrade"},
    )
    assert velero_backup_name(backup) == "before-upgrade"
