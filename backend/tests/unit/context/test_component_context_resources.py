"""``ComponentContext.resource_override``: present only when a resource override is applied (035).

The agent reads the presence of the key, so it stays when no other level sets a value.
"""

from __future__ import annotations

from typing import Any

import pytest

from styrmin_backend.context.models.components import (
    ComponentContext,
    ResolvedComponentResourceOverride,
)
from styrmin_backend.context.models.config import ResourceRequirements, ResourceSpec

_SERVER: dict[str, Any] = {
    "config": {"identifier": {"label": {"app": "server"}}},
    "name": "server",
    "enabled": True,
}


@pytest.mark.parametrize("mode", ["python", "json"])
def test_component_without_applied_override_dumps_without_the_key(mode: str) -> None:
    component = ComponentContext.model_validate(_SERVER)

    assert "resource_override" not in component.model_dump(mode=mode)


@pytest.mark.parametrize("mode", ["python", "json"])
def test_applied_override_without_another_value_keeps_the_key(mode: str) -> None:
    component = ComponentContext.model_validate({**_SERVER, "resource_override": {}})

    dumped = component.model_dump(mode=mode)["resource_override"]
    assert dumped == {"values_without_override": None}


def test_values_without_override_survive_a_stored_context_round_trip() -> None:
    override = ResolvedComponentResourceOverride(
        values_without_override=ResourceRequirements(requests=ResourceSpec(cpu="100m"))
    )
    component = ComponentContext.model_validate(
        {**_SERVER, "resource_override": override}
    )

    restored = ComponentContext.model_validate(component.model_dump(mode="json"))

    assert restored.resource_override == override
