"""``ComponentConfigBlock.resources``: the stored resource override (035, data-model.md).

An override that holds no quantity is left out of a dump, so the driver context of a
deployment without an override stays as it was before the key existed.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from styrmin_backend.context.models.config import ComponentConfigBlock
from styrmin_backend.context.resolvers import resolve_global_context

from .test_component_context_replicas import _component, _context_input


def test_override_dumps_with_the_same_values() -> None:
    resources = {
        "requests": {
            "cpu": "16",
            "memory": "32Gi",
            "ephemeral_storage": None,
            "extended": {},
        },
        "limits": {
            "cpu": None,
            "memory": "32Gi",
            "ephemeral_storage": "10Gi",
            "extended": {"nvidia.com/gpu": "1"},
        },
    }

    block = ComponentConfigBlock.model_validate({"resources": resources})

    assert block.model_dump()["resources"] == resources


@pytest.mark.parametrize(
    "resources",
    [
        {"requests": {"cpu": "500m"}},
        {"limits": {"memory": "32Gi"}},
        {"requests": {}, "limits": {"ephemeral_storage": "10Gi"}},
        {"limits": {"extended": {"nvidia.com/gpu": "1"}}},
    ],
    ids=["cpu", "memory", "ephemeral-storage", "extended"],
)
def test_one_quantity_keeps_the_override(resources: dict[str, Any]) -> None:
    block = ComponentConfigBlock.model_validate({"resources": resources})

    assert block.model_dump(mode="json", exclude_unset=True) == {"resources": resources}


@pytest.mark.parametrize("mode", ["python", "json"])
@pytest.mark.parametrize(
    "block",
    [
        {},
        {"resources": None},
        {"resources": {}},
        {"resources": {"requests": None, "limits": None}},
        {"resources": {"requests": {}, "limits": {}}},
        {"resources": {"limits": {"extended": {}}}},
    ],
    ids=["absent", "null", "empty", "null-sides", "empty-sides", "empty-extended"],
)
def test_override_without_a_quantity_is_left_out(
    block: dict[str, Any], mode: str
) -> None:
    parsed = ComponentConfigBlock.model_validate(block)

    assert parsed.resources is None
    assert "resources" not in parsed.model_dump(mode=mode)


def test_driver_context_of_an_empty_override_has_no_key() -> None:
    context = resolve_global_context(
        context_input=_context_input(
            _component("server"),
            deployment_config={
                "components": {"server": {"resources": {"requests": {}, "limits": {}}}}
            },
        )
    )

    dumped = context.model_dump(mode="json")
    for config in (dumped["deployment"]["config"], dumped["instance"]["config"]):
        assert "resources" not in config["components"]["server"]


@pytest.mark.parametrize(
    ("block", "location"),
    [
        ({"resource": {}}, ("resource",)),
        ({"resources": {"limts": {}}}, ("resources", "limts")),
        ({"resources": {"requests": {"cpus": "1"}}}, ("resources", "requests", "cpus")),
        (
            {"resources": {"limits": {"memroy": "1Gi"}}},
            ("resources", "limits", "memroy"),
        ),
    ],
    ids=["block", "resources", "requests", "limits"],
)
def test_unknown_key_is_refused(
    block: dict[str, Any], location: tuple[str, ...]
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        ComponentConfigBlock.model_validate(block)

    errors = [(error["type"], error["loc"]) for error in exc_info.value.errors()]
    assert errors == [("extra_forbidden", location)]
