"""Unit tests for the create, upgrade and update remediations.

The create and upgrade remediations run the hooks that the driver version
declares (``Action`` rows) through hook resolution. Since
specs/agent-without-prefect T062 they run as agent operations whose arguments
hold the instance ids, the target version and the hook names only; the agent
runs each hook from the stored ``actions.py``. A declared action of a driver
version without a stored ``actions.py`` raises ``ActionSourceMissingError``
instead of skipping its hook (spec 029, FR-005), and an upgrade falls back to an
update only when the driver version declares no ``upgrade``/``core`` action.
"""

from typing import Literal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fast_depends import dependency_provider

from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.db.models import (
    Action,
    ApplicationDriver,
    ApplicationDriverVersion,
)
from styrmin_backend.domain.models import Instance, InstanceStatus
from styrmin_backend.domain.agent_operations import (
    CreateInstanceArguments,
    HookCall,
    UpgradeInstanceArguments,
)
from styrmin_backend.services.driver.exceptions import ActionSourceMissingError
from styrmin_backend.services.driver.models.resources.actions import HookKind
from styrmin_backend.services.reconciliation.diffs.diffs import (
    ApplicationDriverVersionChange,
    ApplicationVersionChange,
    ContextChange,
    InstanceCreation,
    InstanceUpdate,
)
from styrmin_backend.services.reconciliation.remediation import (
    InstanceCreationStrategy,
    InstanceUpdateStrategy,
    RemediationType,
)
from styrmin_backend.workflows.dependency import get_manager
from styrmin_backend.workflows.manager import PrefectManager
from styrmin_backend.workflows.models import PrefectAction
from tests.unit.services.fakes import (
    FakeApplicationDriverRepository,
    FakeApplicationRepository,
    FakeClusterRepository,
    FakeEnvironmentRepository,
    FakeHelmChartRepository,
    FakeHelmRepositoryRepository,
    FakeActionRepository,
    FakeApplicationInstanceRepository,
    FakeTaskRepository,
    FakeUnitOfWork,
)

type HookPair = tuple[HookKind, Literal["pre", "core", "post"]]

SETUP_ACTIONS: tuple[HookPair, ...] = (
    (HookKind.SETUP, "pre"),
    (HookKind.SETUP, "post"),
)
UPGRADE_ACTIONS: tuple[HookPair, ...] = (
    (HookKind.UPGRADE, "core"),
    (HookKind.UPGRADE, "pre"),
    (HookKind.UPGRADE, "post"),
)
LOCAL_PATH = "/srv/drivers/simple-app"
CONTENT_HASH = "0a7d3f1" + "e" * 57
COMMIT_SHA = "9b1e2c4" + "f" * 33


def declare_actions(
    uow: FakeUnitOfWork,
    driver_version: ApplicationDriverVersion,
    *pairs: HookPair,
) -> None:
    """Store one declared action of ``driver_version`` for each hook and mode, as a load does."""
    for hook, mode in pairs:
        uow.actions.models.append(
            Action(
                name=f"{hook.value}-{mode}",
                description=f"The {hook.value} {mode} action",
                location=f"actions.py::{hook.value}_{mode}",
                hook=hook.value,
                mode=mode,
                application_driver_version_id=driver_version.id,
            )
        )


def hook_call(hook: HookKind, mode: str) -> HookCall:
    """The hook call of the action ``declare_actions`` stores for ``hook`` and ``mode``."""
    return HookCall(action_name=f"{hook.value}-{mode}", function=f"{hook.value}_{mode}")


def built_in_flow_lookups(prefect_manager_mock) -> list[PrefectAction]:
    """Return the built-in flows the remediation looked up, in order."""
    return [
        call.kwargs["action"]
        for call in prefect_manager_mock.get_action_deployment_id.await_args_list
    ]


# ---- Fixtures ----


@pytest.fixture
def prefect_manager_mock(mocker):
    manager_mock = mocker.Mock(spec=PrefectManager)

    def get_fake_manager(catalogue=None, workflow_executor=None) -> PrefectManager:
        return manager_mock

    dependency_provider.override(get_manager.__wrapped__, get_fake_manager)
    yield manager_mock
    dependency_provider.clear()


@pytest.fixture
def app_driver():
    return ApplicationDriver(name="test_app")


@pytest.fixture
def driver_version(app_driver):
    return ApplicationDriverVersion(
        version="1.0.0",
        application_supported_versions=">=1.0.0",
        helm_chart_id=uuid4(),
        source_repository="https://github.com/test/repo",
        source_branch="main",
        application_driver_id=app_driver.id,
        actions_source="async def upgrade_core(context, target_version):\n    pass\n",
    )


@pytest.fixture
def uow(app_driver, driver_version):
    app_driver_repo = FakeApplicationDriverRepository(models=[app_driver])
    app_driver_version_repo = FakeApplicationRepository(models=[driver_version])
    return FakeUnitOfWork(
        clusters=FakeClusterRepository(),
        environments=FakeEnvironmentRepository(),
        helm_repositories=FakeHelmRepositoryRepository(),
        helm_charts=FakeHelmChartRepository(),
        application_driver_versions=app_driver_version_repo,
        instances=FakeApplicationInstanceRepository(),
        actions=FakeActionRepository(),
        tasks=FakeTaskRepository(),
        application_drivers=app_driver_repo,
    )


@pytest.fixture
def instance(mocker, driver_version):
    context = mocker.Mock(spec=GlobalContext)
    return Instance(
        id=uuid4(),
        name="test-instance",
        application_version="2.0.0",
        status=InstanceStatus.PENDING,
        deployment_id=uuid4(),
        application_driver_version_id=driver_version.id,
        context=context,
    )


# ---- Tests ----


async def test_upgrade_with_version_change_and_core_hook(
    uow, instance, driver_version, prefect_manager_mock
):
    """A version change to a driver version with an upgrade core hook is an UPGRADE_INSTANCE.

    Its arguments hold the ids, the target version and the hook names only
    (critique E2), and no Prefect flow is looked up.
    """
    declare_actions(uow, driver_version, *UPGRADE_ACTIONS)
    prefect_manager_mock.get_user_action_deployment_id = AsyncMock()
    prefect_manager_mock.get_action_deployment_id = AsyncMock()
    previous_id = uuid4()

    diff = InstanceUpdate(
        instance=instance,
        diffs=[ApplicationVersionChange.create("1.0.0", "2.0.0")],
        previous_instance_id=previous_id,
    )

    strategy = InstanceUpdateStrategy(uow=uow)
    remediation = await strategy.execute(diff)

    assert remediation is not None
    assert remediation.type == RemediationType.UPGRADE_INSTANCE
    assert remediation.flow_id is None
    assert remediation.arguments == UpgradeInstanceArguments(
        instance_id=instance.id,
        previous_instance_id=previous_id,
        target_version="2.0.0",
        prehook=hook_call(HookKind.UPGRADE, "pre"),
        corehook=hook_call(HookKind.UPGRADE, "core"),
        posthook=hook_call(HookKind.UPGRADE, "post"),
    )
    prefect_manager_mock.get_user_action_deployment_id.assert_not_called()
    prefect_manager_mock.get_action_deployment_id.assert_not_called()


async def test_create_runs_the_declared_setup_hooks_on_the_agent(
    uow, instance, driver_version, prefect_manager_mock
):
    declare_actions(uow, driver_version, *SETUP_ACTIONS)
    prefect_manager_mock.get_user_action_deployment_id = AsyncMock()
    prefect_manager_mock.get_action_deployment_id = AsyncMock()

    remediation = await InstanceCreationStrategy(uow=uow).execute(
        InstanceCreation(instance=instance)
    )

    assert remediation is not None
    assert remediation.type == RemediationType.CREATE_INSTANCE
    assert remediation.arguments == CreateInstanceArguments(
        instance_id=instance.id,
        prehook=hook_call(HookKind.SETUP, "pre"),
        posthook=hook_call(HookKind.SETUP, "post"),
        internal=False,
    )
    prefect_manager_mock.get_user_action_deployment_id.assert_not_called()
    prefect_manager_mock.get_action_deployment_id.assert_not_called()


@pytest.mark.parametrize(
    "declared",
    [
        (),
        SETUP_ACTIONS,
        ((HookKind.UPGRADE, "pre"), (HookKind.UPGRADE, "post")),
    ],
    ids=["no-action", "setup-actions-only", "upgrade-pre-post-without-core"],
)
async def test_upgrade_falls_back_to_update_when_no_upgrade_core_action_is_declared(
    uow,
    instance,
    driver_version,
    prefect_manager_mock,
    declared: tuple[HookPair, ...],
):
    """A version change to a driver version that declares no ``upgrade``/``core`` action runs as an update.

    No upgrade action runs, also when the driver version declares
    ``upgrade``/``pre`` or ``upgrade``/``post`` (research R-012), and also
    when a flow would be found for every hook: what the driver version
    declares decides, not what is registered.
    """
    declare_actions(uow, driver_version, *declared)
    update_flow_id = uuid4()
    update_helm_flow_id = uuid4()

    async def fake_get_action(action):
        if action == PrefectAction.UPDATE_INSTANCE:
            return update_flow_id
        if action == PrefectAction.UPDATE_HELM_RELEASE:
            return update_helm_flow_id
        if action == PrefectAction.APPLY_UTILITY_RESOURCES:
            return uuid4()
        return None

    prefect_manager_mock.get_user_action_deployment_id = AsyncMock(return_value=uuid4())
    prefect_manager_mock.get_action_deployment_id = AsyncMock(
        side_effect=fake_get_action
    )

    diff = InstanceUpdate(
        instance=instance,
        diffs=[ApplicationVersionChange.create("1.0.0", "2.0.0")],
    )

    strategy = InstanceUpdateStrategy(uow=uow)
    remediation = await strategy.execute(diff)

    assert remediation is not None
    assert remediation.type == RemediationType.UPDATE_INSTANCE
    assert remediation.flow_id == update_flow_id
    assert "upgrade_hook" not in remediation.parameters


async def test_update_with_context_change_only(uow, instance, prefect_manager_mock):
    """When only a ContextChange is present (no version change),
    the strategy should return UPDATE_INSTANCE without looking up upgrade hooks."""
    update_flow_id = uuid4()
    update_helm_flow_id = uuid4()

    async def fake_get_action(action):
        if action == PrefectAction.UPDATE_INSTANCE:
            return update_flow_id
        if action == PrefectAction.UPDATE_HELM_RELEASE:
            return update_helm_flow_id
        if action == PrefectAction.APPLY_UTILITY_RESOURCES:
            return uuid4()
        return None

    prefect_manager_mock.get_action_deployment_id = AsyncMock(
        side_effect=fake_get_action
    )
    # Should NOT be called since there's no version change
    prefect_manager_mock.get_user_action_deployment_id = AsyncMock()

    diff = InstanceUpdate(
        instance=instance,
        diffs=[ContextChange.create({"old": "config"}, {"new": "config"})],
    )

    strategy = InstanceUpdateStrategy(uow=uow)
    remediation = await strategy.execute(diff)

    assert remediation is not None
    assert remediation.type == RemediationType.UPDATE_INSTANCE
    assert remediation.flow_id == update_flow_id
    prefect_manager_mock.get_user_action_deployment_id.assert_not_called()


async def test_upgrade_without_pre_post_hooks(
    uow, instance, driver_version, prefect_manager_mock
):
    """With an upgrade core hook and no pre or post hook, those are None in the arguments."""
    declare_actions(uow, driver_version, (HookKind.UPGRADE, "core"))

    diff = InstanceUpdate(
        instance=instance,
        diffs=[ApplicationVersionChange.create("1.0.0", "2.0.0")],
        previous_instance_id=uuid4(),
    )

    strategy = InstanceUpdateStrategy(uow=uow)
    remediation = await strategy.execute(diff)

    assert remediation is not None
    assert isinstance(remediation.arguments, UpgradeInstanceArguments)
    assert remediation.arguments.prehook is None
    assert remediation.arguments.posthook is None
    assert remediation.arguments.corehook == hook_call(HookKind.UPGRADE, "core")


async def test_update_with_driver_version_change(uow, instance, prefect_manager_mock):
    """An ApplicationDriverVersionChange without ApplicationVersionChange
    should produce a regular UPDATE_INSTANCE remediation."""
    update_flow_id = uuid4()
    update_helm_flow_id = uuid4()

    async def fake_get_action(action):
        if action == PrefectAction.UPDATE_INSTANCE:
            return update_flow_id
        if action == PrefectAction.UPDATE_HELM_RELEASE:
            return update_helm_flow_id
        if action == PrefectAction.APPLY_UTILITY_RESOURCES:
            return uuid4()
        return None

    prefect_manager_mock.get_action_deployment_id = AsyncMock(
        side_effect=fake_get_action
    )
    prefect_manager_mock.get_user_action_deployment_id = AsyncMock()

    diff = InstanceUpdate(
        instance=instance,
        diffs=[ApplicationDriverVersionChange.create(uuid4(), uuid4())],
    )

    strategy = InstanceUpdateStrategy(uow=uow)
    remediation = await strategy.execute(diff)

    assert remediation is not None
    assert remediation.type == RemediationType.UPDATE_INSTANCE
    prefect_manager_mock.get_user_action_deployment_id.assert_not_called()


# ---- Declared actions without a stored actions.py (spec 029, FR-005) ----


async def test_create_raises_when_a_declared_setup_action_has_no_stored_source(
    uow, instance, driver_version, prefect_manager_mock
):
    """A create whose ``setup``/``pre`` action cannot run raises instead of skipping the hook.

    The error names the hook step that cannot run, and its message tells the
    user to load the driver again.
    """
    driver_version.source_type = "local"
    driver_version.source_path = LOCAL_PATH
    driver_version.content_hash = CONTENT_HASH
    driver_version.actions_source = None
    declare_actions(uow, driver_version, *SETUP_ACTIONS)

    with pytest.raises(ActionSourceMissingError) as exc_info:
        await InstanceCreationStrategy(uow=uow).execute(
            InstanceCreation(instance=instance)
        )

    error = exc_info.value
    assert (error.hook, error.mode) == (HookKind.SETUP, "pre")
    message = str(error)
    for part in (
        "test_app",
        "1.0.0@0a7d3f1",
        "setup-pre",
        "setup hook",
        "mode pre",
        "Load the driver again",
        f"styrminctl drivers load-local-version {LOCAL_PATH}",
        "request the change again",
    ):
        assert part in message, part


async def test_upgrade_raises_and_does_not_fall_back_when_the_core_action_has_no_stored_source(
    uow, instance, driver_version, prefect_manager_mock
):
    """An upgrade whose ``upgrade``/``core`` action cannot run raises; it does not run as an update."""
    driver_version.source_commit_sha = COMMIT_SHA
    driver_version.actions_source = None
    declare_actions(uow, driver_version, *UPGRADE_ACTIONS)
    prefect_manager_mock.get_action_deployment_id = AsyncMock(return_value=uuid4())

    with pytest.raises(ActionSourceMissingError) as exc_info:
        await InstanceUpdateStrategy(uow=uow).execute(
            InstanceUpdate(
                instance=instance,
                diffs=[ApplicationVersionChange.create("1.0.0", "2.0.0")],
                previous_instance_id=uuid4(),
            )
        )

    error = exc_info.value
    assert (error.hook, error.mode) == (HookKind.UPGRADE, "core")
    message = str(error)
    for part in (
        "test_app",
        "1.0.0@9b1e2c4",
        "upgrade-core",
        "upgrade hook",
        "mode core",
        "Load the driver again",
        "styrminctl drivers load-version https://github.com/test/repo main",
    ):
        assert part in message, part
    assert PrefectAction.UPDATE_INSTANCE not in built_in_flow_lookups(
        prefect_manager_mock
    )


# ---------------------------------------------------------------------------
# Remediation.apply (specs/agent-without-prefect T045)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_apply_update_queues_an_agent_operation_with_the_instance_id_only(
    instance, monkeypatch
):
    """Critique E2: the operation carries the instance id, never its context."""
    from prefect.states import StateType

    from styrmin_backend.domain.agent_operations import (
        AgentOperationKind,
        UpdateInstanceArguments,
    )
    from styrmin_backend.domain.models import StepParent
    from styrmin_backend.services.reconciliation import remediation as module
    from styrmin_backend.services.reconciliation.remediation import Remediation

    queue = AsyncMock()
    flow = AsyncMock()
    monkeypatch.setattr(module, "run_agent_operation", queue)
    monkeypatch.setattr(module, "run_deployment_or_fail", flow)
    task_id = uuid4()
    remediation = Remediation(
        type=RemediationType.UPDATE_INSTANCE,
        instance=instance,
        flow_id=uuid4(),
        parameters={"instance": instance},
    )

    state = await remediation.apply(api_token="action-token", task_id=task_id)

    queue.assert_awaited_once_with(
        AgentOperationKind.UPDATE_INSTANCE,
        UpdateInstanceArguments(instance_id=instance.id),
        parent=StepParent.of_task(task_id),
        deployment_id=instance.deployment_id,
    )
    flow.assert_not_awaited()
    assert state is not None and state.type == StateType.COMPLETED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("remediation_type", "kind", "arguments"),
    [
        (
            RemediationType.CREATE_INSTANCE,
            "create_instance",
            lambda instance: CreateInstanceArguments(
                instance_id=instance.id,
                prehook=HookCall(action_name="pre", function="pre_setup"),
                internal=True,
            ),
        ),
        (
            RemediationType.UPGRADE_INSTANCE,
            "upgrade_instance",
            lambda instance: UpgradeInstanceArguments(
                instance_id=instance.id,
                previous_instance_id=uuid4(),
                target_version="2.0.0",
                corehook=HookCall(action_name="upgrade", function="upgrade"),
            ),
        ),
    ],
    ids=["create_instance", "upgrade_instance"],
)
async def test_apply_create_and_upgrade_queue_an_agent_operation(
    instance, monkeypatch, remediation_type, kind, arguments
):
    """T062: create and upgrade run on the agent, with ids and hook names only (critique E2)."""
    from prefect.states import StateType

    from styrmin_backend.domain.agent_operations import AgentOperationKind
    from styrmin_backend.domain.models import StepParent
    from styrmin_backend.services.reconciliation import remediation as module
    from styrmin_backend.services.reconciliation.remediation import Remediation

    queue = AsyncMock()
    flow = AsyncMock()
    monkeypatch.setattr(module, "run_agent_operation", queue)
    monkeypatch.setattr(module, "run_deployment_or_fail", flow)
    task_id = uuid4()
    expected = arguments(instance)
    remediation = Remediation(
        type=remediation_type, instance=instance, arguments=expected
    )

    state = await remediation.apply(api_token="action-token", task_id=task_id)

    queue.assert_awaited_once_with(
        AgentOperationKind(kind),
        expected,
        parent=StepParent.of_task(task_id),
        deployment_id=instance.deployment_id,
    )
    flow.assert_not_awaited()
    assert state is not None and state.type == StateType.COMPLETED
