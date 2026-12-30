"""``ComponentConfigInput.resources``: the server stores no override without a quantity (035)."""

from __future__ import annotations

from typing import Any

import pytest

from styrmin_backend.api.definitions.config.inputs import (
    ResourceRequirementsInput,
    ResourceSpecInput,
)
from styrmin_backend.api.definitions.deployment.inputs import (
    ComponentConfigInput,
    DeploymentConfigInput,
    deployment_config_input_to_dict,
)


def _stored_block(resources: ResourceRequirementsInput | None) -> dict[str, Any]:
    component = ComponentConfigInput(name="server", resources=resources)
    config = DeploymentConfigInput(components=[component])
    return deployment_config_input_to_dict(config)["components"]["server"]


@pytest.mark.parametrize(
    "resources",
    [
        None,
        ResourceRequirementsInput(),
        ResourceRequirementsInput(
            requests=ResourceSpecInput(), limits=ResourceSpecInput()
        ),
        ResourceRequirementsInput(limits=ResourceSpecInput(extended={})),
    ],
    ids=["null", "empty", "empty-sides", "empty-extended"],
)
def test_override_without_a_quantity_is_not_stored(
    resources: ResourceRequirementsInput | None,
) -> None:
    assert _stored_block(resources) == {}


@pytest.mark.parametrize(
    ("limits", "stored"),
    [
        (ResourceSpecInput(memory="32Gi"), {"memory": "32Gi"}),
        (
            ResourceSpecInput(extended={"nvidia.com/gpu": "1"}),
            {"extended": {"nvidia.com/gpu": "1"}},
        ),
        # Not a map: it is kept, so that validation refuses it instead of clearing the override.
        (ResourceSpecInput(extended=[]), {"extended": []}),
    ],
    ids=["memory", "extended", "extended-not-a-map"],
)
def test_override_with_a_value_is_stored(
    limits: ResourceSpecInput, stored: dict[str, Any]
) -> None:
    block = _stored_block(ResourceRequirementsInput(limits=limits))

    assert block == {"resources": {"limits": stored}}
