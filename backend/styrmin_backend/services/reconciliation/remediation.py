from abc import ABC, abstractmethod
from enum import Enum
from typing import Type
from uuid import UUID

from loguru import logger
from prefect.client.schemas.objects import State
from prefect.states import Completed

from pydantic import BaseModel

from styrmin_backend.domain.agent_operations import (
    AgentOperationKind,
    CreateInstanceArguments,
    UpdateInstanceArguments,
    UpgradeInstanceArguments,
)
from styrmin_backend.domain.models import Instance, StepParent
from styrmin_backend.services.agent_operations.dispatch import run_agent_operation
from styrmin_backend.services.driver.hooks import (
    resolve_setup_hooks,
    resolve_upgrade_hooks,
)
from styrmin_backend.services.reconciliation.diffs.diffs import (
    ApplicationDriverVersionChange,
    ApplicationVersionChange,
    ContextChange,
    Diff,
    DiffReport,
    InstanceCreation,
    InstanceDeletion,
    InstanceUpdate,
)
from styrmin_backend.services.reconciliation.exceptions import ReconciliationError
from styrmin_backend.services.unit_of_work import UnitOfWork


class RemediationType(str, Enum):
    """Enum for remediation types."""

    CREATE_INSTANCE = "create_instance"
    DELETE_INSTANCE = "delete_instance"
    UPDATE_INSTANCE = "update_instance"
    UPGRADE_INSTANCE = "upgrade_instance"
    DOWNGRADE_INSTANCE = "downgrade_instance"


#: The remediations that run as agent operations, and their operation kinds.
_AGENT_KINDS: dict[RemediationType, AgentOperationKind] = {
    RemediationType.CREATE_INSTANCE: AgentOperationKind.CREATE_INSTANCE,
    RemediationType.UPDATE_INSTANCE: AgentOperationKind.UPDATE_INSTANCE,
    RemediationType.UPGRADE_INSTANCE: AgentOperationKind.UPGRADE_INSTANCE,
}


class Remediation(BaseModel):
    instance: Instance
    type: RemediationType
    #: The arguments of the agent operation: ids, hook names and flags only (critique E2).
    arguments: (
        CreateInstanceArguments
        | UpdateInstanceArguments
        | UpgradeInstanceArguments
        | None
    ) = None

    async def apply(self, task_id: UUID | None = None) -> State:
        """Apply the remediation for ``task_id`` as an agent operation, and wait for it.

        ``create_instance``, ``update_instance`` and ``upgrade_instance`` run as
        agent operations whose arguments carry ids and hook names only (critique
        E2); the agent runs the driver hooks in its action sandbox.
        """
        kind = _AGENT_KINDS.get(self.type)
        if kind is None:
            raise ReconciliationError(
                f"Remediation {self.type.value} has no agent operation"
            )
        logger.info(
            "Applying remediation on the agent: type={} instance_id={}",
            self.type,
            self.instance.id,
        )
        arguments = self.arguments or UpdateInstanceArguments(
            instance_id=self.instance.id
        )
        await run_agent_operation(
            kind,
            arguments,
            parent=None if task_id is None else StepParent.of_task(task_id),
            deployment_id=self.instance.deployment_id,
        )
        return Completed(
            message=f"Applied {kind.value} for instance {self.instance.id}"
        )


class RemediationStrategy(ABC):
    """Abstract base class for remediation strategies."""

    def __init__(self, uow: UnitOfWork):
        self.uow = uow

    @abstractmethod
    async def execute(self, diff: Diff) -> Remediation | None:
        """Generate remediation steps based on the provided diff report."""
        pass


class InstanceCreationStrategy(RemediationStrategy):
    async def execute(self, diff: Diff) -> Remediation | None:
        if not isinstance(diff, InstanceCreation):
            return None

        # Get the driver version
        driver_version = await self.uow.application_driver_versions.get(
            id=diff.instance.application_driver_version_id
        )
        assert driver_version is not None, "Driver version not found"

        # Get the application
        application = await self.uow.application_drivers.get(
            id=driver_version.application_driver_id
        )
        assert application is not None, "Application not found"

        # The setup hooks the driver version declares, run by the agent from the
        # stored actions.py (specs/agent-without-prefect T062). A declared action
        # without a stored source raises ActionSourceMissingError.
        prehook, posthook = await resolve_setup_hooks(
            driver_version,
            application.name,
            uow=self.uow,
        )

        # Check if the deployment is internal (e.g., ingress controller)
        deployment = await self.uow.deployments.get(id=diff.instance.deployment_id)
        is_internal = deployment.internal if deployment else False

        return Remediation(
            type=RemediationType.CREATE_INSTANCE,
            instance=diff.instance,
            arguments=CreateInstanceArguments(
                instance_id=diff.instance.id,
                prehook=prehook,
                posthook=posthook,
                internal=is_internal,
            ),
        )


class InstanceDeletionStrategy(RemediationStrategy):
    async def execute(self, diff: Diff) -> Remediation | None:
        if not isinstance(diff, InstanceDeletion):
            return None
        raise NotImplementedError(
            "Instance deletion remediation strategy is not implemented yet."
        )


class InstanceUpdateStrategy(RemediationStrategy):
    async def execute(self, diff: Diff) -> Remediation | None:
        if not isinstance(diff, InstanceUpdate):
            return None

        logger.info(
            "Processing instance update: instance_id={} diffs={}",
            diff.instance.id,
            [type(entry).__name__ for entry in diff.diffs],
        )

        # Check if a version change is present (upgrade takes priority over update)
        has_version_change = any(
            isinstance(entry, ApplicationVersionChange) for entry in diff.diffs
        )

        if has_version_change:
            logger.info("Version change detected, attempting upgrade path")
            upgrade_remediation = await self._handle_upgrade(diff)
            if upgrade_remediation is not None:
                return upgrade_remediation
            logger.info(
                "No upgrade core action declared, falling back to regular update"
            )

        return await self._handle_update(diff)

    async def _handle_upgrade(self, diff: InstanceUpdate) -> Remediation | None:
        """Handle a version change with the upgrade hook of the new driver version.

        Returns None when the driver version declares no ``upgrade``/``core``
        action, so the caller falls back to a regular update. Raises
        ``ActionSourceMissingError`` when it declares an upgrade action and has
        no stored ``actions.py``; the caller does not fall back then.
        """
        # Get the driver version (from the NEW instance)
        driver_version = await self.uow.application_driver_versions.get(
            id=diff.instance.application_driver_version_id
        )
        assert driver_version is not None, "Driver version not found"

        # Get the application
        application = await self.uow.application_drivers.get(
            id=driver_version.application_driver_id
        )
        assert application is not None, "Application not found"

        logger.info(
            "Resolving upgrade hook: application={} driver_version={} supported_versions={}",
            application.name,
            driver_version.id,
            driver_version.application_supported_versions,
        )

        # The upgrade hooks this driver version declares, run by the agent from
        # the stored actions.py. ActionSourceMissingError propagates.
        upgrade_hooks = await resolve_upgrade_hooks(
            driver_version,
            application.name,
            uow=self.uow,
        )
        if upgrade_hooks is None:
            logger.info(
                "No upgrade core action declared for application={}, will use regular update",
                application.name,
            )
            return None

        if diff.previous_instance_id is None:
            raise ReconciliationError(
                f"The upgrade of instance {diff.instance.id} has no previous instance"
            )

        logger.info(
            "Upgrade remediation ready: application={} target_version={} core={} "
            "prehook={} posthook={}",
            application.name,
            diff.instance.application_version,
            upgrade_hooks.core.function,
            upgrade_hooks.pre is not None,
            upgrade_hooks.post is not None,
        )

        return Remediation(
            type=RemediationType.UPGRADE_INSTANCE,
            instance=diff.instance,
            arguments=UpgradeInstanceArguments(
                instance_id=diff.instance.id,
                previous_instance_id=diff.previous_instance_id,
                target_version=diff.instance.application_version,
                prehook=upgrade_hooks.pre,
                corehook=upgrade_hooks.core,
                posthook=upgrade_hooks.post,
            ),
        )

    async def _handle_update(self, diff: InstanceUpdate) -> Remediation | None:
        """Handle a regular update (config change, no version change)."""
        for diff_entry in diff.diffs:
            if isinstance(
                diff_entry,
                (
                    ApplicationVersionChange,
                    ApplicationDriverVersionChange,
                    ContextChange,
                ),
            ):
                logger.info(
                    "Handling regular update for instance_id={} triggered by {}",
                    diff.instance.id,
                    type(diff_entry).__name__,
                )

                # The operation only needs the instance: the operator
                # reconciles the HelmRelease and the utility resources.
                return Remediation(
                    type=RemediationType.UPDATE_INSTANCE,
                    instance=diff.instance,
                    arguments=UpdateInstanceArguments(instance_id=diff.instance.id),
                )

        logger.info(
            "No actionable diff entries found for instance_id={}", diff.instance.id
        )
        return None


class Remediator:
    """Generates remediation for provided diffs."""

    def __init__(self, uow: UnitOfWork) -> None:
        self.uow = uow
        self.strategies: dict[Type[Diff], RemediationStrategy] = {
            InstanceCreation: InstanceCreationStrategy(uow=self.uow),
            InstanceDeletion: InstanceDeletionStrategy(uow=self.uow),
            InstanceUpdate: InstanceUpdateStrategy(uow=self.uow),
        }

    async def _handle_diff(self, diff: Diff) -> Remediation:
        strategy = self.strategies.get(type(diff), None)
        if strategy is None:
            raise ValueError(f"No strategy found for diff type: {type(diff)}")

        remediation = await strategy.execute(diff)
        if remediation:
            return remediation

        raise ReconciliationError(f"No applicable remediation found for diff: {diff}")

    async def generate_remediation(self, diff_report: DiffReport) -> Remediation | None:
        """Process the provided diffs and generate remediation steps."""
        if diff_report.diff is None:
            return None
        remediation = await self._handle_diff(diff_report.diff)
        logger.debug(f"Generated remediation: {remediation.type}")

        return remediation
