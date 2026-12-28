"""A Styrmin server on a real port, and an agent in another process that calls it.

The server part runs in the test's process, with the worker API, the GraphQL
API and the workflows of the product. The database is SQLite or PostgreSQL.
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import uvicorn
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession
from stafett import Run, Settings
from stafett.storage import SQLStorage

from styrmin_backend.db import utils as db_utils
from styrmin_backend.db.models import ApplicationInstance, Deployment
from styrmin_backend.domain.models import Step, Task, TaskStatus
from styrmin_backend.orchestration.server import AgentSessionAuth, admins_can_view
from styrmin_backend.orchestration.tasks import SERVER_QUEUE, tasks
from styrmin_backend.server.app import create_app
from styrmin_backend.services.auth.bootstrap import ensure_agent_token
from styrmin_backend.services.primitives import run_job
from styrmin_backend.services.unit_of_work import get_unit_of_work
from tests.helpers.databases import create_schema
from tests.integration.agent_operations.conftest import (  # noqa: F401 - fixture
    database_url,
)
from tests.integration.steps.conftest import (  # noqa: F401 - pytest fixtures
    Parents,
    parents,
    uow,
)
from tests.unit.counterpart_crd_fixtures import make_context

AGENT_TOKEN = "agent-token-for-tests-only"
#: Short, so that a lost agent is noticed in a few seconds.
FAST = Settings(
    lease_seconds=3,
    confirm_seconds=3,
    report_interval_seconds=0.3,
    maintenance_interval_seconds=0.3,
    poll_interval_seconds=0.1,
)
TIMEOUT_SECONDS = 30.0


async def eventually(check: Callable[[], Any], what: str) -> Any:
    """The first true result of ``check``, a coroutine function."""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while not (result := await check()):
        assert time.monotonic() < deadline, f"Timed out waiting for {what}"
        await asyncio.sleep(0.05)
    return result


@dataclass
class Styrmin:
    """The server part, and what a test asks of it."""

    url: str
    token_file: Path
    log: Path
    deployment_id: UUID
    agents: list[subprocess.Popen[bytes]] = field(default_factory=list)

    @asynccontextmanager
    async def workflows(self) -> AsyncGenerator[None]:
        """Execute workflows in this process until the block ends."""
        async with tasks.running(queues=[SERVER_QUEUE], slots=10, grace_seconds=0):
            yield

    def start_agent(self) -> subprocess.Popen[bytes]:
        env = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith("STYRMIN_")
        }
        agent = subprocess.Popen(  # noqa: S603 - fixed arguments
            [
                sys.executable,
                "-m",
                "tests.integration.orchestration.fake_agent",
                self.url,
            ],
            cwd=Path(__file__).parents[3],
            env=env
            | {
                "STYRMIN_AGENT_TOKEN_FILE": str(self.token_file),
                "STYRMIN_URL_API": self.url,
                "FAKE_AGENT_LOG": str(self.log),
            },
        )
        self.agents.append(agent)
        return agent

    def stop_agents(self) -> None:
        for agent in self.agents:
            if agent.poll() is None:
                agent.send_signal(signal.SIGKILL)
            agent.wait()

    async def run_job(
        self, *commands: str, env: list[dict[str, str]] | None = None
    ) -> Task:
        async with get_unit_of_work() as work:
            return await run_job(
                deployment_id=self.deployment_id,
                commands=list(commands),
                image="busybox",
                env=env or [],
                uow=work,
            )

    def executed(self) -> list[str]:
        """Each command that an agent started, with its task."""
        return self.log.read_text().splitlines() if self.log.exists() else []

    async def started(self, command: str, task: Task) -> None:
        async def _started() -> bool:
            return f"{command} {task.id}" in self.executed()

        await eventually(_started, f"the agent to start {command}")

    async def task(self, task_id: UUID) -> Task:
        async with get_unit_of_work() as work:
            found = await work.tasks.find(task_id)
        assert found is not None
        return found

    async def ended(self, task: Task) -> Task:
        async def _ended() -> Task | None:
            found = await self.task(task.id)
            return (
                found
                if found.status in (TaskStatus.SUCCESS, TaskStatus.FAILED)
                else None
            )

        return await eventually(_ended, f"task {task.id} to end")

    async def steps(self, task: Task) -> list[Step]:
        async with get_unit_of_work() as work:
            return list(await work.steps.list_by_task_ids([task.id]))

    async def reserved(self) -> bool:
        async with get_unit_of_work() as work:
            found = await work.deployment_reservations.get(self.deployment_id)
        return found is not None

    async def released(self) -> None:
        async def _free() -> bool:
            return not await self.reserved()

        await eventually(_free, "the deployment to be released")

    async def operations(self, task: Task) -> list[Run]:
        """The agent operations of the task's workflow."""
        run_id = (await self.task(task.id)).run_id
        assert run_id is not None
        return [child.run for child in (await tasks.get_tree(str(run_id))).children]


@pytest.fixture
async def engine(
    database_url: str,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[AsyncEngine, None]:
    engine = create_async_engine(database_url)
    async with engine.begin() as connection:
        await create_schema(connection)
    # Records the version of the tables, which the server checks when it starts.
    await SQLStorage(engine).migrate()
    monkeypatch.setattr(db_utils, "_async_engine", engine)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
async def styrmin(
    engine: AsyncEngine,
    session: AsyncSession,
    parents: Parents,  # noqa: F811 - the fixture
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[Styrmin, None]:
    """The server listens; ``workflows()`` makes it execute, ``start_agent()`` adds an agent."""
    instance = await session.get(ApplicationInstance, parents.instance_id)
    assert instance is not None
    instance.context = make_context(
        deployment_id=parents.deployment_id, namespace="ns", release_reference="rel"
    ).model_dump(mode="json")
    deployment = await session.get(Deployment, parents.deployment_id)
    assert deployment is not None
    deployment.active_application_instance_id = instance.id
    session.add_all([instance, deployment])
    await session.commit()
    await ensure_agent_token(session, AGENT_TOKEN)
    await session.close()
    token_file = tmp_path / "agent-token"
    token_file.write_text(AGENT_TOKEN)

    monkeypatch.setattr(tasks, "_server", None)
    tasks.configure(
        storage=SQLStorage(engine),
        worker_auth=AgentSessionAuth(),
        authorize=admins_can_view,
        settings=FAST,
    )
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(create_app(), lifespan="off", log_level="warning")
    )
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    running = Styrmin(
        url=f"http://127.0.0.1:{sock.getsockname()[1]}",
        token_file=token_file,
        log=tmp_path / "executed",
        deployment_id=parents.deployment_id,
    )
    try:
        yield running
    finally:
        running.stop_agents()
        server.should_exit = True
        await serving
