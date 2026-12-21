"""The text of ``actions.py`` is checked and stored when a driver is loaded (T053, T054).

The agent runs the actions from ``ApplicationDriverVersion.actions_source``, so it
needs no checkout of the driver (FR-020, research R10). A driver whose actions the
agent cannot run is refused before anything is stored (FR-031).
"""

from __future__ import annotations

import shutil
from pathlib import Path
from textwrap import dedent

import pytest
import yaml
from fast_depends import dependency_provider
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.db.models import ApplicationDriverVersion
from styrmin_backend.services.applications import (
    load_application_driver_from_local_directory,
)
from styrmin_backend.services.driver.loaders import get_local_driver_loader
from styrmin_backend.services.exceptions import IncompatibleDriverActionError
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from styrmin_backend.workflows.dependency import get_manager
from styrmin_backend.workflows.manager import PrefectManager

_FIXTURE_DRIVER = (
    Path(__file__).resolve().parent / "fixtures" / "local_driver_directory"
)

NEW_FORMAT_ACTIONS = dedent(
    """\
    from styrmin_backend.actions import GlobalContext, execute_commands


    async def update_password(context: GlobalContext, target_version: str) -> None:
        await execute_commands(component="server", commands=["set-password"])


    async def setup(context: GlobalContext) -> None:
        print("setup", context.instance)
    """
)

OLD_FORMAT_ACTIONS = dedent(
    """\
    from prefect import flow


    @flow
    def update_password(context, target_version):
        pass


    @flow
    def setup(context):
        pass
    """
)


@pytest.fixture
def driver_dir(tmp_path: Path) -> Path:
    dest = tmp_path / "driver"
    shutil.copytree(_FIXTURE_DRIVER, dest)
    (dest / "actions.py").write_text(NEW_FORMAT_ACTIONS)
    return dest


@pytest.fixture
async def db_session():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
    await engine.dispose()


@pytest.fixture
def prefect_manager_mock(mocker):
    manager_mock = mocker.Mock(spec=PrefectManager)

    def _get_fake_manager(catalogue=None, workflow_executor=None):  # noqa: ARG001
        return manager_mock

    dependency_provider.override(get_manager.__wrapped__, _get_fake_manager)
    yield manager_mock
    dependency_provider.clear()


def test_the_loader_returns_the_text_of_actions_py(driver_dir: Path) -> None:
    driver = get_local_driver_loader(path=str(driver_dir)).load_driver()

    assert driver.actions_source == NEW_FORMAT_ACTIONS


def test_a_driver_without_actions_has_no_actions_source(driver_dir: Path) -> None:
    spec_path = driver_dir / "driver.styrmin.yml"
    spec = yaml.safe_load(spec_path.read_text())
    spec["spec"].pop("actions")
    spec_path.write_text(yaml.safe_dump(spec))
    (driver_dir / "actions.py").write_text(OLD_FORMAT_ACTIONS)

    driver = get_local_driver_loader(path=str(driver_dir)).load_driver()

    assert driver.actions_source is None


def test_an_old_format_driver_is_refused_at_load(driver_dir: Path) -> None:
    (driver_dir / "actions.py").write_text(OLD_FORMAT_ACTIONS)

    with pytest.raises(IncompatibleDriverActionError) as info:
        get_local_driver_loader(path=str(driver_dir)).load_driver()

    assert info.value.file == "actions.py"
    assert info.value.line == 1


async def test_the_driver_version_stores_the_actions_source(
    db_session: AsyncSession,
    driver_dir: Path,
    prefect_manager_mock,  # noqa: ARG001 - keeps the @inject hop quiet
) -> None:
    uow = SqlModelUnitOfWork(session=db_session)

    loaded = await load_application_driver_from_local_directory(
        path=str(driver_dir), uow=uow
    )

    assert loaded.version.actions_source == NEW_FORMAT_ACTIONS


async def test_a_reload_fills_the_actions_source_of_a_row_stored_without_it(
    db_session: AsyncSession,
    driver_dir: Path,
    prefect_manager_mock,  # noqa: ARG001 - keeps the @inject hop quiet
) -> None:
    """A row stored before the column existed gets the text on the next load."""
    uow = SqlModelUnitOfWork(session=db_session)
    first = (
        await load_application_driver_from_local_directory(
            path=str(driver_dir), uow=uow
        )
    ).version
    first.actions_source = None
    db_session.add(first)
    await db_session.commit()

    again = (
        await load_application_driver_from_local_directory(
            path=str(driver_dir), uow=uow
        )
    ).version

    rows = (await db_session.exec(select(ApplicationDriverVersion))).all()
    assert len(rows) == 1
    assert again.id == first.id
    assert again.actions_source == NEW_FORMAT_ACTIONS
