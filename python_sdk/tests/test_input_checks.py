"""The input checks walk lists of nested inputs, which ``UpdateClusterInput`` no longer has (#482)."""

from typing import Any

import pytest
from styrmin_sdk import _input_checks  # noqa: PLC2701 — intentionally testing a private helper
from styrmin_sdk.models import DeploymentConfigInput, SchedulingInput, UpdateDeploymentInput


def test_validate_input_strict_names_an_unknown_key_inside_a_list() -> None:
    with pytest.raises(ValueError, match=r"tolerations\[0\]\.operatr"):
        _input_checks.validate_input_strict(SchedulingInput, {"tolerations": [{"key": "x", "operatr": "Exists"}]})


def test_validate_input_strict_starts_every_path_with_the_given_one() -> None:
    config = {
        "components": [
            {"name": "server"},
            {"name": "database", "resources": {"limts": {}}, "scheduling": {}},
        ]
    }

    with pytest.raises(ValueError, match="unknown keys") as exc:
        _input_checks.validate_input_strict(DeploymentConfigInput, config, path="spec.config")

    assert str(exc.value) == (
        "spec.config has unknown keys: spec.config.components[1].resources.limts, spec.config.components[1].scheduling"
    )


@pytest.mark.parametrize(
    ("config", "names"),
    [
        ({"env_vars": [], "envVars": []}, ("spec.config.env_vars", "spec.config.envVars")),
        (
            {
                "components": [
                    {"name": "a", "resources": {"limits": {"ephemeral_storage": "1Gi", "ephemeralStorage": "2Gi"}}}
                ]
            },
            (
                "spec.config.components[0].resources.limits.ephemeral_storage",
                "spec.config.components[0].resources.limits.ephemeralStorage",
            ),
        ),
    ],
    ids=["top_level", "nested"],
)
def test_validate_input_strict_refuses_a_field_written_under_both_names(
    config: dict[str, Any], names: tuple[str, str]
) -> None:
    with pytest.raises(ValueError, match="both set") as exc:
        _input_checks.validate_input_strict(DeploymentConfigInput, config, path="spec.config", refuse_both_names=True)

    assert str(exc.value) == f"{names[0]} and {names[1]} are both set: keep one"
    # A caller that does not ask for it, such as `clusters update`, keeps the earlier behavior.
    _input_checks.validate_input_strict(DeploymentConfigInput, config)


def test_validate_input_strict_accepts_the_keys_of_free_json_fields() -> None:
    term = {"topology_key": "zone", "label_selector": {"match_labels": {"any/key": "x"}}}
    config = {
        "components": [{"name": "server", "resources": {"limits": {"extended": {"nvidia.com/gpu": "1"}}}}],
        "dedicated_ingress": {"service": {"annotations": {"any/key": "x"}}},
        "scheduling": {"pod_affinity": {"preferred": [{"weight": 1, "term": term}]}},
        "parameters": [{"name": "p", "value": {"any_key": 1}}],
    }

    _input_checks.validate_input_strict(UpdateDeploymentInput, config, path="spec.config", refuse_both_names=True)


@pytest.mark.parametrize(
    "config",
    [
        {"env_vars": {"LOG_LEVEL": "debug"}},
        {"components": {"server": {"replicas": 2}}},
        {"scheduling": [{"resources": {}}]},
    ],
    ids=["map_for_env_vars", "map_for_components", "list_for_a_model"],
)
def test_validate_input_strict_leaves_a_value_of_the_wrong_shape_to_the_model(config: dict[str, Any]) -> None:
    """The keys of a map written where a list belongs are not unknown keys: the model names the type."""
    _input_checks.validate_input_strict(DeploymentConfigInput, config, path="spec.config")


def test_to_graphql_enum_names_converts_enum_values_inside_a_list() -> None:
    converted = _input_checks.to_graphql_enum_names(
        SchedulingInput,
        {
            "tolerations": [{"key": "dedicated", "operator": "Exists", "effect": "NoSchedule"}],
            "topology_spread_constraints": [
                {"max_skew": 1, "topology_key": "zone", "when_unsatisfiable": "DoNotSchedule"}
            ],
        },
    )

    assert converted["tolerations"] == [{"key": "dedicated", "operator": "EXISTS", "effect": "NO_SCHEDULE"}]
    assert converted["topology_spread_constraints"][0]["when_unsatisfiable"] == "DO_NOT_SCHEDULE"
