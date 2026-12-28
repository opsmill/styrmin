"""Shared fixtures for GraphQL ↔ DB propagation tests.

Provides the in-memory SQLite ``session``, an authenticated-as-admin
``client`` (with bearer token pre-seeded), an ``unauth_client`` for the
explicit unauth path, and ``workflow_starter_mock``. Plus the ``gql``
helper that posts an operation file by name, asserts a clean 200, and
returns the ``data`` payload.

Default-deny is on (ADR-017). Tests that hit any non-allow-listed field
must use ``client`` (authenticated as admin); tests that exercise the
unauth path use ``unauth_client``.

See specs/007-graphql-propagation-tests/contracts/propagation-test-contract.md.
"""

from __future__ import annotations

import secrets
from typing import Any
from uuid import UUID, uuid4

import pytest
from fast_depends import dependency_provider
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel.ext.asyncio.session import AsyncSession

from styrmin_backend.api.auth.agent_protocol import (
    AGENT_PROTOCOL_HEADER,
    AGENT_PROTOCOL_VERSION,
)
from styrmin_backend.db.models import (
    Backup,
    BackupStatus,
    Restore,
    RestoreStatus,
    Role,
    TaskStatus,
    User,
)
from styrmin_backend.db.models import Task as TaskModel
from styrmin_backend.db.utils import get_session
from styrmin_backend.orchestration.starter import (
    StartedRun,
    WorkflowStarter,
    get_workflow_starter,
)
from styrmin_backend.repository.deployment_reservation import (
    SQLModelDeploymentReservationRepository,
)
from styrmin_backend.server.app import app
from styrmin_backend.services.auth.bootstrap import (
    ensure_actions_service_account,
    ensure_agent_token,
)
from styrmin_backend.services.auth.password import hash_password
from styrmin_backend.services.auth.session import create_session
from styrmin_backend.services.exceptions import DeploymentBusyError
from tests.helpers.databases import create_schema
from tests.helpers.orchestration import stafett_on

from ._queries import load_query

ADMIN_PASSWORD = "test-admin-password"


@pytest.fixture(name="session")
async def session_fixture():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await create_schema(conn)
    with stafett_on(engine):
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
    await engine.dispose()


@pytest.fixture
async def admin_user(session: AsyncSession) -> User:
    """Seed an admin user with role=ADMIN. The default credentials for
    every functional GraphQL test that needs an authenticated session.
    """
    user = User(
        username="test-admin",
        password_hash=hash_password(ADMIN_PASSWORD),
        display_name="Test Admin",
        active=True,
        role=Role.ADMIN,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


@pytest.fixture
async def admin_token(session: AsyncSession, admin_user: User) -> str:
    """Mint a fresh session token for ``admin_user``.

    Returns the raw bearer string; auth-resolution downstream uses the
    sha256(token) lookup on the same row.
    """
    _row, raw_token = await create_session(session, admin_user.id)
    return raw_token


@pytest.fixture(name="unauth_client")
async def unauth_client_fixture(session: AsyncSession):
    """ASGI client that sends *no* authentication headers.

    Use this for tests that explicitly verify the unauthenticated path
    (login negotiation, RequiresAuthentication enforcement,
    ``currentUser`` returning null, introspection without auth).
    """

    async def get_session_override():
        yield session

    app.dependency_overrides[get_session] = get_session_override

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture(name="client")
async def authenticated_client_fixture(session: AsyncSession, admin_token: str):
    """Default client for functional tests — authenticated as admin via Bearer.

    Default-deny is on, so the unauthenticated client cannot exercise
    most resolvers; making the default authenticated keeps the per-test
    diff small while still routing every request through the production
    auth path.
    """

    async def get_session_override():
        yield session

    app.dependency_overrides[get_session] = get_session_override

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {admin_token}"},
    ) as client:
        yield client
    app.dependency_overrides.clear()


async def agent_request_headers(session: AsyncSession) -> dict[str, str]:
    """Provision a random agent token, as the server startup does, and return
    the headers every agent request carries (research R2, R12).

    Provisioning again replaces the previous token, as a rotation does.
    """
    token = secrets.token_urlsafe(32)
    await ensure_agent_token(session, token)
    return {
        "Authorization": f"Bearer {token}",
        AGENT_PROTOCOL_HEADER: AGENT_PROTOCOL_VERSION,
    }


@pytest.fixture
async def agent_headers(session: AsyncSession) -> dict[str, str]:
    """The headers of an agent request; see :func:`agent_request_headers`."""
    return await agent_request_headers(session)


@pytest.fixture
def agent_token(agent_headers: dict[str, str]) -> str:
    """The raw agent token of :func:`agent_headers`."""
    return agent_headers["Authorization"].removeprefix("Bearer ")


@pytest.fixture(name="agent_client")
async def agent_client_fixture(session: AsyncSession, agent_headers: dict[str, str]):
    """ASGI client authenticated as ``styrmin-agent``, for the status reports."""

    async def get_session_override():
        yield session

    app.dependency_overrides[get_session] = get_session_override

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=agent_headers
    ) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture(name="actions_client")
async def actions_client_fixture(session: AsyncSession):
    """ASGI client authenticated as ``styrmin-actions``, as ``action_api_token`` mints it."""
    user_id = await ensure_actions_service_account(session)
    _row, token = await create_session(session, user_id)

    async def get_session_override():
        yield session

    app.dependency_overrides[get_session] = get_session_override

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def end_blocking_holder_of_mocked_flows(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End the holder that blocks a deployment, as if its mocked flow had finished.

    These tests mock the workflow starter, so no workflow ever ends the task,
    backup or restore that a request creates, and the deployment stays
    reserved (agent-without-prefect research R4). Tests that send several
    requests to one deployment assume that each earlier operation has
    finished. On a conflict, this fixture moves the blocking holder to a
    terminal state, releases the reservation and retries, which is what the
    task-worker does in production when the flow ends.

    Mark a test ``deployment_busy_enforced`` to get ``DEPLOYMENT_BUSY``
    instead.
    """
    if request.node.get_closest_marker("deployment_busy_enforced"):
        return
    original = SQLModelDeploymentReservationRepository.acquire

    async def acquire(self, deployment_id, holder_kind, holder_id):  # noqa: ANN001
        try:
            await original(self, deployment_id, holder_kind, holder_id)
            return
        except DeploymentBusyError as busy:
            blocking_id = UUID(busy.holder_id)
        session = self.session
        for model, ended in (
            (TaskModel, TaskStatus.SUCCESS),
            (Backup, BackupStatus.COMPLETED),
            (Restore, RestoreStatus.COMPLETED),
        ):
            row = await session.get(model, blocking_id)
            if row is not None and row.status.value in (
                "pending",
                "running",
                "in_progress",
            ):
                row.status = ended
        await session.flush()
        await self.release_if_settled(deployment_id)
        await original(self, deployment_id, holder_kind, holder_id)

    monkeypatch.setattr(SQLModelDeploymentReservationRepository, "acquire", acquire)


@pytest.fixture
def workflow_starter_mock(mocker):
    """Replace the workflow starter dependency with a Mock(spec=WorkflowStarter).

    Mirrors the established pattern in
    ``backend/tests/unit/services/conftest.py``. Yielded mock can be used to
    assert ``start`` calls or to inspect the inputs of a workflow.
    """

    starter_mock = mocker.Mock(spec=WorkflowStarter)
    starter_mock.start.side_effect = lambda *_, **__: StartedRun(id=uuid4())

    dependency_provider.override(get_workflow_starter, lambda: starter_mock)
    yield starter_mock
    dependency_provider.clear()


async def gql(
    client: AsyncClient,
    operation: str,
    variables: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """POST a named operation and return ``data``, asserting clean success.

    Loads ``operation`` from ``operations/<operation>.graphql``, posts it with
    the given variables, asserts HTTP 200 and no GraphQL errors, and returns
    ``payload["data"]``. ``headers`` override the client's for this request,
    for example the agent's from :func:`agent_request_headers`. Tests that need the full payload (e.g. negative-path
    tests asserting on ``errors``) should call ``client.post`` directly.
    """

    response = await client.post(
        "/graphql",
        json={"query": load_query(operation), "variables": variables or {}},
        headers=headers,
    )
    assert response.status_code == 200
    payload = response.json()
    assert "errors" not in payload, payload
    return payload["data"]
