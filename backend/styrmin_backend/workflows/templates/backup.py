"""Prefect workflow templates for backup and restore operations.

Orchestrates the full Velero lifecycle: build CRDs, create in K8s,
poll status, and update Styrmin records.

INTERNAL flows (styrmin-work-pool): DB operations, CRD spec building,
dispatching USER flows, and updating status from results.

USER flows (user-work-pool, a process in the agent pod): K8s operations only
(create CRD, poll Velero status, return result). They record their steps with
the action token that the INTERNAL flow passes them (spec 019, research D13).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from typing import Any
from uuid import UUID

from kubernetes_asyncio.client import ApiException
from prefect import flow, task
from prefect.logging import get_run_logger
from prefect.client.schemas.objects import StateType
from prefect.deployments.flow_runs import arun_deployment
from prefect.runtime import flow_run as flow_run_ctx
from prefect.states import format_exception
from prefect.variables import Variable

from styrmin_backend import config
from styrmin_backend.agent.service.kubernetes.resources.builders.backup import (
    build_velero_backup,
    build_velero_restore,
)
from styrmin_backend.agent.service.kubernetes.utils import (
    describe_api_answer,
    get_kubernetes_reference,
)
from styrmin_backend.agent.service.kubernetes.velero.client import failure_message
from styrmin_backend.agent.service.kubernetes.velero.resources import (
    VeleroBackupHook,
    VeleroRestoreHook,
)
from styrmin_backend.agent.steps.backup_components import (
    BackupComponentSteps,
    PodComponents,
    VolumeCheck,
    check_copied_volumes,
)
from styrmin_backend.agent.steps.reporter import StepReporter
from styrmin_backend.agent.tasks.service_aliases import apply_service_aliases_step
from styrmin_backend.agent.tasks.utils import (
    action_job_variables,
    crashed_on_unknown_parameter,
)
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.db.models import BackupStatus, RestoreStatus
from styrmin_backend.domain import steps
from styrmin_backend.domain.models import StepParent
from styrmin_backend.services.auth.action_token import action_api_token
from styrmin_backend.services.deployment import adopt_restored_instance
from styrmin_backend.services.backup.metadata import (
    BackupMetadata,
    read_backup_metadata,
)
from styrmin_backend.services.backup.metadata import (
    velero_backup_name as velero_backup_name_of,
)
from styrmin_backend.services.backup.service import (
    get_backup,
    get_strategy,
    update_backup_status,
    update_restore_status,
)
from styrmin_backend.services.backup.ttl import (
    DEFAULT_BACKUP_TTL,
    resolve_backup_ttl,
)
from styrmin_backend.services.exceptions import (
    BackupNotFoundError,
    RestoreNotFoundError,
)
from styrmin_backend.services.steps.internal_flows import fail_open_steps
from styrmin_backend.services.unit_of_work import get_unit_of_work


@asynccontextmanager
async def _step_token() -> AsyncIterator[str | None]:
    """An action token for the USER flow's step writes; None when it cannot be created.

    A step write never fails a backup or restore (spec 019, research D2).
    """
    async with AsyncExitStack() as stack:
        try:
            token = await stack.enter_async_context(action_api_token())
        except Exception as exc:  # noqa: BLE001
            get_run_logger().warning(
                f"No action token, so the Velero flow records no steps: {exc}"
            )
            token = None
        yield token


def _failure_reason(resource: str, status: dict[str, Any]) -> str:
    """Velero's failure reason, else the error of the failed step; empty once Velero completed."""
    if status.get("phase") == "Completed":
        return ""
    return status.get("failureReason") or failure_message(resource, status)


#: The repair that the restore's error names when the alias step failed (#530).
_SERVICE_ALIASES_REPAIR = (
    "To write the aliases, change the configuration or the parameters of the "
    "deployment, or upgrade it."
)


#: The backup's error when the agent's Velero flow does not know ``required_volumes``.
_AGENT_PREDATES_VOLUME_CHECK = (
    "The agent cannot check that this backup holds a dump of each database "
    "component, because it is older than the server. Upgrade the agent chart "
    "to the server's version (#560)."
)

#: The most characters of the volume check's error that the USER flow passes on.
#: The Prefect Variable that carries it holds at most 5,000 bytes of JSON, and
#: UTF-8 takes at most 4 bytes for a character.
VOLUME_ERROR_MAX_LENGTH = 1000


def _service_aliases_error(exc: Exception) -> str:
    """The restore's error when the alias step of a cross-target restore failed (#530).

    Names the step as users view it, the cause in short and the repair. For a
    Kubernetes API error, the cause is the message of the API's answer without
    the HTTP headers and body. The step itself records the full error.
    """
    if isinstance(exc, ApiException):
        cause = describe_api_answer(exc.status, exc.reason, exc.body)
    else:
        cause = format_exception(exc)
    cause = cause.rstrip().removesuffix(".")
    return f"{steps.SERVICE_ALIASES.name}: {cause}. {_SERVICE_ALIASES_REPAIR}"


# ---------------------------------------------------------------------------
# Shared task (pure Python, no K8s access needed)
# ---------------------------------------------------------------------------


@task(task_run_name="Build backup hooks for {component_name}")
def build_component_hooks(
    namespace: str,
    component_name: str,
    component_config: dict[str, Any],
) -> list[VeleroBackupHook]:
    """Build Velero hooks for a single component."""
    kind = component_config.get("kind", "disk")
    strategy = get_strategy(kind)
    return strategy.get_hooks(
        namespace=namespace,
        component_name=component_name,
        config=component_config,
    )


@task(task_run_name="Build restore hooks for {component_name}")
def build_component_restore_hooks(
    namespace: str,
    component_name: str,
    component_config: dict[str, Any],
) -> list[VeleroRestoreHook]:
    """Build Velero restore hooks for a single component."""
    kind = component_config.get("kind", "disk")
    strategy = get_strategy(kind)
    return strategy.get_restore_hooks(
        namespace=namespace,
        component_name=component_name,
        config=component_config,
    )


# ---------------------------------------------------------------------------
# USER flows (user-work-pool, a process in the agent pod — has in-cluster access)
# ---------------------------------------------------------------------------


@flow(name="execute_velero_backup")
async def execute_velero_backup_flow(
    crd_body: dict[str, Any],
    velero_backup_name: str,
    velero_namespace: str,
    timeout: int = 3600,
    components: list[str] | None = None,
    bsl_id: str | None = None,
    required_volumes: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Create a Velero Backup CRD and poll until completion.

    Runs in the user-work-pool (a process in the agent pod) with in-cluster access.

    Args:
        crd_body: Pre-rendered Velero Backup CRD dict.
        velero_backup_name: Name of the Velero backup resource.
        velero_namespace: Namespace where Velero resources live.
        timeout: Maximum seconds to wait for backup completion.
        components: The backup's components; each one is recorded as a step.
        bsl_id: The environment's backup storage location; ``None`` uses
            Velero's default location.
        required_volumes: The components whose data is only in these volumes.
            When Velero completes without a completed PodVolumeBackup of a pod
            of one of them, the flow fails its step and stores the error as
            ``volume_error``, and the INTERNAL flow fails the backup (#560).

    Returns:
        The final Velero Backup resource dict from the K8s API.
    """
    from kubernetes_asyncio import client as k8s_client

    from styrmin_backend.agent.service.kubernetes.dependency import (
        load_kubernetes_config,
    )
    from styrmin_backend.agent.service.kubernetes.velero.client import VeleroClient

    await load_kubernetes_config()
    api_client = k8s_client.ApiClient()

    try:
        logger = get_run_logger()
        client = VeleroClient(api_client=api_client)
        pod_components = PodComponents(k8s_client.CoreV1Api(api_client))
        list_items = partial(
            client.list_pod_volume_backups, velero_namespace, velero_backup_name
        )
        component_steps = BackupComponentSteps(
            StepReporter.from_env(),
            components or [],
            list_items=list_items,
            component_of_pod=pod_components.component_of,
        )
        if bsl_id is not None:
            # Looked up by the location's id, so a renamed location still resolves.
            storage_location = await client.get_bsl_name(bsl_id, velero_namespace)
            crd_body = {
                **crd_body,
                "spec": {**crd_body["spec"], "storageLocation": storage_location},
            }
        if required_volumes:
            # The volume check finds each PodVolumeBackup's component from its pod.
            # Listing the pods now keeps the component of a pod that is deleted
            # before Velero completes (#560).
            for namespace in crd_body["spec"]["includedNamespaces"]:
                try:
                    await pod_components.load(namespace)
                except Exception as e:  # noqa: BLE001 - the volume check lists them again
                    logger.warning(f"Could not list the pods of {namespace}: {e}")
        await client.create_backup_from_dict(crd_body)
        logger.info(
            f"Created Velero Backup CRD {velero_backup_name} "
            f"in namespace {velero_namespace}"
        )
        result = await client.poll_backup_status(
            name=velero_backup_name,
            namespace=velero_namespace,
            timeout=timeout,
            interval=config.SETTINGS.agent.poll_retry_delay_seconds,
            on_poll=component_steps.on_poll,
        )

        status = result.get("status", {})
        volume_check = VolumeCheck()
        if status.get("phase") == "Completed":
            # Velero's Backup status has no byte size, only on its PodVolumeBackups.
            # A size we cannot read must not fail a backup that Velero stored, but
            # a backup whose required volumes we cannot check must fail (#560).
            volume_check = await check_copied_volumes(
                list_items, pod_components.component_of, required_volumes or {}
            )
            if volume_check.failure is not None:
                logger.warning(
                    f"Could not read the size of {velero_backup_name} or check "
                    f"its volumes: {volume_check.failure}"
                )
        await component_steps.finish(result, volume_check.errors)

        # Store result for cross-worker retrieval via Prefect Variable
        await Variable.set(  # type: ignore[misc]
            name=f"velero-result-{flow_run_ctx.id}",
            value={
                # Computed by Styrmin, so they sit outside Velero's ``status``.
                "volume_bytes": volume_check.volume_bytes,
                "volume_error": (
                    "; ".join(volume_check.errors.values())[:VOLUME_ERROR_MAX_LENGTH]
                    or None
                ),
                "status": {
                    "phase": status.get("phase", ""),
                    "failureReason": _failure_reason("backup", status),
                    # Velero's own expiration timestamp (creation + spec.ttl),
                    # recorded on the backup record so operators can read
                    # "when does this disappear?" without cluster access.
                    # Set for every backup Velero actually stored, which
                    # includes the PartiallyFailed phase. Absent on a Failed
                    # backup — nothing was stored, so nothing expires.
                    "expiration": status.get("expiration"),
                },
            },
            overwrite=True,
        )

        return result
    finally:
        await api_client.close()


@flow(name="execute_velero_restore")
async def execute_velero_restore_flow(
    crd_body: dict[str, Any],
    velero_restore_name: str,
    velero_namespace: str,
    target_namespace: str,
    timeout: int = 7200,
    restored_crd_name: str | None = None,
    counterpart_crd_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a Velero Restore CRD and poll until completion.

    Deletes the target namespace first (if it exists) to ensure a clean
    deployment state, then creates the Velero Restore CRD.

    Runs in the user-work-pool (a process in the agent pod) with in-cluster access.

    Args:
        crd_body: Pre-rendered Velero Restore CRD dict.
        velero_restore_name: Name of the Velero restore resource.
        velero_namespace: Namespace where Velero resources live.
        target_namespace: K8s namespace to delete before restoring.
        timeout: Maximum seconds to wait for restore completion.
        restored_crd_name: Name of the ``StyrminDeployment`` CR that Velero
            recreates. Velero's ``namespaceMapping`` rewrites namespaces but
            **preserves object names**, so under a cross-target restore the
            recreated CR still carries the *source* deployment's name
            (``styrmin-<source_deployment_id>``) inside the target namespace
            — the old ``crd_name = target_namespace`` assumption 404s there
            (research D2.3). Defaults to ``target_namespace`` when omitted,
            which is what an in-place restore recreates.
        counterpart_crd_body: Pre-rendered ``StyrminDeployment`` CR body for
            the **counterpart** deployment. Present only for a cross-target
            restore, where the restored CR carries the source's identity and
            must be replaced (research D2.4). Built by the INTERNAL flow,
            which is the side with database access. The flow reads the
            counterpart's context from the body's ``spec.context``. A
            cross-target restore restores none of the source's service
            aliases, and the flow writes the counterpart's aliases after the
            recovery (#530).

    The flow stores its result in the Prefect Variable
    ``velero-result-<flow run id>`` for the INTERNAL flow: Velero's phase and
    failure reason under ``status``, and under ``recovery``:

    - ``recovered``: True when the recovery succeeded.
    - ``error``: the error of a failed recovery, else None.
    - ``aliases_error``: the error of a failed alias step, else None. The
      recovery succeeded, so ``recovered`` stays True: the INTERNAL flow fails
      the restore with this error and sets the deployment ``RUNNING`` (#530).

    Returns:
        The final Velero Restore resource dict from the K8s API.

    Raises:
        KeyError: When ``counterpart_crd_body`` has no ``spec.context``.
        pydantic.ValidationError: When that context is not a valid
            ``GlobalContext``. The flow raises both errors before it deletes
            the namespace.
    """
    import asyncio

    from kubernetes_asyncio import client as k8s_client

    from styrmin_backend.agent.service.kubernetes.dependency import (
        load_kubernetes_config,
    )
    from styrmin_backend.agent.service.kubernetes.velero.client import VeleroClient

    # Read before the namespace is deleted, so a malformed body fails the
    # restore before the flow changes anything in the cluster.
    counterpart_context = (
        None
        if counterpart_crd_body is None
        else GlobalContext.model_validate(counterpart_crd_body["spec"]["context"])
    )

    await load_kubernetes_config()
    api_client = k8s_client.ApiClient()

    try:
        logger = get_run_logger()
        reporter = StepReporter.from_env()

        # Delete target namespace to ensure a clean restore
        core_v1 = k8s_client.CoreV1Api(api_client)
        async with reporter.step(*steps.RESTORE_NAMESPACE):
            try:
                await core_v1.delete_namespace(name=target_namespace)
                logger.info(f"Requested deletion of namespace {target_namespace}")
            except k8s_client.ApiException as exc:
                if exc.status != 404:
                    raise
                logger.info(
                    f"Namespace {target_namespace} does not exist, skipping deletion"
                )

            # Poll until the namespace is gone (404) or timeout. Heavy
            # multi-component deployments (e.g. the Infrahub stack: Neo4j alone
            # ships a 3600s terminationGracePeriod, plus several StatefulSets and
            # PVCs whose volume teardown adds up) can take well over 5 minutes to
            # fully terminate, so allow generous headroom — the overall restore
            # flow budget is 7200s.
            ns_timeout = 600
            poll_interval = config.SETTINGS.agent.poll_retry_delay_seconds
            elapsed = 0
            while elapsed < ns_timeout:
                try:
                    await core_v1.read_namespace(name=target_namespace)
                except k8s_client.ApiException as exc:
                    if exc.status == 404:
                        logger.info(f"Namespace {target_namespace} deleted")
                        break
                    raise
                await asyncio.sleep(poll_interval)
                elapsed += poll_interval
            else:
                raise RuntimeError(
                    f"Namespace {target_namespace} was not deleted within {ns_timeout}s"
                )

        client = VeleroClient(api_client=api_client)
        await reporter.start_step(*steps.RESTORE_VELERO)
        try:
            await client.create_restore_from_dict(crd_body)
            logger.info(
                f"Created Velero Restore CRD {velero_restore_name} "
                f"in namespace {velero_namespace}"
            )
            result = await client.poll_restore_status(
                name=velero_restore_name,
                namespace=velero_namespace,
                timeout=timeout,
                interval=config.SETTINGS.agent.poll_retry_delay_seconds,
            )
        except Exception as exc:
            await reporter.fail_step(steps.RESTORE_VELERO.key, format_exception(exc))
            raise

        # Post-velero recovery: claim the CRD's lifecycle, strip kopf
        # state annotations so on.create/on.resume can fire correctly in
        # the future, and re-apply prerequisites + utility resources so
        # NetworkPolicies / Secrets / Middlewares / Services converge.
        # Velero restored the CRD without status, so the operator's timer
        # would otherwise trip its 300 s readiness timeout — see
        # operator/restore_recovery.py for the contract.
        from styrmin_backend.operator.restore_recovery import (
            label_namespace_after_failed_restore,
            mark_failed,
            mark_restoring,
            reapply_and_finalize,
            reapply_with_counterpart_identity,
        )

        velero_status = result.get("status", {})
        velero_phase = velero_status.get("phase", "")
        if velero_phase == "Completed":
            await reporter.succeed_step(steps.RESTORE_VELERO.key)
        else:
            await reporter.fail_step(
                steps.RESTORE_VELERO.key, failure_message("restore", velero_status)
            )
        # The recreated CR's name, passed in explicitly: for an in-place
        # restore it equals the target namespace (one StyrminDeployment per
        # deployment namespace), but a cross-target restore recreates the
        # *source*-named CR inside the target namespace because Velero's
        # namespaceMapping preserves object names (research D2.3).
        crd_name = restored_crd_name or target_namespace

        # Every CR name the failure path may need to mark. In-place: exactly
        # one, identical to the pre-existing behaviour. Cross-target: the
        # restored source-named CR *and* the counterpart CR, since a failure
        # can land either side of the swap and ``mark_failed`` tolerates a
        # missing CR.
        failure_crd_names = [crd_name]
        if counterpart_crd_body is not None:
            counterpart_name = counterpart_crd_body.get("metadata", {}).get("name")
            if counterpart_name and counterpart_name != crd_name:
                failure_crd_names.append(counterpart_name)

        recovery_status: dict[str, Any] = {
            "recovered": False,
            "error": None,
            "aliases_error": None,
        }
        if velero_phase == "Completed":
            await reporter.start_step(*steps.RESTORE_RECOVERY)
            try:
                await mark_restoring(api_client, target_namespace, crd_name)
                if counterpart_crd_body is None:
                    await reapply_and_finalize(api_client, target_namespace, crd_name)
                else:
                    await reapply_with_counterpart_identity(
                        api_client,
                        target_namespace,
                        crd_name,
                        counterpart_crd_body,
                    )
                recovery_status["recovered"] = True
            except Exception as exc:
                error_msg = f"Restore reapply failed: {exc}"
                logger.error(error_msg)
                await reporter.fail_step(steps.RESTORE_RECOVERY.key, error_msg)
                for name in failure_crd_names:
                    await mark_failed(api_client, target_namespace, name, error_msg)
                recovery_status["error"] = error_msg
            else:
                await reporter.succeed_step(steps.RESTORE_RECOVERY.key)
                if counterpart_context is not None:
                    try:
                        await apply_service_aliases_step(reporter, counterpart_context)
                    except Exception as exc:
                        # No mark_failed: the recovery succeeded and the workloads
                        # run, so only the restore records the failure, and the
                        # operator's rollout of the recovered spec would replace a
                        # failed status anyway.
                        error_msg = _service_aliases_error(exc)
                        logger.error(error_msg)
                        recovery_status["aliases_error"] = error_msg
        else:
            failure_reason = velero_status.get("failureReason") or (
                f"Velero restore phase: {velero_phase}"
            )
            for name in failure_crd_names:
                await mark_failed(
                    api_client,
                    target_namespace,
                    name,
                    f"Velero restore failed: {failure_reason}",
                )
            await label_namespace_after_failed_restore(
                api_client, target_namespace, crd_name, counterpart_crd_body
            )

        # Store result for cross-worker retrieval via Prefect Variable
        await Variable.set(  # type: ignore[misc]
            name=f"velero-result-{flow_run_ctx.id}",
            value={
                "status": {
                    "phase": velero_phase,
                    "failureReason": _failure_reason("restore", velero_status),
                },
                "recovery": recovery_status,
            },
            overwrite=True,
        )

        return result
    finally:
        await api_client.close()


# ---------------------------------------------------------------------------
# INTERNAL flows (styrmin-work-pool, no K8s access)
# ---------------------------------------------------------------------------


@flow(name="execute_backup")
async def execute_backup_workflow(
    backup_id: str,
    deployment_id: str,
) -> None:
    """Execute a backup operation: build Velero CRD, dispatch USER flow, update status.

    Runs on styrmin-work-pool (process type, no K8s access). Delegates the
    actual K8s operations to the ``execute_velero_backup`` USER flow via
    ``arun_deployment``.

    Args:
        backup_id: The Styrmin backup record ID (passed as string for serialization).
        deployment_id: The Styrmin deployment ID.
    """
    backup_uuid = UUID(backup_id)
    deployment_uuid = UUID(deployment_id)

    logger = get_run_logger()
    try:
        # Mark as in-progress
        async with get_unit_of_work() as uow:
            await update_backup_status(
                backup_id=backup_uuid,
                status=BackupStatus.IN_PROGRESS,
                uow=uow,
            )

        # Fetch backup record for names. The Velero object is named after the
        # backup's id, so a rename does not change it (ADR-073).
        async with get_unit_of_work() as uow:
            backup = await get_backup(backup_uuid, uow)
        velero_backup_name = velero_backup_name_of(backup)
        target_namespace = f"styrmin-{deployment_uuid}"
        velero_namespace = "styrmin"

        # Resolve BSL from deployment -> environment -> backup_storage_location,
        # and read the three scopes' config for retention resolution below.
        bsl_id: str | None = None
        deployment_config: dict[str, Any] | None = None
        environment_config: dict[str, Any] | None = None
        cluster_config: dict[str, Any] | None = None
        config_read_failed = False
        # The first of the three lookups that came back empty, if any. A
        # ``None`` row is NOT an exception, so without this the flag above stays
        # False, every scope stays None, and the backup silently takes the
        # built-in default with ``ttl_source: "default"`` — indistinguishable
        # from a deployment that genuinely has no retention policy anywhere.
        # Each lookup reaches the next one *through* its result, so a missing
        # row hides its own scope and every shallower scope with it.
        missing_scope: str | None = None
        try:
            async with get_unit_of_work() as uow:
                deployment = await uow.deployments.find(deployment_uuid)
                if deployment is None:
                    missing_scope = "deployment"
                else:
                    deployment_config = deployment.config
                    env = await uow.environments.get(deployment.environment_id)
                    if env is None:
                        missing_scope = "environment"
                    else:
                        environment_config = env.config
                        # Assign the BSL from the environment BEFORE reading the
                        # cluster. This block swallows every exception, so a
                        # failing cluster read (pool timeout, connection reset)
                        # would otherwise skip a not-yet-executed assignment and
                        # silently divert the backup to the cluster-default BSL
                        # even though the environment's BSL was already known.
                        if env.backup_storage_location:
                            bsl_id = str(env.backup_storage_location.id)
                            logger.info(
                                f"Using BSL '{env.backup_storage_location.name}' "
                                f"({bsl_id}) for backup {backup_uuid}"
                            )
                        cluster = await uow.clusters.get(env.cluster_id)
                        if cluster is None:
                            missing_scope = "cluster"
                        else:
                            cluster_config = cluster.config
        except Exception as exc:
            config_read_failed = True
            logger.warning(
                f"Failed to resolve BSL for backup {backup_uuid}, "
                "using cluster default",
                exc_info=exc,
            )

        # Resolve retention deliberately OUTSIDE the block above: that block
        # swallows every exception to keep BSL resolution best-effort, and
        # retention must never be quietly reduced to the built-in default by a
        # failure it hid. On a failed config read the scopes are all None, so
        # resolution yields the built-in default — and says so at WARNING.
        ttl, ttl_source = resolve_backup_ttl(
            deployment_config=deployment_config,
            environment_config=environment_config,
            cluster_config=cluster_config,
        )
        if config_read_failed and ttl_source == "default":
            logger.warning(
                f"Backup {backup_uuid}: config read failed, so any configured "
                f"backup_ttl policy was invisible to this backup — applying "
                f"the built-in {DEFAULT_BACKUP_TTL} default instead"
            )
        elif config_read_failed:
            # The read got far enough to hand us a scope value before it threw,
            # so the built-in default was NOT applied. Say which scope supplied
            # the TTL and flag that a deeper scope may have been missed, rather
            # than claiming a default that the INFO line below contradicts.
            logger.warning(
                f"Backup {backup_uuid}: config read failed part-way, so a "
                f"deeper backup_ttl policy may have been invisible to this "
                f"backup — applying {ttl} from {ttl_source} scope, which was "
                f"read before the failure"
            )
        if missing_scope is not None:
            # Reported independently of ``config_read_failed``: a row that is
            # simply not there raises nothing, so the flag above never sees it.
            # Without this line the only trace is the routine INFO below, which
            # reads exactly like a deployment that never set a policy — e.g. a
            # deployment row deleted between backup-record creation and workflow
            # start silently ignores the environment's configured retention.
            logger.warning(
                f"Backup {backup_uuid}: the {missing_scope} lookup returned no "
                f"row, so no backup_ttl policy at {missing_scope} scope or "
                f"shallower could be read for this backup — applying {ttl} "
                f"from {ttl_source} scope"
            )
        logger.info(
            f"resolved backup TTL {ttl} from {ttl_source} scope "
            f"for backup {backup_uuid}"
        )

        # Record the applied retention + its provenance before the Velero
        # object is built, so the audit trail survives a later failure.
        #
        # A second round-trip rather than metadata carried on the IN_PROGRESS
        # write above, deliberately: ``has_in_progress_backup`` — the guard that
        # stops a second concurrent backup of the same instance — matches only
        # ``IN_PROGRESS``, not ``PENDING``. Hoisting the config read above that
        # first write would leave the record PENDING for the duration of three
        # DB reads that this flow explicitly anticipates can hang (pool timeout,
        # connection reset), and a ``createBackup`` arriving in that window
        # would be accepted. The failure hazard the second write used to carry —
        # a record deleted between the two calls raising inside the ``except``
        # handler, which itself writes status — is fixed in the handler instead.
        async with get_unit_of_work() as uow:
            await update_backup_status(
                backup_id=backup_uuid,
                status=BackupStatus.IN_PROGRESS,
                uow=uow,
                metadata_updates={"ttl": ttl, "ttl_source": ttl_source},
            )

        # Build hooks from component configs
        component_configs = {
            name: data
            for name, data in (backup.component_statuses or {}).items()
            if isinstance(data, dict)
        }
        hooks: list[VeleroBackupHook] = []
        for name, data in component_configs.items():
            hooks.extend(
                build_component_hooks(
                    namespace=target_namespace,
                    component_name=name,
                    component_config=data,
                )
            )

        # Build Velero backup CRD and pre-render to dict
        velero_backup = build_velero_backup(
            name=velero_backup_name,
            velero_namespace=velero_namespace,
            target_namespace=target_namespace,
            instance_id=str(backup.instance_id),
            backup_id=str(backup.id),
            driver_name="styrmin",
            ttl=ttl,
            hooks=hooks,
        )
        crd_body = velero_backup.render()

        # Determine timeout
        timeout = 3600
        if backup.metadata_ and isinstance(backup.metadata_, dict):
            timeout = read_backup_metadata(backup.metadata_).get("timeout", 3600)

        parameters: dict[str, Any] = {
            "crd_body": crd_body,
            "velero_backup_name": velero_backup_name,
            "velero_namespace": velero_namespace,
            "timeout": timeout,
            "components": list(component_configs),
            "bsl_id": bsl_id,
        }
        required_volumes = {
            name: strategy.get_backup_volumes(name, data)
            for name, data in component_configs.items()
            if (strategy := get_strategy(data.get("kind", "disk"))).writes_dump
        }
        if required_volumes:
            # Sent only when there is a volume to check: an agent that predates
            # #560 crashes on it (see ``crashed_on_unknown_parameter``).
            parameters["required_volumes"] = required_volumes

        # Dispatch to USER flow (agent pod, with in-cluster access), which records
        # one step per component with the action token.
        async with _step_token() as api_token:
            flow_run = await arun_deployment(
                name="execute_velero_backup/execute_velero_backup",
                parameters=parameters,
                job_variables=action_job_variables(api_token, backup_id=backup_uuid),
                poll_interval=config.SETTINGS.agent.poll_interval,
            )

        # Read result from the USER flow
        if not flow_run.state:
            raise RuntimeError("Unable to read state from the Velero backup flow run")

        if flow_run.state.type == StateType.CRASHED:
            if required_volumes and await crashed_on_unknown_parameter(
                flow_run.id, "required_volumes"
            ):
                raise RuntimeError(_AGENT_PREDATES_VOLUME_CHECK)
            raise RuntimeError(flow_run.state.message)

        if flow_run.state.is_failed():
            raise RuntimeError(f"Velero backup flow failed: {flow_run.state.message}")

        # Retrieve result via Prefect Variable (cross-worker channel)
        result_data = await Variable.get(  # type: ignore[misc]
            f"velero-result-{flow_run.id}"
        )
        if result_data is None or not isinstance(result_data, dict):
            raise RuntimeError(
                "Velero backup flow completed but result data is missing"
            )
        result: dict[str, Any] = result_data

        # Clean up the temporary variable
        await Variable.unset(f"velero-result-{flow_run.id}")  # type: ignore[misc]

        # Update status based on Velero phase and on the USER flow's volume check
        status = result.get("status", {})
        velero_phase = status.get("phase", "")
        volume_error = result.get("volume_error")

        # Velero reports an expiration only for backups it actually stored, so
        # a Failed one carries none and the record simply has no
        # ``expires_at`` (GraphQL null → "—" in the UI and CLI). Recorded on
        # both branches: a PartiallyFailed backup is stored and does expire,
        # and this workflow folds it into the FAILED branch.
        #
        # The rename is deliberate and is why ``metadata_updates`` is typed:
        # Velero spells this ``expiration`` (and so does the Prefect Variable
        # payload above), the persisted key is ``expires_at``, and carrying the
        # upstream spelling through here would leave ``Backup.expiresAt`` null
        # forever. ``BackupMetadata`` turns that into a type error.
        expiration = status.get("expiration")
        metadata_updates: BackupMetadata | None = (
            {"expires_at": expiration} if expiration else None
        )

        async with get_unit_of_work() as uow:
            if velero_phase == "Completed" and not volume_error:
                await update_backup_status(
                    backup_id=backup_uuid,
                    status=BackupStatus.COMPLETED,
                    uow=uow,
                    size_bytes=result.get("volume_bytes"),
                    metadata_updates=metadata_updates,
                )
                if not expiration:
                    # A stored backup always expires, so a Completed phase without
                    # ``status.expiration`` means we silently lost FR-006's expiry
                    # record. Say so — the Failed case below is expected and stays
                    # quiet, this one is not.
                    logger.warning(
                        f"Backup {backup_uuid} completed but Velero reported no "
                        "status.expiration, so no expiry was recorded — the UI and "
                        "CLI will show no expiry date for a backup that does expire"
                    )
                logger.info(f"Backup {backup_uuid} completed successfully")
            else:
                error_msg = (
                    volume_error
                    or status.get("failureReason")
                    or f"Velero backup phase: {velero_phase}"
                )
                await update_backup_status(
                    backup_id=backup_uuid,
                    status=BackupStatus.FAILED,
                    uow=uow,
                    error_message=error_msg,
                    metadata_updates=metadata_updates,
                )
                logger.error(f"Backup {backup_uuid} failed: {error_msg}")

    except Exception as e:
        logger.error(f"Backup {backup_uuid} failed: {e}")
        # A failed or crashed USER flow cannot end the steps it was running.
        await fail_open_steps(StepParent.of_backup(backup_uuid), str(e))
        async with get_unit_of_work() as uow:
            try:
                await update_backup_status(
                    backup_id=backup_uuid,
                    status=BackupStatus.FAILED,
                    uow=uow,
                    error_message=str(e),
                )
            except BackupNotFoundError:
                # The record was deleted mid-flight, so every ``update_backup_status``
                # in this flow raises — including the one right here, whose whole job
                # is to report why the flow failed. Letting that surface would raise
                # a bookkeeping error *from inside the handler*, replacing the real
                # cause with "Backup <id> not found" and losing it. There is nothing
                # left to mark FAILED, so record why and re-raise the original below.
                logger.warning(
                    f"Backup {backup_uuid} could not be marked FAILED: the record no "
                    f"longer exists (deleted while the backup was running). "
                    f"Re-raising the original failure instead"
                )
        raise


async def _build_counterpart_crd_body(deployment_id: UUID, uow: Any) -> dict[str, Any]:
    """Render the ``StyrminDeployment`` CR body for a cross-target counterpart.

    The counterpart deployment already has its service rows and an active
    instance (``deploy_application(skip_initial_reconcile=True)`` still runs
    ``create_services_for_deployment`` and
    ``generate_instance_from_deployment`` — research D5); what it does not
    have is a reconciled CR, because reconciling before the restore would
    only create resources the restore flow's namespace delete-and-wait
    immediately destroys (research D2.5).

    Raises:
        RuntimeError: When the counterpart deployment or its active instance
            is missing — without them the restored namespace would keep the
            source's identity, which is worse than a failed restore.
    """
    from styrmin_backend.operator.crd.builder import build_styrmin_deployment_body

    async with uow:
        deployment = await uow.deployments.find(deployment_id)
        if deployment is None:
            raise RuntimeError(
                f"Cross-target restore: counterpart deployment {deployment_id} "
                "not found"
            )
        instance = deployment.active_instance
        if instance is None:
            raise RuntimeError(
                f"Cross-target restore: counterpart deployment {deployment_id} has "
                "no active instance to build its StyrminDeployment CR from"
            )
        context = instance.context
        return build_styrmin_deployment_body(
            context=context,
            release_reference=context.instance.release_reference,
            namespace=context.instance.namespace,
            internal=deployment.internal,
        )


def _check_restore_namespace(
    *, target_namespace: str, deployment_id: UUID, recorded_namespace: str
) -> None:
    """Refuse a restore whose namespace is not the one of its deployment.

    The USER flow deletes *target_namespace* before Velero restores into it,
    so the namespace must be ``styrmin-<deployment_id>`` and the namespace
    that ``create_restore`` recorded on the ``Restore`` row (#532). A flow
    run started directly through the Prefect API, or queued by a release
    that took the namespace from the caller, can carry another namespace.

    Raises:
        ValueError: When either namespace differs from
            ``styrmin-<deployment_id>``. The flow has changed nothing in the
            cluster at that point.
    """
    expected = get_kubernetes_reference(deployment_id)
    if target_namespace == expected and recorded_namespace == expected:
        return
    raise ValueError(
        f"Styrmin did not run this restore and changed nothing in the cluster: "
        f"it restores into the namespace of deployment {deployment_id}, "
        f"{expected}, but the restore named the namespace {target_namespace} "
        f"and recorded the namespace {recorded_namespace}. Start a new restore "
        f"of the backup."
    )


@flow(name="execute_restore")
async def execute_restore_workflow(
    restore_id: str,
    backup_id: str,
    deployment_id: str,
    target_namespace: str,
    source_deployment_id: str | None = None,
) -> None:
    """Execute a restore operation: build Velero CRD, dispatch USER flow, update status.

    Runs on styrmin-work-pool (process type, no K8s access). Delegates the
    actual K8s operations to the ``execute_velero_restore`` USER flow via
    ``arun_deployment``.

    Source identity and the status-write target are separate inputs
    (research D2.2). For an in-place restore they are the same deployment and
    ``source_deployment_id`` is omitted, which reproduces the shipped
    behaviour exactly. For a cross-target restore (environment clone) the
    backup was taken from ``source_deployment_id`` — which is all that
    ``source_namespace`` derives from — while ``deployment_id`` names the
    counterpart whose ``deployment.status`` and CR this flow writes.

    After a completed Velero restore and a successful recovery, the restore is
    ``COMPLETED`` and the deployment ``RUNNING``. After a failed Velero restore
    or a failed recovery, both are ``FAILED`` with the error. When only the
    alias step of a cross-target restore failed (``recovery["aliases_error"]``
    in the USER flow's result), the restore is ``FAILED`` with the step's error
    and the deployment ``RUNNING``, because its workloads were recovered and
    run (#530). The clone entry reads that restore's error.

    Args:
        restore_id: The Styrmin restore record ID (passed as string for serialization).
        backup_id: The Styrmin backup ID.
        deployment_id: The Styrmin deployment ID that receives the restore
            and whose status this flow writes (the counterpart, for a clone).
        target_namespace: The namespace that the USER flow deletes and
            restores into. The flow fails the restore before it changes
            anything in the cluster unless this is ``styrmin-<deployment_id>``
            and the namespace recorded on the ``Restore`` row (#532).
        source_deployment_id: The deployment the backup was taken from, used
            solely to derive the Velero source namespace and the recreated
            CR's name. Defaults to ``deployment_id`` (in-place restore).
    """
    restore_uuid = UUID(restore_id)
    backup_uuid = UUID(backup_id)
    resolved_source_deployment_id = source_deployment_id or deployment_id
    is_cross_target = resolved_source_deployment_id != deployment_id

    logger = get_run_logger()
    try:
        # Mark as in-progress
        async with get_unit_of_work() as uow:
            await update_restore_status(
                restore_id=restore_uuid,
                status=RestoreStatus.IN_PROGRESS,
                uow=uow,
            )

        # Fetch backup to get the name of its Velero object: ``styrmin-<id>``,
        # or the custom name a backup created before #39 was given.
        async with get_unit_of_work() as uow:
            backup = await get_backup(backup_uuid, uow)
        velero_backup_name = velero_backup_name_of(backup)

        # Fetch restore for names
        from styrmin_backend.services.backup.service import get_restore

        async with get_unit_of_work() as uow:
            restore = await get_restore(restore_uuid, uow)
        velero_restore_name = restore.name

        _check_restore_namespace(
            target_namespace=target_namespace,
            deployment_id=UUID(deployment_id),
            recorded_namespace=restore.target_namespace,
        )

        velero_namespace = "styrmin"
        source_namespace = f"styrmin-{resolved_source_deployment_id}"
        # Velero's namespaceMapping rewrites namespaces but preserves object
        # names, so the recreated StyrminDeployment CR keeps the *source*
        # deployment's name. Namespace and release reference are the same
        # string for a deployment (``get_kubernetes_reference``), so the
        # source namespace *is* the restored CR's name (research D2.3).
        restored_crd_name = source_namespace

        # Build restore hooks from backup's component configs
        restore_hooks: list[VeleroRestoreHook] = []
        if backup.component_statuses:
            for comp_name, comp_data in backup.component_statuses.items():
                if isinstance(comp_data, dict):
                    comp_hooks = build_component_restore_hooks(
                        namespace=target_namespace,
                        component_name=comp_name,
                        component_config=comp_data,
                    )
                    restore_hooks.extend(comp_hooks)

        # Build Velero restore CRD and pre-render to dict
        velero_restore = build_velero_restore(
            name=velero_restore_name,
            velero_namespace=velero_namespace,
            backup_name=velero_backup_name,
            source_namespace=source_namespace,
            target_namespace=target_namespace,
            instance_id=str(backup.instance_id),
            restore_id=str(restore_uuid),
            driver_name="styrmin",
            existing_resource_policy="update",
            hooks=restore_hooks,
            # Attribute a cross-target Restore CR to the counterpart instance
            # the data lands in rather than the source instance the backup was
            # taken from (research D2.6). ``target_instance_id`` is only
            # honoured for a genuine cross-target restore so in-place renders
            # stay byte-for-byte unchanged.
            target_instance_id=(
                str(restore.target_instance_id)
                if is_cross_target and restore.target_instance_id is not None
                else None
            ),
        )
        crd_body = velero_restore.render()

        # A cross-target restore recreates the source's CR (source name,
        # source identity: deploymentId, instanceId, releaseReference and the
        # full resolved context) inside the counterpart's namespace. The
        # counterpart's own CR body replaces it during post-velero recovery
        # (research D2.4). Built here because the INTERNAL flow is the side
        # with database access. The USER flow applies it, and reads the
        # counterpart's context from its ``spec.context`` for the alias step
        # (#530).
        counterpart_crd_body: dict[str, Any] | None = None
        if is_cross_target:
            async with get_unit_of_work() as uow:
                counterpart_crd_body = await _build_counterpart_crd_body(
                    deployment_id=UUID(deployment_id), uow=uow
                )

        # Determine timeout
        timeout = 7200
        if restore.metadata_ and isinstance(restore.metadata_, dict):
            timeout = restore.metadata_.get("timeout", 7200)

        # Dispatch to USER flow (agent pod, with in-cluster access), which records
        # the restore steps with the action token.
        async with _step_token() as api_token:
            flow_run = await arun_deployment(
                name="execute_velero_restore/execute_velero_restore",
                parameters={
                    "crd_body": crd_body,
                    "velero_restore_name": velero_restore_name,
                    "velero_namespace": velero_namespace,
                    "target_namespace": target_namespace,
                    "timeout": timeout,
                    "restored_crd_name": restored_crd_name,
                    "counterpart_crd_body": counterpart_crd_body,
                },
                job_variables=action_job_variables(api_token, restore_id=restore_uuid),
                poll_interval=config.SETTINGS.agent.poll_interval,
            )

        # Read result from the USER flow
        if not flow_run.state:
            raise RuntimeError("Unable to read state from the Velero restore flow run")

        if flow_run.state.type == StateType.CRASHED:
            raise RuntimeError(flow_run.state.message)

        if flow_run.state.is_failed():
            raise RuntimeError(f"Velero restore flow failed: {flow_run.state.message}")

        # Retrieve result via Prefect Variable (cross-worker channel)
        result_data = await Variable.get(  # type: ignore[misc]
            f"velero-result-{flow_run.id}"
        )
        if result_data is None or not isinstance(result_data, dict):
            raise RuntimeError(
                "Velero restore flow completed but result data is missing"
            )
        result: dict[str, Any] = result_data

        # Clean up the temporary variable
        await Variable.unset(f"velero-result-{flow_run.id}")  # type: ignore[misc]

        # Update status based on Velero phase + post-velero recovery result.
        status = result.get("status", {})
        velero_phase = status.get("phase", "")
        recovery = result.get("recovery", {}) if isinstance(result, dict) else {}

        async with get_unit_of_work() as uow:
            if velero_phase == "Completed" and recovery.get("recovered"):
                aliases_error = recovery.get("aliases_error")
                if aliases_error:
                    # Only the alias step failed: the workloads were recovered
                    # and run, so the deployment is RUNNING and only the restore
                    # records the failure.
                    await update_restore_status(
                        restore_id=restore_uuid,
                        status=RestoreStatus.FAILED,
                        uow=uow,
                        error_message=aliases_error,
                    )
                    logger.error(f"Restore {restore_uuid} failed: {aliases_error}")
                else:
                    await update_restore_status(
                        restore_id=restore_uuid,
                        status=RestoreStatus.COMPLETED,
                        uow=uow,
                    )
                    logger.info(f"Restore {restore_uuid} completed successfully")
                if not is_cross_target:
                    await _adopt_restored_instance(
                        deployment_id=UUID(deployment_id),
                        instance_id=backup.instance_id,
                    )
                await _set_deployment_status_running(
                    deployment_id=UUID(deployment_id), uow=uow
                )
            else:
                if velero_phase == "Completed":
                    error_msg = (
                        recovery.get("error")
                        or "Velero completed but post-restore reapply failed"
                    )
                else:
                    error_msg = status.get("failureReason") or (
                        f"Velero restore phase: {velero_phase}"
                    )
                await update_restore_status(
                    restore_id=restore_uuid,
                    status=RestoreStatus.FAILED,
                    uow=uow,
                    error_message=error_msg,
                )
                await _set_deployment_status_failed(
                    deployment_id=UUID(deployment_id),
                    uow=uow,
                    error_message=error_msg,
                )
                logger.error(f"Restore {restore_uuid} failed: {error_msg}")

    except Exception as e:
        logger.error(f"Restore {restore_uuid} failed: {e}")
        # A failed or crashed USER flow cannot end the steps it was running.
        await fail_open_steps(StepParent.of_restore(restore_uuid), str(e))
        async with get_unit_of_work() as uow:
            try:
                await update_restore_status(
                    restore_id=restore_uuid,
                    status=RestoreStatus.FAILED,
                    uow=uow,
                    error_message=str(e),
                )
            except RestoreNotFoundError:
                # The record was deleted mid-flight, so every ``update_restore_status``
                # in this flow raises — including the one right here, whose whole job
                # is to report why the flow failed. Letting that surface would raise
                # a bookkeeping error *from inside the handler*, replacing the real
                # cause with "Restore <id> not found" and losing it. There is nothing
                # left to mark FAILED, so record why and re-raise the original below.
                # Swallowing it here also keeps the deployment write below reachable:
                # the deployment outlives the restore record, and leaving it stuck in
                # RESTORING would be a second, longer-lived symptom.
                logger.warning(
                    f"Restore {restore_uuid} could not be marked FAILED: the record no "
                    f"longer exists (deleted while the restore was running). "
                    f"Re-raising the original failure instead"
                )
            await _set_deployment_status_failed(
                deployment_id=UUID(deployment_id),
                uow=uow,
                error_message=str(e),
            )
        raise


async def _adopt_restored_instance(deployment_id: UUID, instance_id: UUID) -> None:
    """Record the restored instance as the deployment's active instance (#426).

    The cluster already runs the restored instance, so a failure here does not
    fail the restore: it is logged, and the deployment keeps the active instance
    it had, as before this step existed. Its own unit of work keeps a failed
    write from touching the status writes that follow.
    """
    run_logger = get_run_logger()
    try:
        async with get_unit_of_work() as uow:
            changed = await adopt_restored_instance(
                deployment_id=deployment_id, instance_id=instance_id, uow=uow
            )
        if changed:
            run_logger.info(
                f"Instance {instance_id} is now the active instance of deployment "
                f"{deployment_id}"
            )
    except Exception as exc:
        run_logger.error(
            f"The restore completed but instance {instance_id} could not be recorded "
            f"as the active instance of deployment {deployment_id}: {exc}"
        )


async def _set_deployment_status_running(deployment_id: UUID, uow: Any) -> None:
    """Move the deployment from RESTORING back to RUNNING after recovery.

    Done inline so the UI sees the transition immediately rather than
    waiting on the next agent status poll. Idempotent — if the deployment
    is already RUNNING (e.g. status reporter beat us to it), this no-ops.
    """
    from styrmin_backend.db.models import DeploymentState

    async with uow:
        deployment = await uow.deployments.find(deployment_id)
        if deployment is None:
            return
        if deployment.status != DeploymentState.RUNNING:
            deployment.status = DeploymentState.RUNNING
            await uow.deployments.save(deployment)
            await uow.commit()


async def _set_deployment_status_failed(
    deployment_id: UUID, uow: Any, error_message: str
) -> None:
    """Move the deployment to FAILED after a restore error.

    The error_message ends up in the deployment_status snapshot via the
    operator's status reporter on the next poll; here we just ensure the
    DB-side status reflects failure immediately.
    """
    from styrmin_backend.db.models import DeploymentState

    async with uow:
        deployment = await uow.deployments.find(deployment_id)
        if deployment is None:
            return
        if deployment.status != DeploymentState.FAILED:
            deployment.status = DeploymentState.FAILED
            await uow.deployments.save(deployment)
            await uow.commit()
