"""One step per component of a Velero backup, from its PodVolumeBackups (spec 019, research D13).

Velero backs up the whole namespace and creates one PodVolumeBackup per pod
volume while the backup is ``InProgress``. Each pod belongs to a component
through its ``styrmin/component`` label. A component's step starts at its
earliest item, ends at its latest item once all have ended and the backup has
left ``InProgress``, and fails when any item failed. A component that has not
ended when the backup ends gets the backup's result and times, or the error of
the volume check when Velero copied none of the volumes it must copy, or when
the check could not run (#560).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from kubernetes_asyncio.client import ApiException
from loguru import logger

from styrmin_backend.agent.service.kubernetes.utils import describe_api_answer
from styrmin_backend.agent.service.kubernetes.velero.client import (
    failure_message,
    pod_volume_bytes,
)
from styrmin_backend.agent.steps.reporter import StepReporter
from styrmin_backend.domain.steps import backup_component_step

#: The pod label that names the component a pod belongs to.
COMPONENT_LABEL = "styrmin/component"
_FAILED_PHASES = frozenset({"Failed", "Canceled"})
_ENDED_PHASES = _FAILED_PHASES | {"Completed"}
#: Backup phases in which Velero can still create PodVolumeBackups ("" before it sets one).
_CREATING_ITEMS_PHASES = frozenset({"", "New", "InProgress"})
#: How many times ``finish`` sends a step write that was not recorded, and the wait between.
FINISH_ATTEMPTS = 3
FINISH_RETRY_DELAY_SECONDS = 2.0
#: The most characters of the volume check's error that the USER flow passes on.
#: The Prefect Variable that carries it holds at most 5,000 bytes of JSON, and
#: UTF-8 takes at most 4 bytes for a character.
VOLUME_ERROR_MAX_LENGTH = 1000

ListItems = Callable[[], Awaitable[list[dict[str, Any]]]]
ComponentOfPod = Callable[[str, str], Awaitable[str | None]]


@dataclass(frozen=True)
class ComponentProgress:
    """How far a component's backup is; ``error`` is set when it failed."""

    started_at: datetime | None = None
    ended_at: datetime | None = None
    error: str | None = None


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _item_error(item: Mapping[str, Any]) -> str:
    spec = item.get("spec") or {}
    status = item.get("status") or {}
    volume = f"{(spec.get('pod') or {}).get('name', '')}/{spec.get('volume', '')}"
    reason = status.get("message") or f"phase {status.get('phase', '')}"
    return f"Pod volume {volume}: {reason}"


def component_progress(items: Sequence[Mapping[str, Any]]) -> ComponentProgress:
    """The progress of one component from the PodVolumeBackups of its pods."""
    statuses = [item.get("status") or {} for item in items]
    starts = [t for s in statuses if (t := _timestamp(s.get("startTimestamp")))]
    ends = [t for s in statuses if (t := _timestamp(s.get("completionTimestamp")))]
    ended = bool(items) and all(s.get("phase") in _ENDED_PHASES for s in statuses)
    started_at = min(starts or (ends if ended else []), default=None)
    if not ended:
        return ComponentProgress(started_at=started_at)
    errors = [
        _item_error(item)
        for item, status in zip(items, statuses, strict=True)
        if status.get("phase") in _FAILED_PHASES
    ]
    ended_at = max(ends, default=None) if started_at is not None else None
    return ComponentProgress(started_at, ended_at, "; ".join(errors) or None)


async def items_by_component(
    items: Sequence[dict[str, Any]], component_of_pod: ComponentOfPod
) -> dict[str, list[dict[str, Any]]]:
    """The PodVolumeBackups of each component; items of pods without a component are left out."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        pod = (item.get("spec") or {}).get("pod") or {}
        component = await component_of_pod(
            pod.get("namespace", ""), pod.get("name", "")
        )
        if component is not None:
            grouped.setdefault(component, []).append(item)
    return grouped


def missing_volume_errors(
    items: Mapping[str, Sequence[Mapping[str, Any]]],
    required_volumes: Mapping[str, Sequence[str]],
) -> dict[str, str]:
    """The error of each component of ``required_volumes`` without a completed PodVolumeBackup.

    Velero copies the volumes of a pod only when the pod is running and its
    pre-backup hooks did not fail, so such a component holds no dump (#560).
    """
    return {
        component: (
            f"Velero copied no data of component {component}: no running pod of "
            f"the component has a volume named {' or '.join(volumes)}"
        )
        for component, volumes in required_volumes.items()
        if not any(
            (item.get("status") or {}).get("phase") == "Completed"
            for item in items.get(component, [])
        )
    }


@dataclass(frozen=True)
class VolumeCheck:
    """The size of a completed backup and the components that hold no dump (#560).

    ``failure`` is why the PodVolumeBackups or the pods could not be read, with
    the full text for the flow run's log.
    """

    volume_bytes: int | None = None
    errors: dict[str, str] = field(default_factory=dict)
    failure: Exception | None = None

    @property
    def error(self) -> str | None:
        """The errors joined by "; ", cut to ``VOLUME_ERROR_MAX_LENGTH`` characters."""
        return "; ".join(self.errors.values())[:VOLUME_ERROR_MAX_LENGTH] or None


def _unchecked_error(component: str, exc: Exception) -> str:
    """The error of a component whose volume could not be checked.

    For a Kubernetes API error, the message of the API's answer without the
    HTTP headers and body that ``str(ApiException)`` adds; else the error's type.
    """
    api_error = exc if isinstance(exc, ApiException) else exc.__cause__
    if isinstance(api_error, ApiException):
        reason = describe_api_answer(api_error.status, api_error.reason, api_error.body)
    else:
        reason = type(exc.__cause__ or exc).__name__
    return (
        f"Could not check that Velero copied the volume of component {component}: "
        f"{reason}"
    )


async def check_copied_volumes(
    list_items: ListItems,
    component_of_pod: ComponentOfPod,
    required_volumes: Mapping[str, Sequence[str]],
) -> VolumeCheck:
    """Read the size of a completed backup and check the volumes of ``required_volumes``.

    When the PodVolumeBackups or the pods cannot be read, nothing shows that
    Velero copied the dumps, so every component of ``required_volumes`` fails.
    """
    volume_bytes: int | None = None
    try:
        items = await list_items()
        volume_bytes = pod_volume_bytes(items)
        grouped = (
            await items_by_component(items, component_of_pod)
            if required_volumes
            else {}
        )
    except Exception as exc:  # noqa: BLE001 - the components fail with the error instead
        errors = {c: _unchecked_error(c, exc) for c in required_volumes}
        return VolumeCheck(volume_bytes, errors, exc)
    return VolumeCheck(volume_bytes, missing_volume_errors(grouped, required_volumes))


class PodComponents:
    """The component of each pod, from its ``styrmin/component`` label.

    Lists the namespace's pods once, and again when asked about a pod it has not
    seen. A pod it has listed keeps its component after the pod is deleted.
    """

    def __init__(self, core_api: Any) -> None:
        self._core_api = core_api
        self._components: dict[tuple[str, str], str | None] = {}

    async def load(self, namespace: str) -> None:
        """Remember the component of each pod of ``namespace`` that exists now."""
        pods = await self._core_api.list_namespaced_pod(
            namespace=namespace, label_selector=COMPONENT_LABEL
        )
        for item in pods.items:
            labels = item.metadata.labels or {}
            self._components[(namespace, item.metadata.name)] = labels.get(
                COMPONENT_LABEL
            )

    async def component_of(self, namespace: str, pod: str) -> str | None:
        if (namespace, pod) not in self._components:
            await self.load(namespace)
            self._components.setdefault((namespace, pod), None)
        return self._components[(namespace, pod)]


class BackupComponentSteps:
    """Records a ``backup:component:<name>`` step for each component of one backup.

    A failure here never fails the backup: it is logged and the backup goes on.
    """

    def __init__(
        self,
        reporter: StepReporter,
        components: Sequence[str],
        *,
        list_items: ListItems,
        component_of_pod: ComponentOfPod,
    ) -> None:
        self._reporter = reporter
        self._components = list(dict.fromkeys(components))
        self._list_items = list_items
        self._component_of_pod = component_of_pod
        self._progress: dict[str, ComponentProgress] = {}
        self._started: set[str] = set()
        self._ended: set[str] = set()

    @property
    def _enabled(self) -> bool:
        return self._reporter.enabled and bool(self._components)

    async def on_poll(self, backup: dict[str, Any]) -> None:
        """``poll_backup_status`` callback: record each component's progress.

        Components end only after the backup has left ``InProgress``: until then
        Velero can still create PodVolumeBackups for them.
        """
        if not self._enabled:
            return
        phase = (backup.get("status") or {}).get("phase") or ""
        try:
            items = await items_by_component(
                await self._list_items(), self._component_of_pod
            )
            for component in self._components:
                progress = component_progress(items.get(component, []))
                if phase in _CREATING_ITEMS_PHASES:
                    progress = ComponentProgress(started_at=progress.started_at)
                self._progress[component] = progress
                await self._record(component, progress)
        except Exception as exc:  # noqa: BLE001 - a step write never fails the backup
            logger.warning("Could not record the backup's component steps: {}", exc)

    async def finish(
        self, backup: dict[str, Any], volume_errors: Mapping[str, str]
    ) -> None:
        """End each component that has not ended with the backup's result and times.

        A component in ``volume_errors`` fails with its error. A write that was not
        recorded is sent again, up to ``FINISH_ATTEMPTS`` times.
        """
        if not self._enabled:
            return
        try:
            status = backup.get("status") or {}
            now = datetime.now(UTC)
            started_at = _timestamp(status.get("startTimestamp")) or now
            ended_at = _timestamp(status.get("completionTimestamp")) or now
            error = (
                None
                if status.get("phase") == "Completed"
                else failure_message("backup", status)
            )
            pending: dict[str, ComponentProgress] = {}
            for component in self._components:
                if component in self._ended:
                    continue
                progress = self._progress.get(component, ComponentProgress())
                if progress.ended_at is None:
                    start = progress.started_at or started_at
                    progress = ComponentProgress(
                        start,
                        max(ended_at, start),
                        progress.error or volume_errors.get(component) or error,
                    )
                pending[component] = progress
            for attempt in range(FINISH_ATTEMPTS):
                if attempt:
                    await asyncio.sleep(FINISH_RETRY_DELAY_SECONDS)
                for component, progress in pending.items():
                    await self._record(component, progress)
                pending = {c: p for c, p in pending.items() if c not in self._ended}
                if not pending:
                    return
            logger.warning(
                "Could not end the backup's steps for components {} after {} attempts",
                ", ".join(pending),
                FINISH_ATTEMPTS,
            )
        except Exception as exc:  # noqa: BLE001 - a step write never fails the backup
            logger.warning("Could not end the backup's component steps: {}", exc)

    async def _record(self, component: str, progress: ComponentProgress) -> None:
        """Send what changed; a write that was not recorded is sent again on the next call."""
        if progress.started_at is None or component in self._ended:
            return
        step = backup_component_step(component)
        if component not in self._started:
            if await self._reporter.start_step(*step, at=progress.started_at) is None:
                return
            self._started.add(component)
        if progress.ended_at is None:
            return
        if progress.error is None:
            ended = await self._reporter.succeed_step(step.key, at=progress.ended_at)
        else:
            ended = await self._reporter.fail_step(
                step.key, progress.error, at=progress.ended_at
            )
        if ended is not None:
            self._ended.add(component)
