"""Tests for the backups command group."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from styrmin_sdk.exceptions import ResourceAlreadyExistsError, ResourceNotFoundError, StyrminError
from styrminctl.cli import app
from styrminctl.commands import backups as backups_commands

BACKUP_UUID = "d4e5f6a7-b8c9-0123-def0-123456789abc"
INSTANCE_UUID = "e5f6a7b8-c9d0-1234-ef01-23456789abcd"
PREVIOUS_INSTANCE_UUID = "c3d4e5f6-a7b8-9012-cdef-0123456789ab"
RESTORE_UUID = "f6a7b8c9-d0e1-2345-f012-3456789abcde"
DEPLOYMENT_UUID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
ENV_UUID = "b2c3d4e5-f6a7-8901-bcde-f12345678901"

NS = "ns-1"
APP_VERSION = "1.4.2"


def _make_deployment(
    *,
    name: str,
    deployment_id: str = DEPLOYMENT_UUID,
    instance_id: str | None = INSTANCE_UUID,
    application_version: str = APP_VERSION,
    deleted_at: str | None = None,
):
    """Build a mock deployment whose ``.name`` is a real string (the resolver matches on it)."""
    deployment = MagicMock(id=deployment_id, application_version=application_version, deleted_at=deleted_at)
    deployment.name = name
    deployment.application_instance = MagicMock(id=instance_id) if instance_id is not None else None
    return deployment


def _make_completed_backup(
    backup_id: str = BACKUP_UUID,
    *,
    instance_id: str = INSTANCE_UUID,
    application_version: str = APP_VERSION,
    expires_at: datetime | None = None,
    deployment_id: str = DEPLOYMENT_UUID,
    name: str = "backup-1",
    description: str | None = None,
):
    """A completed backup as ``list_backups`` returns it, with real name, expiry, version and deployment values."""
    backup = MagicMock(
        id=backup_id, status="completed", instance_id=instance_id, expires_at=expires_at, description=description
    )
    backup.name = name
    backup.instance.application_version = application_version
    backup.instance.deployment_id = deployment_id
    return backup


def _make_environment(*, name: str, env_id: str = ENV_UUID):
    env = MagicMock(id=env_id)
    env.name = name
    return env


def _seed_name_lookup(mock_client: MagicMock, *, deployments: list, environments: list | None = None) -> None:
    """Wire environments.list / deployments.list for a deployment-name lookup."""
    envs = environments if environments is not None else [_make_environment(name="prod")]
    mock_client.environments.list = AsyncMock(return_value=envs)
    mock_client.deployments.list = AsyncMock(return_value=deployments)


def test_backups_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        app(["backups", "--help"])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "create" in output
    assert "get" in output
    assert "list" in output
    assert "delete" in output
    assert "update" in output
    assert "restore" in output
    assert "restore-get" in output
    assert "restore-list" in output


# --- create ---------------------------------------------------------------


def test_backups_create_by_deployment_name(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    _seed_name_lookup(mock_client, deployments=[_make_deployment(name="demo")])
    mock_backup = MagicMock(id=BACKUP_UUID, status="pending")
    mock_backup.name = "backup-1"
    mock_client.backups.create_backup = AsyncMock(return_value=mock_backup)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "demo"])
    assert exc.value.code == 0
    mock_client.backups.create_backup.assert_called_once_with(instance_id=INSTANCE_UUID, name=None, description=None)
    assert "backup-1" in capsys.readouterr().out


def test_backups_create_by_deployment_name_scoped_to_environment(mock_client: MagicMock) -> None:
    _seed_name_lookup(
        mock_client,
        environments=[_make_environment(name="prod"), _make_environment(name="staging", env_id=ENV_UUID)],
        deployments=[_make_deployment(name="demo")],
    )
    mock_client.backups.create_backup = AsyncMock(return_value=MagicMock(id=BACKUP_UUID, status="pending"))

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "demo", "--environment", "prod"])
    assert exc.value.code == 0
    # Only the matching environment is queried for deployments.
    mock_client.deployments.list.assert_called_once_with(ENV_UUID)
    mock_client.backups.create_backup.assert_called_once_with(instance_id=INSTANCE_UUID, name=None, description=None)


def test_backups_create_by_deployment_id(mock_client: MagicMock) -> None:
    mock_client.deployments.get = AsyncMock(return_value=_make_deployment(name="demo"))
    mock_client.backups.create_backup = AsyncMock(return_value=MagicMock(id=BACKUP_UUID, status="pending"))

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "--id", DEPLOYMENT_UUID])
    assert exc.value.code == 0
    mock_client.deployments.get.assert_called_once_with(DEPLOYMENT_UUID)
    mock_client.backups.create_backup.assert_called_once_with(instance_id=INSTANCE_UUID, name=None, description=None)


def test_backups_create_by_instance_id_escape_hatch(mock_client: MagicMock) -> None:
    mock_client.backups.create_backup = AsyncMock(return_value=MagicMock(id=BACKUP_UUID, status="pending"))

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "--instance-id", INSTANCE_UUID, "--name", "my-backup"])
    assert exc.value.code == 0
    # The escape hatch bypasses deployment resolution entirely.
    mock_client.deployments.get.assert_not_called()
    mock_client.backups.create_backup.assert_called_once_with(
        instance_id=INSTANCE_UUID, name="my-backup", description=None
    )


def test_backups_create_passes_description(mock_client: MagicMock) -> None:
    mock_client.backups.create_backup = AsyncMock(return_value=MagicMock(id=BACKUP_UUID, status="pending"))

    with pytest.raises(SystemExit) as exc:
        app(
            [
                "backups",
                "create",
                "--instance-id",
                INSTANCE_UUID,
                "--name",
                "before-upgrade",
                "--description",
                "Taken before 2.0",
            ]
        )
    assert exc.value.code == 0
    mock_client.backups.create_backup.assert_called_once_with(
        instance_id=INSTANCE_UUID, name="before-upgrade", description="Taken before 2.0"
    )


def test_backups_create_without_target_is_rejected(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        app(["backups", "create"])
    assert exc.value.code == 1
    mock_client.backups.create_backup.assert_not_called()
    assert "Provide a deployment name" in capsys.readouterr().out


def test_backups_create_no_active_instance_errors(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    mock_client.deployments.get = AsyncMock(return_value=_make_deployment(name="demo", instance_id=None))

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "--id", DEPLOYMENT_UUID])
    assert exc.value.code == 1
    mock_client.backups.create_backup.assert_not_called()
    assert "no active instance" in capsys.readouterr().out


def test_backups_create_ambiguous_name_errors(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    _seed_name_lookup(
        mock_client,
        environments=[_make_environment(name="prod"), _make_environment(name="staging", env_id=ENV_UUID)],
        deployments=[_make_deployment(name="demo")],  # returned for every environment -> two matches
    )

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "demo"])
    assert exc.value.code == 1
    mock_client.backups.create_backup.assert_not_called()
    assert "Multiple deployments named" in capsys.readouterr().out


# --- list -----------------------------------------------------------------


def test_backups_list_by_deployment_name(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    _seed_name_lookup(mock_client, deployments=[_make_deployment(name="demo")])
    mock_backup = MagicMock(
        id=BACKUP_UUID,
        status="completed",
        started_at="x",
        completed_at="y",
        size_bytes=1,
        expires_at="2026-11-01T12:04:06+00:00",
    )
    mock_backup.name = "backup-1"
    mock_backup.instance.application_version = APP_VERSION
    mock_client.backups.list_backups = AsyncMock(return_value=[mock_backup])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "demo"])
    assert exc.value.code == 0
    mock_client.backups.list_backups.assert_called_once_with(deployment_id=DEPLOYMENT_UUID, status=None)
    assert "backup-1" in capsys.readouterr().out


def test_backups_list_by_deployment_id_without_active_instance(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``list --id`` lists the deployment's history even when it has no active instance."""
    monkeypatch.setenv("COLUMNS", "200")
    mock_client.deployments.get = AsyncMock(return_value=_make_deployment(name="demo", instance_id=None))
    mock_backup = MagicMock(
        id=BACKUP_UUID,
        status="completed",
        started_at="x",
        completed_at="y",
        size_bytes=1,
        expires_at=None,
    )
    mock_backup.name = "backup-1"
    mock_backup.instance.application_version = APP_VERSION
    mock_client.backups.list_backups = AsyncMock(return_value=[mock_backup])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "--id", DEPLOYMENT_UUID])
    assert exc.value.code == 0
    mock_client.deployments.get.assert_called_once_with(DEPLOYMENT_UUID)
    mock_client.backups.list_backups.assert_called_once_with(deployment_id=DEPLOYMENT_UUID, status=None)
    assert "backup-1" in capsys.readouterr().out


def test_backups_list_shows_application_version_column(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each row shows the application version of the instance the backup was taken of."""
    monkeypatch.setenv("COLUMNS", "200")
    _seed_name_lookup(mock_client, deployments=[_make_deployment(name="demo")])
    newer = MagicMock(
        id=BACKUP_UUID, status="completed", started_at="x", completed_at="y", size_bytes=1, expires_at=None
    )
    newer.name = "backup-2"
    newer.instance.application_version = "2.0.0"
    older = MagicMock(
        id="11111111-2222-3333-4444-555555555555",
        status="completed",
        started_at="x",
        completed_at="y",
        size_bytes=1,
        expires_at=None,
    )
    older.name = "backup-1"
    older.instance.application_version = APP_VERSION
    mock_client.backups.list_backups = AsyncMock(return_value=[newer, older])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "demo"])
    assert exc.value.code == 0
    lines = capsys.readouterr().out.splitlines()
    header = next(line for line in lines if "application_version" in line)
    assert header.index("status") < header.index("application_version") < header.index("started_at")
    newer_row = next(line for line in lines if "backup-2" in line)
    older_row = next(line for line in lines if "backup-1" in line)
    assert "2.0.0" in newer_row
    assert APP_VERSION in older_row


def test_backups_list_shows_expiry_column(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recorded expiration renders in the ``expires_at`` column (SC-005)."""
    # Rich ellipsizes cells that do not fit; widen the console so the header
    # and the full ISO timestamp are asserted verbatim instead of truncated.
    monkeypatch.setenv("COLUMNS", "200")
    mock_backup = MagicMock(
        id=BACKUP_UUID,
        status="completed",
        started_at="x",
        completed_at="y",
        size_bytes=1,
        expires_at="2026-11-01T12:04:06+00:00",
    )
    mock_backup.name = "backup-1"
    mock_backup.instance.application_version = APP_VERSION
    mock_client.backups.list_backups = AsyncMock(return_value=[mock_backup])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "--instance-id", INSTANCE_UUID])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "expires_at" in output
    assert "2026-11-01T12:04:06+00:00" in output


def test_backups_list_renders_dash_without_expiry(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backup with no recorded expiration renders the em-dash placeholder."""
    monkeypatch.setenv("COLUMNS", "200")
    mock_backup = MagicMock(
        id=BACKUP_UUID,
        status="failed",
        started_at="x",
        completed_at="y",
        size_bytes=None,
        expires_at=None,
    )
    mock_backup.name = "backup-1"
    mock_backup.instance.application_version = APP_VERSION
    mock_client.backups.list_backups = AsyncMock(return_value=[mock_backup])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "--instance-id", INSTANCE_UUID])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "expires_at" in output
    assert "—" in output


def test_backups_list_by_instance_id_escape_hatch(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    mock_client.backups.list_backups = AsyncMock(return_value=[])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "--instance-id", INSTANCE_UUID])
    assert exc.value.code == 0
    mock_client.backups.list_backups.assert_called_once_with(instance_id=INSTANCE_UUID, status=None)
    assert "No backups found" in capsys.readouterr().out


# --- get / delete ---------------------------------------------------------


def test_backups_get(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    mock_backup = MagicMock(
        id=BACKUP_UUID,
        name="backup-1",
        status="completed",
        instance_id=INSTANCE_UUID,
        started_at="2024-01-01",
        completed_at="2024-01-01",
        size_bytes=1024,
        error_message=None,
        ttl="2160h",
        expires_at="2026-11-01T12:04:06+00:00",
    )
    mock_backup.instance.application_version = APP_VERSION
    mock_client.backups.get_backup = AsyncMock(return_value=mock_backup)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "get", BACKUP_UUID])
    assert exc.value.code == 0
    mock_client.backups.get_backup.assert_called_once_with(BACKUP_UUID)
    output = capsys.readouterr().out
    assert BACKUP_UUID in output
    assert f"Application version: {APP_VERSION}" in output
    assert "TTL: 2160h" in output
    assert "Expires at: 2026-11-01T12:04:06+00:00" in output


def test_backups_get_without_retention_metadata(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    """``get`` still prints the retention lines with the em-dash placeholder."""
    mock_backup = MagicMock(
        id=BACKUP_UUID,
        name="backup-1",
        status="failed",
        instance_id=INSTANCE_UUID,
        started_at="2024-01-01",
        completed_at=None,
        size_bytes=None,
        error_message=None,
        ttl=None,
        expires_at=None,
    )
    mock_client.backups.get_backup = AsyncMock(return_value=mock_backup)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "get", BACKUP_UUID])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "TTL: —" in output
    assert "Expires at: —" in output


def test_backups_get_shows_description(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    mock_backup = MagicMock(
        id=BACKUP_UUID,
        status="completed",
        instance_id=INSTANCE_UUID,
        description="Taken before the 2.0 upgrade",
        error_message=None,
    )
    mock_backup.name = "pre-upgrade"
    mock_client.backups.get_backup = AsyncMock(return_value=mock_backup)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "get", BACKUP_UUID])
    assert exc.value.code == 0
    assert "Description: Taken before the 2.0 upgrade" in capsys.readouterr().out


def test_backups_list_shows_description_cut_short(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "250")
    long_text = "x" * 60
    long_backup = MagicMock(
        id=BACKUP_UUID, status="completed", started_at="x", completed_at="y", size_bytes=1, expires_at=None
    )
    long_backup.name = "backup-long"
    long_backup.description = long_text
    long_backup.instance.application_version = APP_VERSION
    short_backup = MagicMock(
        id="11111111-2222-3333-4444-555555555555",
        status="completed",
        started_at="x",
        completed_at="y",
        size_bytes=1,
        expires_at=None,
        description="short notes",
    )
    short_backup.name = "backup-short"
    short_backup.instance.application_version = APP_VERSION
    mock_client.backups.list_backups = AsyncMock(return_value=[long_backup, short_backup])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "--instance-id", INSTANCE_UUID])
    assert exc.value.code == 0
    lines = capsys.readouterr().out.splitlines()
    header = next(line for line in lines if "application_version" in line)
    assert header.index("name") < header.index("description") < header.index("status")
    long_row = next(line for line in lines if "backup-long" in line)
    assert "x" * (backups_commands.DESCRIPTION_COLUMN_WIDTH - 1) + "…" in long_row
    assert long_text not in long_row
    assert "short notes" in next(line for line in lines if "backup-short" in line)


# --- update ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(["--name", "pre-upgrade"], {"name": "pre-upgrade", "description": None}, id="name"),
        pytest.param(["--description", "notes"], {"name": None, "description": "notes"}, id="description"),
        pytest.param(["--description", ""], {"name": None, "description": ""}, id="clear-description"),
        pytest.param(
            ["--name", "pre-upgrade", "--description", "notes"],
            {"name": "pre-upgrade", "description": "notes"},
            id="both",
        ),
    ],
)
def test_backups_update(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], args: list[str], expected: dict[str, str | None]
) -> None:
    updated = MagicMock(id=BACKUP_UUID)
    updated.name = expected["name"] or "backup-1"
    mock_client.backups.update_backup = AsyncMock(return_value=updated)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "update", BACKUP_UUID, *args])
    assert exc.value.code == 0
    mock_client.backups.update_backup.assert_called_once_with(BACKUP_UUID, **expected)
    assert f"Backup '{updated.name}' updated" in capsys.readouterr().out


def test_backups_update_without_options_is_a_usage_error(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    mock_client.backups.update_backup = AsyncMock()

    with pytest.raises(SystemExit) as exc:
        app(["backups", "update", BACKUP_UUID])
    assert exc.value.code == 1
    mock_client.__aenter__.assert_not_awaited()
    mock_client.backups.update_backup.assert_not_called()
    assert "Provide --name, --description, or both." in capsys.readouterr().out


def test_backups_update_name_taken_prints_the_server_error(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    mock_client.backups.update_backup = AsyncMock(
        side_effect=ResourceAlreadyExistsError(
            'A backup named "taken" already exists for this deployment. Choose a different name.', "ALREADY_EXISTS"
        )
    )

    with pytest.raises(SystemExit) as exc:
        app(["backups", "update", BACKUP_UUID, "--name", "taken"])
    assert exc.value.code == 1
    out = " ".join(capsys.readouterr().out.split())  # undo Rich's line wrapping
    assert 'A backup named "taken" already exists for this deployment. Choose a different name.' in out
    assert "backups list" not in out
    # This error carries no existing_backup_id, so no id line is printed.
    assert "already has this name" not in out


@pytest.mark.parametrize(
    ("argv", "method"),
    [
        (["get", BACKUP_UUID], "get_backup"),
        (["update", BACKUP_UUID, "--name", "x"], "update_backup"),
        (["delete", BACKUP_UUID], "delete_backup"),
        (["restore", BACKUP_UUID], "create_restore"),
    ],
)
def test_backups_unknown_backup_id_prints_list_hint(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], argv: list[str], method: str
) -> None:
    setattr(
        mock_client.backups,
        method,
        AsyncMock(side_effect=ResourceNotFoundError(f"Backup {BACKUP_UUID} not found", "NOT_FOUND")),
    )

    with pytest.raises(SystemExit) as exc:
        app(["backups", *argv])
    assert exc.value.code == 1
    out = " ".join(capsys.readouterr().out.split())  # undo Rich's line wrapping
    assert f"Backup {BACKUP_UUID} not found" in out
    # The hint runs as written once a deployment name is filled in: `backups list` needs a deployment.
    assert "Run `styrminctl backups list <deployment>` to find backup ids." in out


def test_backups_delete(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    mock_client.backups.delete_backup = AsyncMock(return_value=None)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "delete", BACKUP_UUID])
    assert exc.value.code == 0
    mock_client.backups.delete_backup.assert_called_once_with(BACKUP_UUID)
    assert "deleted" in capsys.readouterr().out.lower()


# --- restore --------------------------------------------------------------


def test_backups_restore_backup_id_alone_sends_only_the_backup_id(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    """A backup is restored into the deployment it was taken of, so the command sends only its id."""
    mock_restore = MagicMock(id=RESTORE_UUID, status="pending")
    mock_restore.name = "restore-1"
    mock_client.backups.create_restore = AsyncMock(return_value=mock_restore)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", BACKUP_UUID])
    assert exc.value.code == 0
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    mock_client.backups.list_backups.assert_not_called()
    mock_client.deployments.get.assert_not_called()
    assert "restore-1" in capsys.readouterr().out


@pytest.mark.parametrize(
    "target_args",
    [
        pytest.param(["--target-deployment", "demo"], id="by-deployment-name"),
        pytest.param(["--target-deployment-id", DEPLOYMENT_UUID], id="by-deployment-id"),
        pytest.param(["--target-instance-id", INSTANCE_UUID], id="by-instance-id"),
        # --environment narrows --target-deployment, so it is refused next to a backup id too.
        pytest.param(["--environment", "prod"], id="environment"),
        # This refusal comes before the "only one of" refusal.
        pytest.param(
            ["--target-deployment-id", DEPLOYMENT_UUID, "--target-instance-id", INSTANCE_UUID],
            id="two-target-options",
        ),
    ],
)
def test_backups_restore_backup_id_with_a_target_option_is_refused(
    mock_client: MagicMock,
    capsys: pytest.CaptureFixture[str],
    *,
    target_args: list[str],
) -> None:
    """The target options work only with ``--last``; the refusal comes before any call to the server."""
    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", BACKUP_UUID, *target_args])
    assert exc.value.code == 1
    # The client is never opened, so neither the target lookup nor the restore reaches the server.
    mock_client.__aenter__.assert_not_awaited()
    mock_client.backups.create_restore.assert_not_called()
    # Rich wraps the long message to the terminal width; compare it as one line.
    output = " ".join(capsys.readouterr().out.split())
    assert "work only with --last" in output
    assert "restored into the deployment it was taken of" in output
    assert f"Run the command again without {target_args[0]}" in output


def test_backups_restore_target_namespace_is_an_unknown_option(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", BACKUP_UUID, "--target-namespace", NS])
    assert exc.value.code == 1
    mock_client.__aenter__.assert_not_awaited()
    mock_client.backups.create_restore.assert_not_called()
    assert 'Unknown option: "--target-namespace"' in capsys.readouterr().err


@pytest.mark.parametrize(
    "target_args",
    [
        pytest.param(["--target-deployment", "demo"], id="by-deployment-name"),
        pytest.param(["--target-deployment-id", DEPLOYMENT_UUID], id="by-deployment-id"),
    ],
)
def test_backups_restore_last_by_deployment(
    mock_client: MagicMock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    target_args: list[str],
) -> None:
    """``--last`` picks the newest completed backup of the deployment's history, even of a replaced instance."""
    monkeypatch.setenv("COLUMNS", "200")
    _seed_name_lookup(mock_client, deployments=[_make_deployment(name="demo")])
    mock_client.deployments.get = AsyncMock(return_value=_make_deployment(name="demo"))
    newest = _make_completed_backup(instance_id=PREVIOUS_INSTANCE_UUID, application_version="1.4.1")
    older = _make_completed_backup("11111111-2222-3333-4444-555555555555")
    mock_client.backups.list_backups = AsyncMock(return_value=[newest, older])
    mock_client.backups.create_restore = AsyncMock(return_value=MagicMock(id=RESTORE_UUID, status="pending"))

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", "--yes", *target_args])
    assert exc.value.code == 0
    mock_client.backups.list_backups.assert_called_once_with(deployment_id=DEPLOYMENT_UUID, status="completed")
    # The backup comes from the replaced instance. The command sends only its id: the server
    # restores it into the deployment it was taken of.
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    assert BACKUP_UUID in capsys.readouterr().out


def test_backups_restore_last_by_instance_id(mock_client: MagicMock) -> None:
    """``--last --target-instance-id`` needs no namespace option and sends only the chosen backup's id."""
    newest = _make_completed_backup()
    mock_client.deployments.get = AsyncMock(return_value=_make_deployment(name="demo"))
    mock_client.backups.list_backups = AsyncMock(return_value=[newest])
    mock_client.backups.create_restore = AsyncMock(return_value=MagicMock(id=RESTORE_UUID, status="pending"))

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", "--target-instance-id", INSTANCE_UUID])
    assert exc.value.code == 0
    mock_client.backups.list_backups.assert_called_once_with(instance_id=INSTANCE_UUID, status="completed")
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)


def test_backups_restore_last_requires_a_target(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last"])
    assert exc.value.code == 1
    mock_client.backups.list_backups.assert_not_called()
    mock_client.backups.create_restore.assert_not_called()
    assert "--last requires a target" in capsys.readouterr().out


def test_backups_restore_last_and_backup_id_is_rejected(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        app(
            [
                "backups",
                "restore",
                BACKUP_UUID,
                "--last",
                "--target-instance-id",
                INSTANCE_UUID,
            ]
        )
    assert exc.value.code == 1
    mock_client.backups.create_restore.assert_not_called()
    assert "not both" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("target_args", "expected_list_call", "expected_message"),
    [
        pytest.param(
            ["--target-deployment", "demo"],
            {"deployment_id": DEPLOYMENT_UUID, "status": "completed"},
            "No completed backups found for deployment 'demo'",
            id="by-deployment-name",
        ),
        pytest.param(
            ["--target-deployment-id", DEPLOYMENT_UUID],
            {"deployment_id": DEPLOYMENT_UUID, "status": "completed"},
            f"No completed backups found for deployment '{DEPLOYMENT_UUID}'",
            id="by-deployment-id",
        ),
        pytest.param(
            ["--target-instance-id", INSTANCE_UUID],
            {"instance_id": INSTANCE_UUID, "status": "completed"},
            f"No completed backups found for instance {INSTANCE_UUID}",
            id="by-instance-id",
        ),
    ],
)
def test_backups_restore_last_no_completed_backups_exits_nonzero(
    mock_client: MagicMock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    target_args: list[str],
    expected_list_call: dict[str, str],
    expected_message: str,
) -> None:
    """The failure names the deployment when one is targeted, and the instance otherwise."""
    monkeypatch.setenv("COLUMNS", "200")
    _seed_name_lookup(mock_client, deployments=[_make_deployment(name="demo")])
    mock_client.deployments.get = AsyncMock(return_value=_make_deployment(name="demo"))
    mock_client.backups.list_backups = AsyncMock(return_value=[])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", *target_args])
    assert exc.value.code == 1
    mock_client.backups.list_backups.assert_called_once_with(**expected_list_call)
    mock_client.backups.create_restore.assert_not_called()
    assert expected_message in capsys.readouterr().out


def test_backups_restore_without_backup_id_or_last_is_rejected(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore"])
    assert exc.value.code == 1
    mock_client.backups.create_restore.assert_not_called()
    assert "backup_id is required" in capsys.readouterr().out


def test_backups_restore_conflicting_targets_rejected(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    """With ``--last``, only one target option may name whose backup history is used."""
    with pytest.raises(SystemExit) as exc:
        app(
            [
                "backups",
                "restore",
                "--last",
                "--target-deployment-id",
                DEPLOYMENT_UUID,
                "--target-instance-id",
                INSTANCE_UUID,
            ]
        )
    assert exc.value.code == 1
    mock_client.backups.create_restore.assert_not_called()
    assert "only one of" in capsys.readouterr().out.lower()


def test_backups_restore_get(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    mock_restore = MagicMock(
        id=RESTORE_UUID,
        name="restore-1",
        status="completed",
        backup_id=BACKUP_UUID,
        target_namespace=NS,
        target_instance_id=None,
        started_at="2024-01-01",
        completed_at="2024-01-01",
        error_message=None,
    )
    mock_client.backups.get_restore = AsyncMock(return_value=mock_restore)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore-get", RESTORE_UUID])
    assert exc.value.code == 0
    mock_client.backups.get_restore.assert_called_once_with(RESTORE_UUID)
    assert RESTORE_UUID in capsys.readouterr().out


def test_backups_restore_list(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    mock_restore = MagicMock(
        id=RESTORE_UUID,
        status="completed",
        target_namespace=NS,
        started_at="2024-01-01",
        completed_at="2024-01-01",
    )
    mock_restore.name = "restore-1"
    mock_client.backups.list_restores = AsyncMock(return_value=[mock_restore])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore-list", BACKUP_UUID])
    assert exc.value.code == 0
    mock_client.backups.list_restores.assert_called_once_with(backup_id=BACKUP_UUID, status=None)
    assert RESTORE_UUID[:8] in capsys.readouterr().out


def test_backups_restore_list_empty(mock_client: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    mock_client.backups.list_restores = AsyncMock(return_value=[])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore-list", BACKUP_UUID])
    assert exc.value.code == 0
    assert "No restores found" in capsys.readouterr().out


def test_backups_create_error(mock_client: MagicMock) -> None:
    mock_client.backups.create_backup = AsyncMock(side_effect=StyrminError("API error"))

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "--instance-id", INSTANCE_UUID])
    assert exc.value.code == 1


# --- restore --last: expiry and earlier instances (#304 review) ------------


def _arm_restore_last(mock_client: MagicMock, backups: list, *, deployment=None) -> None:
    mock_client.deployments.get = AsyncMock(return_value=deployment or _make_deployment(name="demo"))
    mock_client.backups.list_backups = AsyncMock(return_value=backups)
    mock_client.backups.create_restore = AsyncMock(return_value=MagicMock(id=RESTORE_UUID, status="pending"))


def _restore_last(*extra: str) -> int | str | None:
    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", "--target-deployment-id", DEPLOYMENT_UUID, *extra])
    return exc.value.code


def test_backups_restore_last_skips_expired_backups(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    expired = _make_completed_backup(
        "11111111-2222-3333-4444-555555555555", expires_at=datetime.now(UTC) - timedelta(days=1)
    )
    usable = _make_completed_backup(expires_at=datetime.now(UTC) + timedelta(days=30))
    _arm_restore_last(mock_client, [expired, usable])

    assert _restore_last() == 0
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    output = capsys.readouterr().out
    assert "Skipped 1 newer completed backup(s) whose expiry date has passed" in output
    assert f"(id: {BACKUP_UUID}, application version {APP_VERSION})" in output


def test_backups_restore_last_fails_when_every_backup_expired(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    _arm_restore_last(mock_client, [_make_completed_backup(expires_at=datetime.now(UTC) - timedelta(days=1))])

    assert _restore_last() == 1
    mock_client.backups.create_restore.assert_not_called()
    output = capsys.readouterr().out
    assert "that have not expired" in output
    assert "1 completed backup(s) have passed their expiry date" in output


def test_backups_restore_last_of_the_current_instance_does_not_ask(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    _arm_restore_last(mock_client, [_make_completed_backup()])

    assert _restore_last() == 0
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    assert "Warning" not in capsys.readouterr().out


def test_backups_restore_last_of_an_earlier_instance_needs_yes_without_a_terminal(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    _arm_restore_last(
        mock_client, [_make_completed_backup(instance_id=PREVIOUS_INSTANCE_UUID, application_version="1.4.1")]
    )

    assert _restore_last() == 1
    mock_client.backups.create_restore.assert_not_called()
    output = " ".join(capsys.readouterr().out.split())  # undo Rich's line wrapping
    assert "earlier instance" in output
    assert "application version 1.4.1" in output
    assert f"runs application version {APP_VERSION} now" in output
    assert "HelmRelease" in output
    assert "Pass --yes" in output


@pytest.mark.parametrize(("answer", "code"), [(True, 0), (False, 1)])
def test_backups_restore_last_of_an_earlier_instance_asks_in_a_terminal(
    mock_client: MagicMock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    answer: bool,
    code: int,
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: True)
    asked: list[str] = []

    def _ask(prompt: str, **_: object) -> bool:
        asked.append(prompt)
        return answer

    monkeypatch.setattr(backups_commands.Confirm, "ask", _ask)
    _arm_restore_last(mock_client, [_make_completed_backup(instance_id=PREVIOUS_INSTANCE_UUID)])

    assert _restore_last() == code
    assert asked == ["Restore this backup?"]
    if answer:
        mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    else:
        mock_client.backups.create_restore.assert_not_called()
        assert "Restore cancelled." in capsys.readouterr().out


def test_backups_restore_last_into_a_deleted_deployment_is_refused(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    _arm_restore_last(
        mock_client,
        [_make_completed_backup()],
        deployment=_make_deployment(name="demo", deleted_at="2026-10-01T00:00:00+00:00"),
    )

    assert _restore_last("--yes") == 1
    mock_client.backups.create_restore.assert_not_called()
    output = capsys.readouterr().out
    assert "Deployment 'demo' was deleted" in output
    assert f"styrminctl backups list --id {DEPLOYMENT_UUID}" in output


# --- restore --last --target-instance-id: earlier instances (#532 review) --


def _restore_last_of_instance(instance_id: str, *extra: str) -> int | str | None:
    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", "--target-instance-id", instance_id, *extra])
    return exc.value.code


def test_backups_restore_last_of_an_earlier_instance_id_needs_yes_without_a_terminal(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raw instance id that is an earlier instance of its deployment asks like ``--target-deployment-id`` does."""
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    _arm_restore_last(
        mock_client, [_make_completed_backup(instance_id=PREVIOUS_INSTANCE_UUID, application_version="1.4.1")]
    )

    assert _restore_last_of_instance(PREVIOUS_INSTANCE_UUID) == 1
    mock_client.backups.list_backups.assert_called_once_with(instance_id=PREVIOUS_INSTANCE_UUID, status="completed")
    mock_client.backups.create_restore.assert_not_called()
    output = " ".join(capsys.readouterr().out.split())  # undo Rich's line wrapping
    assert "earlier instance of deployment 'demo'" in output
    assert "application version 1.4.1" in output
    assert f"runs application version {APP_VERSION} now" in output
    assert "Pass --yes" in output


def test_backups_restore_last_of_an_earlier_instance_id_with_yes_restores(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    _arm_restore_last(
        mock_client, [_make_completed_backup(instance_id=PREVIOUS_INSTANCE_UUID, application_version="1.4.1")]
    )

    assert _restore_last_of_instance(PREVIOUS_INSTANCE_UUID, "--yes") == 0
    mock_client.deployments.get.assert_awaited_with(DEPLOYMENT_UUID)
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    assert "earlier instance of deployment 'demo'" in capsys.readouterr().out


def test_backups_restore_last_of_the_active_instance_id_does_not_ask(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    _arm_restore_last(mock_client, [_make_completed_backup()])

    assert _restore_last_of_instance(INSTANCE_UUID) == 0
    # The command looks up the deployment the backup was taken of, to compare its active instance.
    mock_client.deployments.get.assert_awaited_with(DEPLOYMENT_UUID)
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    assert "Warning" not in capsys.readouterr().out


def test_backups_restore_last_of_an_instance_id_whose_deployment_has_no_active_instance_restores(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server restores into a deployment without an active instance, so the command does not refuse it."""
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    _arm_restore_last(
        mock_client, [_make_completed_backup()], deployment=_make_deployment(name="demo", instance_id=None)
    )

    assert _restore_last_of_instance(INSTANCE_UUID) == 0
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    assert "Warning" not in capsys.readouterr().out


def test_backups_restore_last_of_an_instance_id_of_a_deleted_deployment_is_refused(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    _arm_restore_last(
        mock_client,
        [_make_completed_backup()],
        deployment=_make_deployment(name="demo", instance_id=None, deleted_at="2026-10-01T00:00:00+00:00"),
    )

    assert _restore_last_of_instance(INSTANCE_UUID, "--yes") == 1
    mock_client.backups.create_restore.assert_not_called()
    output = capsys.readouterr().out
    assert "Deployment 'demo' was deleted" in output
    assert f"styrminctl backups list --id {DEPLOYMENT_UUID}" in output


# --- restore --last into a deployment without an active instance (#532 review) --


@pytest.mark.parametrize(
    "target_args",
    [
        pytest.param(["--target-deployment", "demo"], id="by-deployment-name"),
        pytest.param(["--target-deployment-id", DEPLOYMENT_UUID], id="by-deployment-id"),
    ],
)
def test_backups_restore_last_into_a_deployment_without_an_active_instance_restores(
    mock_client: MagicMock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    target_args: list[str],
) -> None:
    """``--last`` reads only the deployment's backup history, so it needs no active instance.

    The server restores into a deployment without one, as ``--target-instance-id`` and a bare
    backup id already do.
    """
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    without_instance = _make_deployment(name="demo", instance_id=None)
    _seed_name_lookup(mock_client, deployments=[without_instance])
    _arm_restore_last(mock_client, [_make_completed_backup()], deployment=without_instance)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", *target_args])
    assert exc.value.code == 0
    mock_client.backups.list_backups.assert_called_once_with(deployment_id=DEPLOYMENT_UUID, status="completed")
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    assert "Warning" not in capsys.readouterr().out


def test_backups_restore_last_at_another_version_into_a_deployment_without_an_active_instance_warns(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The warning does not say that Styrmin keeps a current instance the deployment does not have."""
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    _arm_restore_last(
        mock_client,
        [_make_completed_backup(application_version="1.4.1")],
        deployment=_make_deployment(name="demo", instance_id=None),
    )

    assert _restore_last() == 1
    mock_client.backups.create_restore.assert_not_called()
    output = " ".join(capsys.readouterr().out.split())
    assert "was taken of deployment 'demo', at application version 1.4.1" in output
    assert "has no active instance, and the restore does not give it one" in output
    assert "keeps the current instance" not in output
    assert "Pass --yes" in output


def test_backups_restore_last_of_an_instance_id_with_environment_is_refused(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", "--target-instance-id", INSTANCE_UUID, "--environment", "prod"])
    assert exc.value.code == 1
    mock_client.backups.list_backups.assert_not_called()
    mock_client.backups.create_restore.assert_not_called()
    assert "--environment only applies when looking up a deployment by name" in capsys.readouterr().out


def test_backups_restore_last_unknown_deployment_name_does_not_point_to_backups_list(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``--id`` hint belongs to ``backups list``; a deleted deployment cannot be restored into."""
    monkeypatch.setenv("COLUMNS", "200")
    _seed_name_lookup(mock_client, deployments=[_make_deployment(name="other")])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", "--target-deployment", "demo"])
    assert exc.value.code == 1
    mock_client.backups.create_restore.assert_not_called()
    output = capsys.readouterr().out
    assert "No deployment named 'demo'." in output
    assert "--id" not in output


# --- restore --last: the name and description of the selected backup (#39 review) --


@pytest.mark.parametrize(
    "target_args",
    [
        pytest.param(["--target-deployment-id", DEPLOYMENT_UUID], id="by-deployment-id"),
        pytest.param(["--target-instance-id", PREVIOUS_INSTANCE_UUID], id="by-instance-id"),
    ],
)
def test_backups_restore_last_shows_the_name_and_description_before_asking(
    mock_client: MagicMock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    target_args: list[str],
) -> None:
    """The operator sees the name and description of the selected backup before the question."""
    monkeypatch.setenv("COLUMNS", "250")
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: True)
    printed_before_asking: list[str] = []

    def _ask(prompt: str, **_: object) -> bool:
        printed_before_asking.extend(line.rstrip() for line in capsys.readouterr().out.splitlines())
        return False

    monkeypatch.setattr(backups_commands.Confirm, "ask", _ask)
    name = "[prod] copy before upgrade"
    _arm_restore_last(
        mock_client,
        [
            _make_completed_backup(
                instance_id=PREVIOUS_INSTANCE_UUID,
                application_version="1.4.1",
                name=name,
                description="Data copied from [/var/lib/pg]",
            )
        ],
    )

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore", "--last", *target_args])
    assert exc.value.code == 1
    mock_client.backups.create_restore.assert_not_called()
    assert printed_before_asking[:2] == [
        f"Selected the newest completed backup '{name}' (id: {BACKUP_UUID}, application version 1.4.1)",
        "  Description: Data copied from [/var/lib/pg]",
    ]
    warning = " ".join(" ".join(printed_before_asking[2:]).split())  # undo Rich's line wrapping
    assert warning.startswith(
        f"Warning: backup '{name}' (id: {BACKUP_UUID}) was taken of an earlier instance of deployment 'demo', "
        "at application version 1.4.1."
    )


def test_backups_restore_last_shows_a_dash_for_a_backup_without_a_description(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "250")
    monkeypatch.setattr(backups_commands, "_stdin_is_terminal", lambda: False)
    _arm_restore_last(mock_client, [_make_completed_backup(name="pre-upgrade")])

    assert _restore_last() == 0
    mock_client.backups.create_restore.assert_called_once_with(backup_id=BACKUP_UUID)
    lines = [line.rstrip() for line in capsys.readouterr().out.splitlines()]
    assert lines[:2] == [
        f"Selected the newest completed backup 'pre-upgrade' (id: {BACKUP_UUID}, application version {APP_VERSION})",
        f"  Description: {backups_commands.NOT_RECORDED}",
    ]


# --- list: pointing to --id for a deleted deployment (#304 review) -------


def test_backups_list_by_name_without_backups_points_to_id(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    _seed_name_lookup(mock_client, deployments=[_make_deployment(name="demo")])
    mock_client.backups.list_backups = AsyncMock(return_value=[])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "demo"])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "No backups found for deployment 'demo'" in output
    assert "--id <deployment-id>" in output


def test_backups_list_unknown_name_points_to_id(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    _seed_name_lookup(mock_client, deployments=[_make_deployment(name="other")])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "demo"])
    assert exc.value.code == 1
    mock_client.backups.list_backups.assert_not_called()
    output = capsys.readouterr().out
    assert "No deployment named 'demo'." in output
    assert "does not find a deleted deployment" in output
    assert "--id" in output


# --- names, descriptions and server messages printed literally (#39 review) --

#: Text that Rich reads as markup, as an emoji code, or as an escape when it prints a string.
LITERAL_TEXTS = [
    pytest.param("[prod] copy before upgrade", id="markup-tag"),
    pytest.param("Data copied from [/var/lib/pg]", id="closing-tag"),
    pytest.param(":warning: before the upgrade", id="emoji-code"),
    pytest.param("copied to C:\\backups\\", id="trailing-backslash"),
]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line.rstrip() for line in capsys.readouterr().out.splitlines()]


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_backups_create_prints_the_name_literally(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    created = MagicMock(id=BACKUP_UUID, status="pending")
    created.name = text
    mock_client.backups.create_backup = AsyncMock(return_value=created)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "--instance-id", INSTANCE_UUID, "--name", text, "--description", text])
    assert exc.value.code == 0
    mock_client.backups.create_backup.assert_called_once_with(instance_id=INSTANCE_UUID, name=text, description=text)
    assert f"Success: Backup '{text}' created (id: {BACKUP_UUID}, status: pending)" in _lines(capsys)


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_backups_create_wait_prints_the_failure_literally(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    created = MagicMock(id=BACKUP_UUID, status="pending")
    created.name = "backup-1"
    mock_client.backups.create_backup = AsyncMock(return_value=created)
    mock_client.backups.wait_for_backup = AsyncMock(
        return_value=MagicMock(id=BACKUP_UUID, status="failed", error_message=text)
    )

    with pytest.raises(SystemExit) as exc:
        app(["backups", "create", "--instance-id", INSTANCE_UUID, "--wait"])
    assert exc.value.code == 1
    assert f"Error: Backup failed: {text}" in _lines(capsys)


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_backups_get_prints_the_name_description_and_error_literally(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    backup = MagicMock(
        id=BACKUP_UUID, status="failed", instance_id=INSTANCE_UUID, description=text, error_message=f"Velero: {text}"
    )
    backup.name = text
    mock_client.backups.get_backup = AsyncMock(return_value=backup)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "get", BACKUP_UUID])
    assert exc.value.code == 0
    lines = _lines(capsys)
    assert f"  Name: {text}" in lines
    assert f"  Description: {text}" in lines
    assert f"  Error: Velero: {text}" in lines


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_backups_list_prints_the_name_and_description_literally(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """One name or description with brackets does not stop the list of the other backups."""
    monkeypatch.setenv("COLUMNS", "250")
    bracketed = MagicMock(
        id=BACKUP_UUID,
        status="completed",
        started_at="x",
        completed_at="y",
        size_bytes=1,
        expires_at=None,
        description=text,
    )
    bracketed.name = text
    bracketed.instance.application_version = APP_VERSION
    plain = MagicMock(
        id="11111111-2222-3333-4444-555555555555",
        status="completed",
        started_at="x",
        completed_at="y",
        size_bytes=1,
        expires_at=None,
        description="short notes",
    )
    plain.name = "backup-plain"
    plain.instance.application_version = APP_VERSION
    mock_client.backups.list_backups = AsyncMock(return_value=[bracketed, plain])

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "--instance-id", INSTANCE_UUID])
    assert exc.value.code == 0
    lines = _lines(capsys)
    row = next(line for line in lines if BACKUP_UUID in line)
    cells = [cell.strip() for cell in row.strip("│ ").split("│")]
    assert cells[1:3] == [text, text]
    assert any("backup-plain" in line and "short notes" in line for line in lines)


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_backups_update_prints_the_name_literally(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    updated = MagicMock(id=BACKUP_UUID)
    updated.name = text
    mock_client.backups.update_backup = AsyncMock(return_value=updated)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "update", BACKUP_UUID, "--name", text, "--description", text])
    assert exc.value.code == 0
    mock_client.backups.update_backup.assert_called_once_with(BACKUP_UUID, name=text, description=text)
    assert f"Success: Backup '{text}' updated (id: {BACKUP_UUID})" in _lines(capsys)


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_backups_update_prints_a_server_error_with_the_name_literally(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    message = f'A backup named "{text}" already exists for this deployment. Choose a different name.'
    mock_client.backups.update_backup = AsyncMock(side_effect=ResourceAlreadyExistsError(message, "ALREADY_EXISTS"))

    with pytest.raises(SystemExit) as exc:
        app(["backups", "update", BACKUP_UUID, "--name", text])
    assert exc.value.code == 1
    assert f"Error: {message}" in _lines(capsys)


@pytest.mark.parametrize("text", LITERAL_TEXTS)
def test_backups_restore_get_prints_the_error_literally(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    restore = MagicMock(
        id=RESTORE_UUID,
        status="failed",
        backup_id=BACKUP_UUID,
        target_namespace=NS,
        target_instance_id=None,
        started_at="2024-01-01",
        completed_at="2024-01-01",
        error_message=text,
    )
    restore.name = "restore-1"
    mock_client.backups.get_restore = AsyncMock(return_value=restore)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "restore-get", RESTORE_UUID])
    assert exc.value.code == 0
    assert f"  Error: {text}" in _lines(capsys)


# --- output fixes: hint, whole id column, existing backup id, get layout (#39 review) --

OTHER_BACKUP_UUID = "0a1b2c3d-4e5f-6789-abcd-ef0123456789"


def _list_row_backup(backup_id: str, *, name: str, description: str | None) -> MagicMock:
    """A backup as ``list_backups`` returns it, with values as wide as real ones."""
    backup = MagicMock(
        id=backup_id,
        status="completed",
        started_at="2026-11-30 10:15:42+00:00",
        completed_at="2026-11-30 10:16:02+00:00",
        size_bytes=123456789,
        expires_at="2027-02-28 10:16:02+00:00",
        description=description,
    )
    backup.name = name
    backup.instance.application_version = APP_VERSION
    return backup


def test_backups_list_keeps_the_id_whole_in_a_narrow_terminal(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The id is what get, update, delete and restore take, so it is never cut; the other columns give way."""
    monkeypatch.setenv("COLUMNS", "120")
    mock_client.backups.list_backups = AsyncMock(
        return_value=[
            _list_row_backup(BACKUP_UUID, name="before-2.0-migration", description="Taken before the migration " * 3),
            _list_row_backup(OTHER_BACKUP_UUID, name=f"styrmin-{OTHER_BACKUP_UUID}", description=None),
        ]
    )

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "--instance-id", INSTANCE_UUID])
    assert exc.value.code == 0
    lines = _lines(capsys)
    assert max(len(line) for line in lines) <= 120
    assert any(f"│ {BACKUP_UUID} │" in line for line in lines)
    assert any(f"│ {OTHER_BACKUP_UUID} │" in line for line in lines)


def test_backups_list_shrinks_the_description_column_first(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """When narrowing the description is enough to fit the table, the other columns stay whole."""
    # The table needs 237 columns: the description column gives up 17 of its 40.
    monkeypatch.setenv("COLUMNS", "220")
    description = "Taken before the schema migration of the database"
    mock_client.backups.list_backups = AsyncMock(
        return_value=[_list_row_backup(BACKUP_UUID, name="before-2.0-migration", description=description)]
    )

    with pytest.raises(SystemExit) as exc:
        app(["backups", "list", "--instance-id", INSTANCE_UUID])
    assert exc.value.code == 0
    lines = _lines(capsys)
    assert max(len(line) for line in lines) <= 220
    row = next(line for line in lines if BACKUP_UUID in line)
    cells = [cell.strip() for cell in row.strip("│ ").split("│")]
    assert cells[0] == BACKUP_UUID
    assert cells[1] == "before-2.0-migration"
    assert cells[3:] == [
        "completed",
        APP_VERSION,
        "2026-11-30 10:15:42+00:00",
        "2026-11-30 10:16:02+00:00",
        "123456789",
        "2027-02-28 10:16:02+00:00",
    ]
    # The description wraps over several lines of its column instead.
    cut_short = backups_commands._cut_short(description)
    assert cut_short not in row
    assert cells[2] and cut_short.startswith(cells[2])


@pytest.mark.parametrize(
    ("argv", "method"),
    [
        pytest.param(["create", "--instance-id", INSTANCE_UUID, "--name", "taken"], "create_backup", id="create"),
        pytest.param(["update", BACKUP_UUID, "--name", "taken"], "update_backup", id="update"),
    ],
)
def test_backups_name_taken_prints_the_id_of_the_backup_that_has_it(
    mock_client: MagicMock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    method: str,
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    message = 'A backup named "taken" already exists for this deployment. Choose a different name.'
    error = ResourceAlreadyExistsError(
        message, "ALREADY_EXISTS", {"code": "ALREADY_EXISTS", "existing_backup_id": OTHER_BACKUP_UUID}
    )
    setattr(mock_client.backups, method, AsyncMock(side_effect=error))

    with pytest.raises(SystemExit) as exc:
        app(["backups", *argv])
    assert exc.value.code == 1
    assert _lines(capsys) == [
        f"Error: {message}",
        f"Id of the backup that already has this name: {OTHER_BACKUP_UUID}",
    ]


def _get_backup_with_description(mock_client: MagicMock, description: str | None) -> None:
    backup = MagicMock(id=BACKUP_UUID, status="completed", instance_id=INSTANCE_UUID, description=description)
    backup.name = "pre-upgrade"
    backup.error_message = None
    mock_client.backups.get_backup = AsyncMock(return_value=backup)


def test_backups_get_indents_the_later_lines_of_a_description(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    _get_backup_with_description(mock_client, "Taken before the upgrade.\nData copied from [/var/lib/pg]\n\nKeep it.")

    with pytest.raises(SystemExit) as exc:
        app(["backups", "get", BACKUP_UUID])
    assert exc.value.code == 0
    lines = _lines(capsys)
    start = lines.index("  Description: Taken before the upgrade.")
    indent = " " * len("  Description: ")
    assert lines[start + 1 : start + 4] == [f"{indent}Data copied from [/var/lib/pg]", "", f"{indent}Keep it."]
    assert lines[start + 4].startswith("  Status: ")


def test_backups_get_indents_a_long_description_that_rich_wraps(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "60")
    description = " ".join(f"word{index}" for index in range(40))
    _get_backup_with_description(mock_client, description)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "get", BACKUP_UUID])
    assert exc.value.code == 0
    lines = _lines(capsys)
    start = lines.index(next(line for line in lines if line.startswith("  Description: ")))
    end = next(index for index in range(start, len(lines)) if lines[index].startswith("  Status: "))
    indent = " " * len("  Description: ")
    assert end - start > 1
    assert all(line.startswith(indent) for line in lines[start + 1 : end])
    printed = " ".join(line.removeprefix("  Description: ").strip() for line in lines[start:end])
    assert printed == description


@pytest.mark.parametrize("description", [None, ""], ids=["none", "empty"])
def test_backups_get_shows_a_dash_without_a_description(
    mock_client: MagicMock, capsys: pytest.CaptureFixture[str], description: str | None
) -> None:
    _get_backup_with_description(mock_client, description)

    with pytest.raises(SystemExit) as exc:
        app(["backups", "get", BACKUP_UUID])
    assert exc.value.code == 0
    assert f"  Description: {backups_commands.NOT_RECORDED}" in _lines(capsys)
