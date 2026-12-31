"""Agent operation kinds: arguments, results, checkpoints and recovery (contracts/operation-kinds.md)."""

from uuid import uuid4

import pydantic
import pytest

from styrmin_backend.domain.agent_operations import (
    ARGUMENTS_MODELS,
    RESUMABLE_KINDS,
    RESULT_MODELS,
    AgentOperationKind,
    RecoveryDecision,
    SyncBslArguments,
    VeleroRestoreObservation,
)
from styrmin_backend.services.exceptions import (
    AgentLeaseInvalidError,
    AgentProtocolMismatchError,
    ComponentNotInVersionError,
    DeploymentBusyError,
    DeploymentScopeViolationError,
    IncompatibleDriverActionError,
    RequiredSecretMissingError,
)

#: Field names that would carry user-provided material into an operation row (critique E2).
_MATERIAL_FIELDS = {
    "instance",
    "context",
    "crd_body",
    "counterpart_crd_body",
    "actions_source",
    "source",
    "env",
    "parameters",
    "access_key_id",
    "secret_access_key",
}


def test_every_kind_has_arguments_and_a_result() -> None:
    kinds = set(AgentOperationKind)
    assert len(kinds) == 7
    assert set(ARGUMENTS_MODELS) == kinds
    assert set(RESULT_MODELS) == kinds


def test_only_velero_kinds_resume() -> None:
    assert RESUMABLE_KINDS == {
        AgentOperationKind.VELERO_BACKUP,
        AgentOperationKind.VELERO_RESTORE,
    }


@pytest.mark.parametrize("kind", list(AgentOperationKind))
def test_arguments_hold_no_material_and_refuse_extra_fields(
    kind: AgentOperationKind,
) -> None:
    model = ARGUMENTS_MODELS[kind]
    assert not set(model.model_fields) & _MATERIAL_FIELDS
    with pytest.raises(pydantic.ValidationError):
        model.model_validate({"context": {"parameters": {"password": "x"}}})


def test_sync_bsl_create_needs_the_location() -> None:
    with pytest.raises(pydantic.ValidationError, match="bucket"):
        SyncBslArguments.model_validate(
            {"action": "create", "bsl_id": uuid4(), "namespace": "velero"}
        )
    SyncBslArguments.model_validate(
        {"action": "delete", "bsl_id": uuid4(), "namespace": "velero"}
    )


def test_recovery_decision_continues_or_fails() -> None:
    assert RecoveryDecision.continue_at("monitor").continue_from == "monitor"
    assert RecoveryDecision.fail_with("RECOVERY_AMBIGUOUS").fail == (
        "RECOVERY_AMBIGUOUS"
    )
    with pytest.raises(pydantic.ValidationError):
        RecoveryDecision()
    with pytest.raises(pydantic.ValidationError):
        RecoveryDecision(continue_from="monitor", fail="x")


def test_restore_observation_carries_its_kind() -> None:
    observation = VeleroRestoreObservation(
        namespace_present=False, restore_present=False
    )
    assert observation.kind is AgentOperationKind.VELERO_RESTORE


def test_deployment_busy_error_names_the_blocking_work() -> None:
    holder_id = uuid4()
    error = DeploymentBusyError(
        deployment_id=uuid4(),
        holder_kind="task",
        holder_id=holder_id,
        work="upgrade_instance",
    )
    assert error.error_code == "DEPLOYMENT_BUSY"
    assert f"task {holder_id} (upgrade_instance)" in str(error)
    assert error.error_metadata["holder_id"] == str(holder_id)


def test_agent_errors_have_their_codes() -> None:
    errors = [
        (AgentLeaseInvalidError(uuid4()), "AGENT_LEASE_INVALID"),
        (AgentProtocolMismatchError("1", None), "AGENT_PROTOCOL_MISMATCH"),
        (DeploymentScopeViolationError(), "DEPLOYMENT_SCOPE_VIOLATION"),
        (ComponentNotInVersionError("worker", uuid4()), "COMPONENT_NOT_IN_VERSION"),
        (RequiredSecretMissingError("db", "ns"), "REQUIRED_SECRET_MISSING"),
        (
            IncompatibleDriverActionError("setup", "actions.py", 3, "uses prefect"),
            "INCOMPATIBLE_DRIVER_ACTION",
        ),
    ]
    for error, code in errors:
        assert error.error_code == code
        assert str(error)
    assert "actions.py:3" in str(errors[-1][0])
