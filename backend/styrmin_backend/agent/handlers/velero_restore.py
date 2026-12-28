"""Handler of ``velero_restore``: replace a deployment's namespace with a Velero restore.

The arguments hold the restore's id, names and namespaces only (critique E2);
the handler fetches the Velero Restore body, and for a cross-target restore the
counterpart's ``StyrminDeployment`` body, with ``agentOperationInput`` under its
lease. The Restore carries the label ``styrmin.io/restore-id``, by which a
resumed run finds it (ADR-073).

Each stage is its own method, so a resumed run can start at any of them:

- ``delete_namespace``: checkpoint ``namespace_delete_requested``, then delete;
- ``wait_namespace_gone``: wait, then checkpoint ``namespace_deleted``;
- ``create_restore``: checkpoint ``restore_create_requested``, create, then
  checkpoint ``restore_created``;
- ``monitor``: wait for a terminal phase, then checkpoint ``restore_terminal``;
- ``finalize``: checkpoint ``finalize_requested``, run the recovery and the
  service alias step, then checkpoint ``finalized``;
- ``report_failure``: mark the ``StyrminDeployment`` failed after a restore
  Velero did not complete;
- ``collect_result``: the operation's result.

The checkpoints follow ``contracts/operation-kinds.md``: each one is recorded
before the work it names, and the following one after the work is confirmed.
The result is the operation's result, which ``execute_restore`` reads.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kubernetes_asyncio import client as k8s_client
from kubernetes_asyncio.client import ApiClient, ApiException

from styrmin_backend import config
from styrmin_backend.agent.handlers import velero_common
from styrmin_backend.agent.handlers.update_instance import agent_services_reader
from styrmin_backend.agent.runtime.context import OperationContext
from styrmin_backend.agent.runtime.worker import register_handler
from styrmin_backend.agent.service.kubernetes.utils import describe_api_answer
from styrmin_backend.agent.service.kubernetes.velero.client import (
    VeleroClient,
    failure_message,
)
from styrmin_backend.agent.steps.reporter import format_exception
from styrmin_backend.agent.tasks.service_aliases import apply_service_aliases_step
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.domain import steps
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    VeleroRestoreArguments,
    VeleroRestoreCheckpoint,
    VeleroRestoreObservation,
    VeleroRestoreResult,
)
from styrmin_backend.operator import restore_recovery
from styrmin_backend.services.exceptions import VeleroInputMissingError

logger = logging.getLogger(__name__)

STAGE_DELETE_NAMESPACE = "delete_namespace"
STAGE_WAIT_NAMESPACE_GONE = "wait_namespace_gone"
STAGE_CREATE_RESTORE = "create_restore"
STAGE_MONITOR = "monitor"
STAGE_FINALIZE = "finalize"
STAGE_REPORT_FAILURE = "report_failure"
STAGE_COLLECT_RESULT = "collect_result"
#: The stages of ``velero_restore``, in order. A run takes either ``finalize``
#: or ``report_failure``, by the phase Velero reports.
STAGES = (
    STAGE_DELETE_NAMESPACE,
    STAGE_WAIT_NAMESPACE_GONE,
    STAGE_CREATE_RESTORE,
    STAGE_MONITOR,
    STAGE_FINALIZE,
    STAGE_REPORT_FAILURE,
    STAGE_COLLECT_RESULT,
)

#: How long the handler waits for the old namespace to be gone. Heavy
#: deployments (the Infrahub stack: Neo4j alone has a 3600 s grace period, plus
#: several StatefulSets and volumes) can take more than 5 minutes.
NAMESPACE_DELETE_TIMEOUT_SECONDS = 600

#: The repair that the restore's error names when the alias step failed (#530).
SERVICE_ALIASES_REPAIR = (
    "To write the aliases, change the configuration or the parameters of the "
    "deployment, or upgrade it."
)


def service_aliases_error(exc: Exception) -> str:
    """The restore's error when the alias step of a cross-target restore failed (#530).

    Names the step, the cause in short and the repair. For a Kubernetes API
    error, the cause is the message of the API's answer without its headers
    and body. The step itself records the full error.
    """
    if isinstance(exc, ApiException):
        cause = describe_api_answer(exc.status, exc.reason, exc.body)
    else:
        cause = format_exception(exc)
    cause = cause.rstrip().removesuffix(".")
    return f"{steps.SERVICE_ALIASES.name}: {cause}. {SERVICE_ALIASES_REPAIR}"


class VeleroRestoreRun:
    """One run of a ``velero_restore`` operation, one method per stage."""

    def __init__(
        self,
        context: OperationContext,
        arguments: VeleroRestoreArguments,
        api_client: ApiClient,
    ) -> None:
        self.context = context
        self.arguments = arguments
        self.api_client = api_client
        self.velero = VeleroClient(api_client=api_client)
        self.core_v1 = k8s_client.CoreV1Api(api_client)
        self.body: dict[str, Any] | None = None
        self.counterpart_body: dict[str, Any] | None = None
        self.counterpart_context: GlobalContext | None = None
        self.restore: dict[str, Any] | None = None
        self.recovered = False
        self.recovery_error: str | None = None
        self.aliases_error: str | None = None
        self._namespace_step_open = False
        self._velero_step_open = False

    @property
    def _restore_id(self) -> str:
        return str(self.arguments.restore_id)

    @property
    def crd_name(self) -> str:
        """The name of the ``StyrminDeployment`` that Velero recreates.

        Velero's ``namespaceMapping`` keeps object names, so a cross-target
        restore recreates the source's name in the target namespace.
        """
        return self.arguments.restored_crd_name or self.arguments.target_namespace

    @property
    def failure_crd_names(self) -> list[str]:
        """Every ``StyrminDeployment`` the failure path marks: the restored one and the counterpart."""
        names = [self.crd_name]
        if self.counterpart_body is not None:
            counterpart = (self.counterpart_body.get("metadata") or {}).get("name")
            if counterpart and counterpart != self.crd_name:
                names.append(counterpart)
        return names

    async def checkpoint(self, checkpoint: VeleroRestoreCheckpoint) -> None:
        await self.context.checkpoint(checkpoint.value)

    async def load_input(self) -> None:
        """Fetch the bodies and read the counterpart's context before anything changes."""
        fetched = await self.context.operation_input()
        if fetched.velero_body is None:
            raise VeleroInputMissingError(
                f"agentOperationInput returned no Velero Restore body for operation "
                f"{self.context.operation_id}"
            )
        self.body = fetched.velero_body
        self.counterpart_body = fetched.counterpart_crd_body
        if self.counterpart_body is not None:
            # Read before the namespace is deleted, so a malformed body fails the
            # restore before the handler changes anything in the cluster.
            self.counterpart_context = GlobalContext.model_validate(
                self.counterpart_body["spec"]["context"]
            )

    async def observe(self) -> VeleroRestoreObservation:
        """What a repeated operation observes in the cluster (research R5).

        - The target namespace: whether it exists, and whether it is being
          deleted (``metadata.deletionTimestamp`` set, or phase ``Terminating``).
        - The Velero Restore found by its ``styrmin.io/restore-id`` label and
          stored name, and its phase.
        - The status phase of the restored ``StyrminDeployment``, when the
          namespace holds one.
        """
        target = self.arguments.target_namespace
        namespace_present = True
        namespace_terminating = False
        try:
            namespace = await self.core_v1.read_namespace(name=target)
        except ApiException as exc:
            if exc.status != 404:
                raise
            namespace_present = False
        else:
            metadata = getattr(namespace, "metadata", None)
            status = getattr(namespace, "status", None)
            namespace_terminating = (
                getattr(metadata, "deletion_timestamp", None) is not None
                or getattr(status, "phase", None) == "Terminating"
            )
        found = await self.velero.find_restore(
            self._restore_id,
            self.arguments.velero_namespace,
            name=self.arguments.velero_restore_name,
        )
        deployment_phase = (
            await restore_recovery.read_status_phase(
                self.api_client, target, self.crd_name
            )
            if namespace_present
            else None
        )
        return VeleroRestoreObservation(
            namespace_present=namespace_present,
            namespace_terminating=namespace_terminating,
            restore_present=found is not None,
            restore_phase=(
                None if found is None else (found.get("status") or {}).get("phase")
            ),
            styrmin_deployment_phase=deployment_phase,
        )

    # -- namespace --------------------------------------------------------------

    async def _open_namespace_step(self) -> None:
        if not self._namespace_step_open:
            await self.context.reporter.start_step(*steps.RESTORE_NAMESPACE)
            self._namespace_step_open = True

    async def _fail_namespace_step(self, exc: Exception) -> None:
        await self.context.reporter.fail_step(
            steps.RESTORE_NAMESPACE.key, format_exception(exc)
        )

    async def delete_namespace(self) -> None:
        """Delete the target namespace, so the restore starts from a clean state."""
        target = self.arguments.target_namespace
        await self._open_namespace_step()
        await self.checkpoint(VeleroRestoreCheckpoint.NAMESPACE_DELETE_REQUESTED)
        try:
            await self.core_v1.delete_namespace(name=target)
            logger.info("Requested deletion of namespace %s", target)
        except ApiException as exc:
            if exc.status != 404:
                await self._fail_namespace_step(exc)
                raise
            logger.info("Namespace %s does not exist, skipping deletion", target)

    async def wait_namespace_gone(self) -> None:
        """Wait until the target namespace is gone."""
        target = self.arguments.target_namespace
        await self._open_namespace_step()
        interval = config.SETTINGS.agent.poll_retry_delay_seconds
        elapsed = 0
        try:
            while True:
                try:
                    await self.core_v1.read_namespace(name=target)
                except ApiException as exc:
                    if exc.status == 404:
                        break
                    raise
                if elapsed >= NAMESPACE_DELETE_TIMEOUT_SECONDS:
                    raise TimeoutError(
                        f"Namespace {target} was not deleted within "
                        f"{NAMESPACE_DELETE_TIMEOUT_SECONDS}s"
                    )
                await asyncio.sleep(interval)
                elapsed += interval
        except Exception as exc:
            await self._fail_namespace_step(exc)
            raise
        logger.info("Namespace %s deleted", target)
        await self.checkpoint(VeleroRestoreCheckpoint.NAMESPACE_DELETED)
        await self.context.reporter.succeed_step(steps.RESTORE_NAMESPACE.key)

    # -- Velero restore ---------------------------------------------------------

    async def _open_velero_step(self) -> None:
        if not self._velero_step_open:
            await self.context.reporter.start_step(*steps.RESTORE_VELERO)
            self._velero_step_open = True

    async def create_restore(self) -> None:
        """Create the Velero Restore from the body the server built."""
        assert self.body is not None
        await self._open_velero_step()
        await self.checkpoint(VeleroRestoreCheckpoint.RESTORE_CREATE_REQUESTED)
        try:
            await self.velero.create_restore_from_dict(self.body)
        except Exception as exc:
            await self.context.reporter.fail_step(
                steps.RESTORE_VELERO.key, format_exception(exc)
            )
            raise
        await self.checkpoint(VeleroRestoreCheckpoint.RESTORE_CREATED)
        logger.info(
            "Created Velero Restore %s in namespace %s",
            self.arguments.velero_restore_name,
            self.arguments.velero_namespace,
        )

    async def monitor(self) -> dict[str, Any]:
        """Follow the Restore to a terminal phase and end the Velero step."""
        await self._open_velero_step()
        try:
            restore = await self.velero.poll_restore_status(
                name=self.arguments.velero_restore_name,
                namespace=self.arguments.velero_namespace,
                timeout=self.arguments.timeout,
                interval=config.SETTINGS.agent.poll_retry_delay_seconds,
            )
        except Exception as exc:
            await self.context.reporter.fail_step(
                steps.RESTORE_VELERO.key, format_exception(exc)
            )
            raise
        await self.checkpoint(VeleroRestoreCheckpoint.RESTORE_TERMINAL)
        status = restore.get("status") or {}
        if status.get("phase") == "Completed":
            await self.context.reporter.succeed_step(steps.RESTORE_VELERO.key)
        else:
            await self.context.reporter.fail_step(
                steps.RESTORE_VELERO.key, failure_message("restore", status)
            )
        self.restore = restore
        return restore

    async def _read_restore(self) -> dict[str, Any]:
        if self.restore is None:
            self.restore = await self.velero.get_restore(
                self.arguments.velero_restore_name, self.arguments.velero_namespace
            )
        return self.restore

    def _phase(self) -> str:
        return ((self.restore or {}).get("status") or {}).get("phase", "")

    # -- after Velero -----------------------------------------------------------

    async def finalize(self) -> None:
        """Hand the restored ``StyrminDeployment`` back to the operator, then write the aliases.

        Velero restored the custom resource without status. The recovery marks
        it restoring, removes kopf's state and re-applies the prerequisites and
        utility resources (``operator/restore_recovery.py``). A cross-target
        restore then writes the counterpart's service aliases (#530).
        """
        target = self.arguments.target_namespace
        await self.checkpoint(VeleroRestoreCheckpoint.FINALIZE_REQUESTED)
        reporter = self.context.reporter
        await reporter.start_step(*steps.RESTORE_RECOVERY)
        try:
            await restore_recovery.mark_restoring(
                self.api_client, target, self.crd_name
            )
            if self.counterpart_body is None:
                await restore_recovery.reapply_and_finalize(
                    self.api_client, target, self.crd_name
                )
            else:
                await restore_recovery.reapply_with_counterpart_identity(
                    self.api_client, target, self.crd_name, self.counterpart_body
                )
        except Exception as exc:  # noqa: BLE001 - the result carries the error
            error = self.context.redact(f"Restore reapply failed: {exc}")
            logger.error(error)
            await reporter.fail_step(steps.RESTORE_RECOVERY.key, error)
            for name in self.failure_crd_names:
                await restore_recovery.mark_failed(self.api_client, target, name, error)
            self.recovery_error = error
            return
        await reporter.succeed_step(steps.RESTORE_RECOVERY.key)
        self.recovered = True
        if self.counterpart_context is not None:
            try:
                await apply_service_aliases_step(
                    reporter,
                    self.counterpart_context,
                    read_services=agent_services_reader(self.context),
                )
            except Exception as exc:  # noqa: BLE001 - the result carries the error
                # No mark_failed: the recovery succeeded and the workloads run,
                # so only the restore records the failure.
                self.aliases_error = self.context.redact(service_aliases_error(exc))
                logger.error(self.aliases_error)
        await self.checkpoint(VeleroRestoreCheckpoint.FINALIZED)

    async def report_failure(self) -> None:
        """Mark the ``StyrminDeployment`` failed after a restore Velero did not complete."""
        status = (self.restore or {}).get("status") or {}
        reason = status.get("failureReason") or f"Velero restore phase: {self._phase()}"
        for name in self.failure_crd_names:
            await restore_recovery.mark_failed(
                self.api_client,
                self.arguments.target_namespace,
                name,
                f"Velero restore failed: {reason}",
            )
        # The namespace keeps Styrmin's labels, so a later restore or deletion
        # finds it (#618).
        await restore_recovery.label_namespace_after_failed_restore(
            self.api_client,
            self.arguments.target_namespace,
            self.crd_name,
            self.counterpart_body,
        )

    def collect_result(self) -> VeleroRestoreResult:
        status = (self.restore or {}).get("status") or {}
        phase = status.get("phase", "")
        return VeleroRestoreResult(
            phase=phase,
            failure_reason=(
                None
                if phase == "Completed"
                else status.get("failureReason") or failure_message("restore", status)
            ),
            recovered=self.recovered,
            recovery_error=self.recovery_error,
            aliases_error=self.aliases_error,
        )

    async def end_steps_of_earlier_attempt(self, stage: str) -> None:
        """End the steps that an interrupted attempt left running, for a run resumed at ``stage``.

        The server's decision confirms the work of the stages before ``stage``:
        from ``create_restore`` on, the namespace is gone, and from
        ``finalize`` or ``report_failure`` on, Velero has ended the restore. A
        step that already ended keeps its result: the server ignores a second
        end, and a step the earlier attempt never opened is only logged.
        """
        start = STAGES.index(stage)
        if start >= STAGES.index(STAGE_CREATE_RESTORE):
            await self.context.reporter.succeed_step(steps.RESTORE_NAMESPACE.key)
        if stage in (STAGE_FINALIZE, STAGE_REPORT_FAILURE):
            status = (self.restore or {}).get("status") or {}
            if status.get("phase") == "Completed":
                await self.context.reporter.succeed_step(steps.RESTORE_VELERO.key)
            else:
                await self.context.reporter.fail_step(
                    steps.RESTORE_VELERO.key, failure_message("restore", status)
                )

    async def run_from(self, stage: str) -> VeleroRestoreResult:
        """Run the stages from ``stage`` to the end."""
        if stage not in STAGES:
            raise ValueError(f"velero_restore has no stage {stage!r}")
        start = STAGES.index(stage)

        def reached(name: str) -> bool:
            return start <= STAGES.index(name)

        await self.load_input()
        if not reached(STAGE_MONITOR):
            await self._read_restore()
        if self.context.attempt > 1:
            await self.end_steps_of_earlier_attempt(stage)
        if reached(STAGE_DELETE_NAMESPACE):
            await self.delete_namespace()
        if reached(STAGE_WAIT_NAMESPACE_GONE):
            await self.wait_namespace_gone()
        if reached(STAGE_CREATE_RESTORE):
            await self.create_restore()
        if reached(STAGE_MONITOR):
            await self.monitor()
        if stage == STAGE_COLLECT_RESULT:
            # Resumed after ``finalized``: the recovery succeeded before the agent stopped.
            self.recovered = self._phase() == "Completed"
            return self.collect_result()
        completed = self._phase() == "Completed"
        if stage == STAGE_FINALIZE or (reached(STAGE_MONITOR) and completed):
            await self.finalize()
        else:
            await self.report_failure()
        return self.collect_result()


@register_handler(AgentOperationKind.VELERO_RESTORE)
async def velero_restore(context: OperationContext) -> VeleroRestoreResult:
    """Restore the backup into the target namespace and return the result."""
    arguments = context.arguments
    assert isinstance(arguments, VeleroRestoreArguments)
    async with velero_common.kubernetes_api() as api_client:
        run = VeleroRestoreRun(context, arguments, api_client)
        stage = await velero_common.start_stage(
            context, STAGE_DELETE_NAMESPACE, run.observe
        )
        return await run.run_from(stage)
