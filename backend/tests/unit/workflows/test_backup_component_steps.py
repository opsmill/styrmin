"""Backup component steps from Velero's PodVolumeBackup objects (spec 019, research D13).

The agent's ``velero_backup`` handler records one ``backup:component:<name>``
step per component; the INTERNAL flow ``execute_backup_workflow`` queues that
operation for the backup and fails its open steps when it dies.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from loguru import logger

from styrmin_backend.agent.steps import backup_components
from styrmin_backend.agent.steps.backup_components import (
    FINISH_ATTEMPTS,
    BackupComponentSteps,
    ComponentProgress,
    PodComponents,
    component_progress,
)
from styrmin_backend.domain.models import StepEvent, StepParent
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    VeleroBackupResult,
)
from styrmin_backend.services.agent_operations.dispatch import (
    AgentOperationFailedError,
)
from styrmin_backend.workflows.templates.backup import (
    execute_backup_workflow,
)
from tests.helpers.step_api import FakeStepApi
from tests.helpers.unit_of_work import yield_unit_of_work

MODULE = "styrmin_backend.workflows.templates.backup"
NAMESPACE = "styrmin-app"
T0 = "2026-10-06T10:00:00Z"
T1 = "2026-10-06T10:00:05Z"
T2 = "2026-10-06T10:00:09Z"
T3 = "2026-10-06T10:00:20Z"
BACKUP_START = "2026-10-06T09:59:58Z"
BACKUP_END = "2026-10-06T10:00:30Z"


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _pvb(
    pod: str,
    phase: str,
    *,
    start: str | None = None,
    end: str | None = None,
    message: str | None = None,
    volume: str = "data",
) -> dict[str, Any]:
    """A PodVolumeBackup as Velero stores it."""
    status: dict[str, Any] = {"phase": phase}
    if start is not None:
        status["startTimestamp"] = start
    if end is not None:
        status["completionTimestamp"] = end
    if message is not None:
        status["message"] = message
    return {
        "metadata": {"name": f"styrmin-backup-1-{pod}-{volume}"},
        "spec": {
            "pod": {"kind": "Pod", "name": pod, "namespace": NAMESPACE},
            "volume": volume,
        },
        "status": status,
    }


def _backup(phase: str, **status: Any) -> dict[str, Any]:
    return {
        "metadata": {"name": "styrmin-backup-1"},
        "status": {
            "phase": phase,
            "startTimestamp": BACKUP_START,
            "completionTimestamp": BACKUP_END,
            **status,
        },
    }


# component_progress ---------------------------------------------------------


def test_a_component_without_items_has_not_started() -> None:
    assert component_progress([]) == ComponentProgress()


def test_a_component_whose_items_have_not_started_has_not_started() -> None:
    assert component_progress([_pvb("db-0", "New")]) == ComponentProgress()


def test_a_component_starts_at_its_earliest_item() -> None:
    progress = component_progress(
        [
            _pvb("db-0", "InProgress", start=T1),
            _pvb("db-1", "Completed", start=T0, end=T2),
        ]
    )

    assert progress == ComponentProgress(started_at=_at(T0))


def test_a_component_ends_at_its_latest_item_once_all_items_ended() -> None:
    progress = component_progress(
        [
            _pvb("db-0", "Completed", start=T1, end=T3),
            _pvb("db-1", "Completed", start=T0, end=T2),
        ]
    )

    assert progress == ComponentProgress(started_at=_at(T0), ended_at=_at(T3))


def test_a_failed_item_fails_its_component_with_veleros_message() -> None:
    progress = component_progress(
        [
            _pvb("db-0", "Completed", start=T0, end=T1),
            _pvb("db-1", "Failed", start=T0, end=T2, message="disk full"),
            _pvb("db-2", "Failed", start=T1, end=T2, volume="logs"),
        ]
    )

    assert progress == ComponentProgress(
        started_at=_at(T0),
        ended_at=_at(T2),
        error="Pod volume db-1/data: disk full; Pod volume db-2/logs: phase Failed",
    )


# BackupComponentSteps ---------------------------------------------------------


Event = tuple[Any, ...]


@pytest.fixture
def events() -> list[Event]:
    return []


@pytest.fixture
def backup_id() -> UUID:
    return uuid4()


@pytest.fixture
def api(events: list[Event], backup_id: UUID) -> FakeStepApi:
    return FakeStepApi(events, StepParent.of_backup(backup_id))


class Items:
    """The PodVolumeBackups Velero lists, changed by the test between polls."""

    def __init__(self) -> None:
        self.current: list[dict[str, Any]] = []
        self.calls = 0

    async def __call__(self) -> list[dict[str, Any]]:
        self.calls += 1
        return self.current


async def _component_of_pod(namespace: str, pod: str) -> str | None:
    assert namespace == NAMESPACE
    return {"db-0": "db", "db-1": "db", "web-0": "web"}.get(pod)


def _steps(
    reporter: FakeStepApi, components: list[str], items: Items
) -> BackupComponentSteps:
    return BackupComponentSteps(
        reporter,
        components,
        list_items=items,
        component_of_pod=_component_of_pod,
    )


async def test_component_steps_follow_the_pod_volume_backups_on_each_poll(
    api: FakeStepApi, events: list[Event], backup_id: UUID
) -> None:
    items = Items()
    steps = _steps(api, ["db", "web"], items)

    items.current = [_pvb("db-0", "New")]
    await steps.on_poll(_backup("InProgress"))
    assert events == []

    items.current = [_pvb("db-0", "InProgress", start=T0)]
    await steps.on_poll(_backup("InProgress"))
    items.current = [_pvb("db-0", "InProgress", start=T0)]
    await steps.on_poll(_backup("InProgress"))
    items.current = [
        _pvb("db-0", "Completed", start=T0, end=T2),
        _pvb("web-0", "InProgress", start=T1),
    ]
    await steps.on_poll(_backup("InProgress"))
    items.current = [
        _pvb("db-0", "Completed", start=T0, end=T2),
        _pvb("web-0", "Completed", start=T1, end=T3),
    ]
    await steps.on_poll(_backup("Completed"))
    await steps.finish(_backup("Completed"))

    # db's items ended while the backup was InProgress: it ends with web, at its own time.
    assert events == [
        ("STARTED", "backup:component:db"),
        ("STARTED", "backup:component:web"),
        ("SUCCEEDED", "backup:component:db"),
        ("SUCCEEDED", "backup:component:web"),
    ]
    started = api.record("STARTED", "backup:component:db")
    assert (started["backupId"], started["name"], started["kind"]) == (
        str(backup_id),
        "Back up db",
        "BACKUP_COMPONENT",
    )
    assert _at(started["occurredAt"]) == _at(T0)
    assert _at(api.record("SUCCEEDED", "backup:component:db")["occurredAt"]) == _at(T2)
    assert _at(api.record("STARTED", "backup:component:web")["occurredAt"]) == _at(T1)
    assert _at(api.record("SUCCEEDED", "backup:component:web")["occurredAt"]) == _at(T3)


async def test_a_component_stays_running_while_velero_can_still_create_its_items(
    api: FakeStepApi, events: list[Event]
) -> None:
    items = Items()
    steps = _steps(api, ["db"], items)

    items.current = [_pvb("db-0", "Completed", start=T0, end=T1)]
    await steps.on_poll(_backup("InProgress"))
    assert events == [("STARTED", "backup:component:db")]

    # Velero creates the PodVolumeBackup of the second pod later, and it fails.
    items.current = [
        _pvb("db-0", "Completed", start=T0, end=T1),
        _pvb("db-1", "InProgress", start=T2),
    ]
    await steps.on_poll(_backup("InProgress"))
    items.current = [
        _pvb("db-0", "Completed", start=T0, end=T1),
        _pvb("db-1", "Failed", start=T2, end=T3, message="disk full"),
    ]
    await steps.on_poll(_backup("FinalizingPartiallyFailed"))

    assert events == [
        ("STARTED", "backup:component:db"),
        ("FAILED", "backup:component:db"),
    ]
    failed = api.record("FAILED", "backup:component:db")
    assert failed["error"] == "Pod volume db-1/data: disk full"
    assert _at(failed["occurredAt"]) == _at(T3)


@pytest.mark.parametrize(
    "phase", ["WaitingForPluginOperations", "Finalizing", "Completed"]
)
async def test_a_component_ends_once_the_backup_has_left_in_progress(
    api: FakeStepApi, events: list[Event], phase: str
) -> None:
    items = Items()
    steps = _steps(api, ["db"], items)
    items.current = [_pvb("db-0", "Completed", start=T0, end=T1)]

    await steps.on_poll(_backup(phase))

    assert events == [
        ("STARTED", "backup:component:db"),
        ("SUCCEEDED", "backup:component:db"),
    ]
    assert _at(api.record("SUCCEEDED", "backup:component:db")["occurredAt"]) == _at(T1)


async def test_a_component_whose_items_ended_during_in_progress_gets_the_backups_result(
    api: FakeStepApi, events: list[Event]
) -> None:
    """When the last poll could not list the items, the backup's result ends the component."""
    items = Items()
    steps = _steps(api, ["db"], items)
    items.current = [_pvb("db-0", "Completed", start=T0, end=T1)]
    await steps.on_poll(_backup("InProgress"))

    await steps.finish(_backup("PartiallyFailed", errors=1))

    assert events == [
        ("STARTED", "backup:component:db"),
        ("FAILED", "backup:component:db"),
    ]
    failed = api.record("FAILED", "backup:component:db")
    assert failed["error"] == "Velero backup phase: PartiallyFailed (1 errors)"
    assert _at(failed["occurredAt"]) == _at(BACKUP_END)


async def test_a_failed_pod_volume_backup_fails_its_component(
    api: FakeStepApi, events: list[Event]
) -> None:
    items = Items()
    steps = _steps(api, ["db"], items)
    items.current = [_pvb("db-0", "Failed", start=T0, end=T1, message="disk full")]

    await steps.on_poll(_backup("PartiallyFailed"))
    await steps.finish(_backup("PartiallyFailed"))

    assert events == [
        ("STARTED", "backup:component:db"),
        ("FAILED", "backup:component:db"),
    ]
    failed = api.record("FAILED", "backup:component:db")
    assert failed["error"] == "Pod volume db-0/data: disk full"
    assert _at(failed["occurredAt"]) == _at(T1)


async def test_a_component_without_items_gets_the_backups_result_and_times(
    api: FakeStepApi, events: list[Event]
) -> None:
    items = Items()
    steps = _steps(api, ["config"], items)

    await steps.on_poll(_backup("Completed"))
    await steps.finish(_backup("Completed"))

    assert events == [
        ("STARTED", "backup:component:config"),
        ("SUCCEEDED", "backup:component:config"),
    ]
    started = api.record("STARTED", "backup:component:config")
    assert started["name"] == "Back up config"
    assert _at(started["occurredAt"]) == _at(BACKUP_START)
    succeeded = api.record("SUCCEEDED", "backup:component:config")
    assert _at(succeeded["occurredAt"]) == _at(BACKUP_END)


async def test_a_component_without_items_gets_the_failed_backups_error(
    api: FakeStepApi, events: list[Event]
) -> None:
    items = Items()
    steps = _steps(api, ["config"], items)
    backup = _backup("Failed", failureReason="BackupStorageLocation unavailable")

    await steps.finish(backup)

    assert events == [
        ("STARTED", "backup:component:config"),
        ("FAILED", "backup:component:config"),
    ]
    failed = api.record("FAILED", "backup:component:config")
    assert failed["error"] == "BackupStorageLocation unavailable"
    assert _at(failed["occurredAt"]) == _at(BACKUP_END)


async def test_a_component_still_running_when_the_backup_fails_gets_its_error(
    api: FakeStepApi, events: list[Event]
) -> None:
    items = Items()
    steps = _steps(api, ["db"], items)
    items.current = [_pvb("db-0", "InProgress", start=T0)]

    await steps.on_poll(_backup("Failed", failureReason="node agent gone"))
    await steps.finish(_backup("Failed", failureReason="node agent gone"))

    assert events == [
        ("STARTED", "backup:component:db"),
        ("FAILED", "backup:component:db"),
    ]
    assert _at(api.record("STARTED", "backup:component:db")["occurredAt"]) == _at(T0)
    failed = api.record("FAILED", "backup:component:db")
    assert failed["error"] == "node agent gone"
    assert _at(failed["occurredAt"]) == _at(BACKUP_END)


class FlakyStepApi(FakeStepApi):
    """Does not record the first ``failures`` writes of ``event``."""

    def __init__(
        self, events: list[Event], backup_id: UUID, event: str, failures: int
    ) -> None:
        super().__init__(events, StepParent.of_backup(backup_id))
        self.event = event
        self.failures = failures
        self.rejected = 0

    async def _send(self, event: StepEvent, **kwargs: Any) -> UUID | None:
        if event.name == self.event and self.rejected < self.failures:
            self.rejected += 1
            return None
        return await super()._send(event, **kwargs)


def _flaky_api(
    monkeypatch: pytest.MonkeyPatch,
    events: list[Event],
    backup_id: UUID,
    event: str,
    failures: int,
) -> FlakyStepApi:
    monkeypatch.setattr(backup_components, "FINISH_RETRY_DELAY_SECONDS", 0)
    return FlakyStepApi(events, backup_id, event, failures)


@pytest.mark.parametrize("event", ["STARTED", "SUCCEEDED"])
async def test_finish_sends_a_write_that_was_not_recorded_again(
    monkeypatch: pytest.MonkeyPatch, events: list[Event], backup_id: UUID, event: str
) -> None:
    api = _flaky_api(
        monkeypatch, events, backup_id, event, failures=FINISH_ATTEMPTS - 1
    )
    steps = _steps(api, ["config"], Items())

    await steps.finish(_backup("Completed"))

    assert api.rejected == FINISH_ATTEMPTS - 1
    assert events == [
        ("STARTED", "backup:component:config"),
        ("SUCCEEDED", "backup:component:config"),
    ]


async def test_finish_stops_after_its_last_attempt(
    monkeypatch: pytest.MonkeyPatch, events: list[Event], backup_id: UUID
) -> None:
    api = _flaky_api(
        monkeypatch, events, backup_id, "SUCCEEDED", failures=FINISH_ATTEMPTS + 1
    )
    steps = _steps(api, ["config"], Items())
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING", format="{message}")
    try:
        await steps.finish(_backup("Completed"))
    finally:
        logger.remove(sink)

    assert api.rejected == FINISH_ATTEMPTS
    assert events == [("STARTED", "backup:component:config")]
    assert any(
        f"components config after {FINISH_ATTEMPTS} attempts" in line
        for line in warnings
    )


async def test_listing_errors_do_not_fail_the_backup(
    api: FakeStepApi, events: list[Event]
) -> None:
    async def _forbidden() -> list[dict[str, Any]]:
        raise RuntimeError("podvolumebackups is forbidden")

    steps = BackupComponentSteps(
        api,
        ["db"],
        list_items=_forbidden,
        component_of_pod=_component_of_pod,
    )
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING", format="{message}")
    try:
        await steps.on_poll(_backup("InProgress"))
        await steps.finish(_backup("Completed"))
    finally:
        logger.remove(sink)

    assert any("podvolumebackups is forbidden" in line for line in warnings)
    # The component still ends with the backup's result.
    assert events == [
        ("STARTED", "backup:component:db"),
        ("SUCCEEDED", "backup:component:db"),
    ]


# PodComponents ----------------------------------------------------------------


def _pod(name: str, labels: dict[str, str] | None) -> SimpleNamespace:
    return SimpleNamespace(metadata=SimpleNamespace(name=name, labels=labels))


async def test_pods_are_mapped_to_components_by_their_label() -> None:
    core_api = MagicMock()
    core_api.list_namespaced_pod = AsyncMock(
        return_value=SimpleNamespace(
            items=[
                _pod("db-0", {"styrmin/component": "db"}),
                _pod("web-0", {"styrmin/component": "web", "app": "web"}),
            ]
        )
    )
    pods = PodComponents(core_api)

    assert await pods.component_of(NAMESPACE, "db-0") == "db"
    assert await pods.component_of(NAMESPACE, "web-0") == "web"
    assert await pods.component_of(NAMESPACE, "sidecar-0") is None
    assert await pods.component_of(NAMESPACE, "sidecar-0") is None

    # Listed once for the known pods, once more for the pod it had not seen.
    assert core_api.list_namespaced_pod.await_count == 2
    core_api.list_namespaced_pod.assert_awaited_with(
        namespace=NAMESPACE, label_selector="styrmin/component"
    )


# execute_backup_workflow (INTERNAL) ------------------------------------------


@asynccontextmanager
async def _internal_backup_flow(
    events: list[Event],
    *,
    operation_error: Exception | None = None,
    velero_result: VeleroBackupResult | None = None,
) -> AsyncIterator[SimpleNamespace]:
    backup = MagicMock()
    # Not the Velero name: the Velero object is named after the id (#39).
    backup.name = "nightly"
    backup.id = uuid4()
    backup.instance_id = uuid4()
    backup.component_statuses = {
        "db": {"status": "pending", "kind": "postgres"},
        "web": {"status": "pending", "kind": "disk"},
        "legacy": "not a configuration",
    }
    backup.metadata_ = {"timeout": 1800}

    uow = MagicMock()
    uow.deployments.find = AsyncMock(return_value=None)

    async def _dispatch(
        kind: AgentOperationKind, arguments: Any, **kwargs: Any
    ) -> VeleroBackupResult:
        events.append(("agent operation", kind.value))
        if operation_error is not None:
            raise operation_error
        return velero_result or VeleroBackupResult(phase="Completed")

    async def _fail_open_steps(parent: StepParent, message: str) -> None:
        events.append(("open steps failed", parent, message))

    dispatch = AsyncMock(side_effect=_dispatch)
    status = AsyncMock()
    fail_open = AsyncMock(side_effect=_fail_open_steps)
    with (
        patch(f"{MODULE}.get_run_logger", return_value=MagicMock()),
        patch(f"{MODULE}.get_unit_of_work", yield_unit_of_work(uow)),
        patch(f"{MODULE}.get_backup", AsyncMock(return_value=backup)),
        patch(f"{MODULE}.update_backup_status", status),
        patch(f"{MODULE}.run_agent_operation", dispatch),
        patch(f"{MODULE}.fail_open_steps", fail_open),
    ):
        yield SimpleNamespace(
            dispatch=dispatch,
            status=status,
            fail_open=fail_open,
            backup=backup,
            build_backup=build_backup,
        )


async def test_backup_workflow_names_the_velero_backup_after_the_id(
    events: list[Event],
) -> None:
    """The Velero object is ``styrmin-<id>``, not the backup's name (#39, ADR-073)."""
    async with _internal_backup_flow(events) as flow:
        await execute_backup_workflow.fn(
            backup_id=str(uuid4()), deployment_id=str(uuid4())
        )

    backup = flow.backup
    assert backup.name != f"styrmin-{backup.id}"
    kwargs = flow.build_backup.call_args.kwargs
    assert kwargs["name"] == f"styrmin-{backup.id}"
    assert kwargs["backup_id"] == str(backup.id)
    params = flow.dispatch.await_args.kwargs["parameters"]
    assert params["velero_backup_name"] == f"styrmin-{backup.id}"


async def test_backup_workflow_queues_a_velero_backup_for_the_backup(
    events: list[Event],
) -> None:
    backup_id = uuid4()
    deployment_id = uuid4()

    async with _internal_backup_flow(events) as flow:
        await execute_backup_workflow.fn(
            backup_id=str(backup_id), deployment_id=str(deployment_id)
        )

    call = flow.dispatch.await_args
    arguments = call.args[1]
    assert arguments.backup_id == backup_id
    assert arguments.components == ["db", "web"]
    assert arguments.timeout == 1800
    # The agent records the component steps on the backup itself.
    assert call.kwargs["parent"] == StepParent.of_backup(backup_id)
    assert call.kwargs["deployment_id"] == deployment_id
    assert events == [("agent operation", "velero_backup")]
    flow.fail_open.assert_not_awaited()


async def test_backup_workflow_fails_open_steps_when_the_operation_fails(
    events: list[Event],
) -> None:
    backup_id = uuid4()
    error = AgentOperationFailedError(
        uuid4(), AgentOperationKind.VELERO_BACKUP, "AGENT_LOST", "agent lost"
    )

    async with _internal_backup_flow(events, operation_error=error) as flow:
        with pytest.raises(RuntimeError):
            await execute_backup_workflow.fn(
                backup_id=str(backup_id), deployment_id=str(uuid4())
            )

    flow.fail_open.assert_awaited_once_with(StepParent.of_backup(backup_id), str(error))
    # The backup is still marked FAILED with the same message.
    assert flow.status.await_args.kwargs["error_message"] == str(error)


@pytest.mark.parametrize(
    ("failure_reason", "message"),
    [
        pytest.param(
            "Velero backup phase: PartiallyFailed (2 errors)",
            "Velero backup phase: PartiallyFailed (2 errors)",
            id="reason",
        ),
        # A result without a reason still gives the backup an error message.
        pytest.param(None, "Velero backup phase: PartiallyFailed", id="empty"),
    ],
)
async def test_failed_velero_backup_gives_the_backup_an_error_message(
    events: list[Event], failure_reason: str | None, message: str
) -> None:
    velero_result = VeleroBackupResult(
        phase="PartiallyFailed", failure_reason=failure_reason
    )

    async with _internal_backup_flow(events, velero_result=velero_result) as flow:
        await execute_backup_workflow.fn(
            backup_id=str(uuid4()), deployment_id=str(uuid4())
        )

    kwargs = flow.status.await_args.kwargs
    assert (kwargs["status"].name, kwargs["error_message"]) == ("FAILED", message)
