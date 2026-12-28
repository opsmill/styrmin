"""The workflows of backup and restore operations.

Orchestrates the full Velero lifecycle: build CRDs, create in K8s,
poll status, and update Styrmin records.

The server executes them: DB operations, and the status updates from the result
of the ``velero_backup`` and ``velero_restore`` agent operations they wait on
(specs/agent-without-prefect). The agent fetches the Velero bodies with
``agentOperationInput`` and runs the Velero work.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID


from styrmin_backend.agent.service.kubernetes.utils import (
    get_kubernetes_reference,
)
from styrmin_backend.agent.service.kubernetes.velero.resources import (
    VeleroBackupHook,
    VeleroRestoreHook,
)
from styrmin_backend.db.models import BackupStatus, RestoreStatus
from styrmin_backend.domain.models import StepParent
from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    VeleroBackupArguments,
    VeleroBackupResult,
    VeleroRestoreArguments,
    VeleroRestoreResult,
)
from styrmin_backend.orchestration.dispatch import run_agent_operation
from styrmin_backend.orchestration.run_context import get_run_logger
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


# ---------------------------------------------------------------------------
# Velero hooks of a component (pure Python, no K8s access needed)
# ---------------------------------------------------------------------------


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
# INTERNAL flows (styrmin-work-pool, no K8s access)
# ---------------------------------------------------------------------------


async def execute_backup_workflow(
    backup_id: str,
    deployment_id: str,
) -> None:
    """Execute a backup operation: run a ``velero_backup`` agent operation, update status.

    The server executes it, without access to Kubernetes. The agent does the
    Kubernetes work as a ``velero_backup`` agent operation
    (specs/agent-without-prefect); this flow waits for the operation and
    records its result on the backup.

    Args:
        backup_id: The Styrmin backup record ID (passed as string for serialization).
        deployment_id: The Styrmin deployment ID.
    """
    backup_uuid = UUID(backup_id)
    deployment_uuid = UUID(deployment_id)

    logger = get_run_logger()
    # The server executes the workflow again after it stopped: a backup that
    # already ended keeps its result, and one in progress keeps its start time.
    async with get_unit_of_work() as uow:
        record = await uow.backups.get(backup_uuid)
        status = None if record is None else record.status
    if status in (BackupStatus.COMPLETED, BackupStatus.FAILED):
        logger.info(f"Backup {backup_uuid} already ended as {status.value}")
        return
    try:
        # Mark as in-progress
        if status is not BackupStatus.IN_PROGRESS:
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

        # Determine timeout
        timeout = 3600
        if backup.metadata_ and isinstance(backup.metadata_, dict):
            timeout = read_backup_metadata(backup.metadata_).get("timeout", 3600)

        components = [
            name
            for name, data in (backup.component_statuses or {}).items()
            if isinstance(data, dict)
        ]

        # The agent builds nothing: it fetches the Velero Backup body, rendered
        # from the backup record and the retention recorded above, with
        # ``agentOperationInput``, and records one step per component.
        result = await run_agent_operation(
            AgentOperationKind.VELERO_BACKUP,
            VeleroBackupArguments(
                backup_id=backup_uuid,
                velero_backup_name=velero_backup_name,
                velero_namespace=velero_namespace,
                timeout=timeout,
                components=components,
                bsl_id=UUID(bsl_id) if bsl_id is not None else None,
            ),
            parent=StepParent.of_backup(backup_uuid),
        )
        assert isinstance(result, VeleroBackupResult)

        # Update status based on Velero phase
        velero_phase = result.phase

        # Velero reports an expiration only for backups it actually stored, so
        # a Failed one carries none and the record simply has no
        # ``expires_at`` (GraphQL null → "—" in the UI and CLI). Recorded on
        # both branches: a PartiallyFailed backup is stored and does expire,
        # and this workflow folds it into the FAILED branch.
        #
        # The rename is deliberate and is why ``metadata_updates`` is typed:
        # Velero spells this ``expiration`` (and so does the operation's
        # result), the persisted key is ``expires_at``, and carrying the
        # upstream spelling through here would leave ``Backup.expiresAt`` null
        # forever. ``BackupMetadata`` turns that into a type error.
        expiration = result.expiration
        metadata_updates: BackupMetadata | None = (
            {"expires_at": expiration} if expiration else None
        )

        async with get_unit_of_work() as uow:
            if velero_phase == "Completed":
                await update_backup_status(
                    backup_id=backup_uuid,
                    status=BackupStatus.COMPLETED,
                    uow=uow,
                    size_bytes=result.volume_bytes,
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
                error_msg = result.failure_reason or (
                    f"Velero backup phase: {velero_phase}"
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
        # A failed or lost agent operation cannot end the steps it was running.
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
    of this workflow with another namespace would delete the namespace of
    another deployment.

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


async def execute_restore_workflow(
    restore_id: str,
    backup_id: str,
    deployment_id: str,
    target_namespace: str,
    source_deployment_id: str | None = None,
) -> None:
    """Execute a restore operation: run a ``velero_restore`` agent operation, update status.

    The server executes it, without access to Kubernetes. The agent does the
    Kubernetes work as a ``velero_restore`` agent operation
    (specs/agent-without-prefect); this flow waits for the operation and
    records its result on the restore and the deployment.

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
    alias step of a cross-target restore failed (``aliases_error`` in the
    operation's result), the restore is ``FAILED`` with the step's error
    and the deployment ``RUNNING``, because its workloads were recovered and
    run (#530). The clone entry reads that restore's error.

    Args:
        restore_id: The Styrmin restore record ID (passed as string for serialization).
        backup_id: The Styrmin backup ID.
        deployment_id: The Styrmin deployment ID that receives the restore
            and whose status this flow writes (the counterpart, for a clone).
        target_namespace: The namespace that the agent deletes and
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
    # The server executes the workflow again after it stopped: a restore that
    # already ended keeps its result.
    async with get_unit_of_work() as uow:
        record = await uow.restores.get(restore_uuid)
        status = None if record is None else record.status
    if status in (RestoreStatus.COMPLETED, RestoreStatus.FAILED):
        logger.info(f"Restore {restore_uuid} already ended as {status.value}")
        return
    try:
        # Mark as in-progress
        if status is not RestoreStatus.IN_PROGRESS:
            async with get_unit_of_work() as uow:
                await update_restore_status(
                    restore_id=restore_uuid,
                    status=RestoreStatus.IN_PROGRESS,
                    uow=uow,
                )

        async with get_unit_of_work() as uow:
            backup = await get_backup(backup_uuid, uow)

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

        # Determine timeout
        timeout = 7200
        if restore.metadata_ and isinstance(restore.metadata_, dict):
            timeout = restore.metadata_.get("timeout", 7200)

        # The agent builds nothing: it fetches the Velero Restore body and, for
        # a cross-target restore, the counterpart's StyrminDeployment body with
        # ``agentOperationInput``. That body replaces the restored CR, which
        # carries the source's identity (research D2.4), and its context feeds
        # the alias step (#530).
        result = await run_agent_operation(
            AgentOperationKind.VELERO_RESTORE,
            VeleroRestoreArguments(
                restore_id=restore_uuid,
                velero_restore_name=velero_restore_name,
                velero_namespace=velero_namespace,
                target_namespace=target_namespace,
                timeout=timeout,
                restored_crd_name=restored_crd_name,
                in_place=not is_cross_target,
            ),
            parent=StepParent.of_restore(restore_uuid),
        )
        assert isinstance(result, VeleroRestoreResult)

        # Update status based on Velero phase + post-velero recovery result.
        velero_phase = result.phase

        async with get_unit_of_work() as uow:
            if velero_phase == "Completed" and result.recovered:
                # Written before the restore ends: a workflow that is executed
                # again does nothing once the restore has ended.
                if not is_cross_target:
                    await _adopt_restored_instance(
                        deployment_id=UUID(deployment_id),
                        instance_id=backup.instance_id,
                    )
                await _set_deployment_status_running(
                    deployment_id=UUID(deployment_id), uow=uow
                )
                aliases_error = result.aliases_error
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
            else:
                if velero_phase == "Completed":
                    error_msg = (
                        result.recovery_error
                        or "Velero completed but post-restore reapply failed"
                    )
                else:
                    error_msg = result.failure_reason or (
                        f"Velero restore phase: {velero_phase}"
                    )
                await _set_deployment_status_failed(
                    deployment_id=UUID(deployment_id),
                    uow=uow,
                    error_message=error_msg,
                )
                await update_restore_status(
                    restore_id=restore_uuid,
                    status=RestoreStatus.FAILED,
                    uow=uow,
                    error_message=error_msg,
                )
                logger.error(f"Restore {restore_uuid} failed: {error_msg}")

    except Exception as e:
        logger.error(f"Restore {restore_uuid} failed: {e}")
        # A failed or lost agent operation cannot end the steps it was running.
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
