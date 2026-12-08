import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

import pytest

from styrmin_backend import config
from styrmin_backend.services.driver.exceptions import (
    DriverError,
    MissingDriverSpecificationError,
)
from styrmin_backend.services.driver.loaders import (
    DriverLoader,
    get_local_driver_loader,
)
from styrmin_backend.services.driver.models.structure.source import GitSource
from styrmin_backend.services.driver.provider import DriverProvider, LocalDriverProvider

_FIXTURE_DRIVER_WITH_ACTIONS = (
    Path(__file__).resolve().parent / "fixtures" / "local_driver_directory"
)


class _FakeGitProviderOnDisk(DriverProvider):
    """A git-sourced provider that yields an on-disk driver directory as-is.

    Mirrors the real ``GitDriverProvider``'s surface (``get_source()``,
    ``provide()``, ``get_resolved_commit_sha()``) without cloning anything,
    so a test can point a *git-typed* source at a prepared directory and
    exercise ``DriverLoader.load_driver()``'s git branch directly.
    """

    def __init__(self, driver_dir: Path) -> None:
        self.source = GitSource(
            repository="https://example.com/fake.git", branch="main", token=""
        )
        self._driver_dir = driver_dir

    def get_source(self) -> GitSource:
        return self.source

    def get_resolved_commit_sha(self) -> str | None:
        return "a" * 40

    @contextmanager
    def provide(self) -> Generator[Path, None, None]:
        yield self._driver_dir


def test_get_local_driver_loader_returns_driver_loader(tmp_path: Path) -> None:
    loader = get_local_driver_loader(path=str(tmp_path))
    assert isinstance(loader, DriverLoader)
    assert isinstance(loader.provider, LocalDriverProvider)


def test_get_local_driver_loader_provider_path(tmp_path: Path) -> None:
    loader = get_local_driver_loader(path=str(tmp_path))
    source = loader.provider.get_source()
    assert source.type == "local"
    assert source.path == str(tmp_path)


def test_local_load_reads_the_spec_file_named_by_the_server_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file names still come from ``STYRMIN_DRIVER_*`` after the move to the SDK (FR-016)."""
    example = Path(__file__).parents[5] / "driver" / "examples" / "simple-app"
    shutil.copytree(example, tmp_path / "driver")
    (tmp_path / "driver" / "driver.styrmin.yml").rename(
        tmp_path / "driver" / "custom.styrmin.yml"
    )
    monkeypatch.setattr(config.SETTINGS.driver, "spec_file", "custom.styrmin.yml")

    driver = get_local_driver_loader(path=str(tmp_path / "driver")).load_driver()

    assert driver.driver_spec.metadata.name == "simple-app"


def test_local_load_ignores_the_default_spec_file_when_the_settings_name_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    example = Path(__file__).parents[5] / "driver" / "examples" / "simple-app"
    shutil.copytree(example, tmp_path / "driver")
    monkeypatch.setattr(config.SETTINGS.driver, "spec_file", "custom.styrmin.yml")

    with pytest.raises(MissingDriverSpecificationError, match="custom.styrmin.yml"):
        get_local_driver_loader(path=str(tmp_path / "driver")).load_driver()


def test_git_load_rejects_a_driver_that_declares_actions_but_has_no_actions_py(
    tmp_path: Path,
) -> None:
    """A git-sourced driver whose spec declares actions must fail to load
    when its repository has no ``actions.py`` (#587), rather than registering
    with dangling action references. The error must name the missing file.

    The content-hash OSError that happens to catch this for *local* sources
    (``compute_driver_directory_fingerprint``) is skipped entirely for git
    sources (spec 013: git rows fingerprint by commit SHA), so today this
    load succeeds instead of raising.
    """
    driver_dir = tmp_path / "driver"
    shutil.copytree(_FIXTURE_DRIVER_WITH_ACTIONS, driver_dir)
    (driver_dir / config.SETTINGS.driver.actions_code_file).unlink()

    loader = DriverLoader(provider=_FakeGitProviderOnDisk(driver_dir))

    with pytest.raises(DriverError, match=config.SETTINGS.driver.actions_code_file):
        loader.load_driver()
