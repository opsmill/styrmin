"""The comparison of requests with limits in the values of one or several configurations (035)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, NamedTuple
from uuid import UUID

from styrmin_sdk.driver_format.context.resolvers import _merge_resource_requirements
from styrmin_sdk.driver_format.context.validation.resources.exceptions import (
    InvalidResourceQuantityError,
    ResourceRequestExceedsLimitError,
)
from styrmin_sdk.driver_format.context.validation.resources.quantity import iter_quantities, parse_quantity

if TYPE_CHECKING:
    from styrmin_sdk.driver_format.context.models.components import ProvenanceLevel
    from styrmin_sdk.driver_format.context.models.config import ResourceRequirements


class ResourceLevel(NamedTuple):
    """The ``resources`` that one configuration sets, with the source and the path of its values."""

    source: ProvenanceLevel
    path: str
    resources: ResourceRequirements | None


def check_requests_within_limits(
    levels: Sequence[ResourceLevel],
    *,
    component_name: str | None = None,
    deployment_id: UUID | None = None,
    deployment_name: str | None = None,
    skip_unreadable: bool = False,
    without_override: bool = False,
) -> None:
    """Refuse a request above the limit of the same resource in the merged values of ``levels``.

    The levels are merged as the values of a component are: in the order given, a later level
    wins, key by key.

    Args:
        levels: The configurations that set the values.
        component_name: The component that gets the values, named by the error.
        deployment_id: The deployment that holds the component, named by the error.
        deployment_name: The name of that deployment, named by the error.
        skip_unreadable: Leave out a resource whose request or limit cannot be read, instead of
            refusing it. A clone copies such values from its source.
        without_override: The values are those of the workloads that do not get the override.

    Raises:
        ResourceRequestExceedsLimitError: A request is above its limit.
        InvalidResourceQuantityError: A value to compare cannot be read.
    """
    provenance: dict[str, ProvenanceLevel] = {}
    merged = _merge_resource_requirements([(level.source, level.resources) for level in levels], provenance)
    if merged is None:
        return
    values = dict(iter_quantities(merged.model_dump()))
    # A later level overwrites the path, as it overwrites the value in the merge.
    paths = {
        (side, key): f"{level.path}.{side}.{key}"
        for level in levels
        if level.resources is not None
        for (side, key), _ in iter_quantities(level.resources.model_dump())
    }

    def amount(side: str, key: str) -> Decimal | None:
        value = values[side, key]
        try:
            return parse_quantity(value)
        except ValueError:
            if skip_unreadable:
                return None
            raise InvalidResourceQuantityError(
                path=paths[side, key],
                value=value,
                reason="it is not a Kubernetes quantity",
                deployment_id=deployment_id,
                deployment_name=deployment_name,
            ) from None

    for (side, key), request in values.items():
        limit = values.get(("limits", key))
        if side != "requests" or limit is None:
            continue
        requested = amount("requests", key)
        allowed = amount("limits", key)
        if requested is not None and allowed is not None and requested > allowed:
            raise ResourceRequestExceedsLimitError(
                resource=key.removeprefix("extended."),
                request=request,
                limit=limit,
                request_source=provenance[f"resources.requests.{key}"],
                limit_source=provenance[f"resources.limits.{key}"],
                component_name=component_name,
                deployment_id=deployment_id,
                deployment_name=deployment_name,
                without_override=without_override,
            )
