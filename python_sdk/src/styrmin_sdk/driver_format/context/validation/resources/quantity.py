"""The strict Kubernetes quantity parser and the rules of a submitted quantity (035).

``ResourceSpec`` loads stored configurations with a looser pattern, which stays as it is, so that a
stored value still loads (research.md, "Quantities are checked when written").
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import suppress
from decimal import Decimal
from typing import Any

from styrmin_sdk.driver_format.context.validation.resources.exceptions import InvalidResourceQuantityError

# The grammar of a Kubernetes quantity: a signed number, then a binary suffix, a decimal exponent
# or a decimal suffix.
_QUANTITY_RE = re.compile(
    r"(?P<number>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))"
    r"(?:(?P<binary>[KMGTPE])i|[eE](?P<exponent>[+-]?[0-9]+)|(?P<decimal>[numkMGTPE]))?"
)
_BINARY_SUFFIX_POWERS = {"K": 1, "M": 2, "G": 3, "T": 4, "P": 5, "E": 6}
_DECIMAL_SUFFIX_EXPONENTS = {"n": -9, "u": -6, "m": -3, "k": 3, "M": 6, "G": 9, "T": 12, "P": 15, "E": 18}

# ``400m`` of memory is 0.4 bytes, a likely typing mistake for ``400Mi`` or ``400M``.
_BYTE_RESOURCES = ("memory", "ephemeral_storage")
_FRACTION_SUFFIXES = ("n", "u", "m")
_RESERVED_EXTENDED_KEYS = ("extended.cpu", "extended.memory", "extended.ephemeral-storage")


def parse_quantity(value: str) -> Decimal:
    """Return the number that a Kubernetes quantity stands for.

    Raises:
        ValueError: ``value`` is not a quantity, or its number is too large to hold.
    """
    match = _QUANTITY_RE.fullmatch(value)
    if match is not None:
        with suppress(ArithmeticError):
            if match["binary"]:
                return Decimal(match["number"]) * 1024 ** _BINARY_SUFFIX_POWERS[match["binary"]]
            exponent = match["exponent"] or _DECIMAL_SUFFIX_EXPONENTS.get(match["decimal"], 0)
            return Decimal(f"{match['number']}e{exponent}")
    message = f"{value!r} is not a Kubernetes quantity"
    raise ValueError(message)


def iter_quantities(resources: object) -> Iterator[tuple[tuple[str, str], Any]]:
    """Yield ``((side, key), value)`` for each quantity that a raw ``resources`` block sets.

    ``side`` is ``requests`` or ``limits``. ``key`` is ``cpu``, ``memory``, ``ephemeral_storage``
    or ``extended.<resource name>``. A part of the block that is not a mapping yields nothing,
    because the model validation refuses it.
    """
    if not isinstance(resources, Mapping):
        return
    for side in ("requests", "limits"):
        spec = resources.get(side)
        if not isinstance(spec, Mapping):
            continue
        for key in ("cpu", "memory", "ephemeral_storage"):
            if spec.get(key) is not None:
                yield (side, key), spec[key]
        extended = spec.get("extended")
        if isinstance(extended, Mapping):
            for name, value in extended.items():
                yield (side, f"extended.{name}"), value


def _broken_rule(key: str, value: object) -> str | None:
    if key in _RESERVED_EXTENDED_KEYS:
        return "extended takes no cpu, memory or ephemeral-storage, which have their own fields"
    if not isinstance(value, str):
        return "a quantity is a string, such as '1' or '512Mi'"
    try:
        quantity = parse_quantity(value)
    except ValueError:
        return "it is not a Kubernetes quantity, such as 500m, 2 or 1Gi"
    if quantity <= 0:
        return "a quantity is greater than zero"
    if key in _BYTE_RESOURCES and value.endswith(_FRACTION_SUFFIXES):
        return f"{key} takes no suffix n, u or m: write Mi or M for megabytes"
    if key.startswith("extended.") and quantity != quantity.to_integral_value():
        return "an extended resource takes a whole number, such as 1"
    return None


def check_quantities(resources: object, *, path: str) -> None:
    """Refuse the first quantity of a submitted ``resources`` block that breaks a write rule.

    Raises:
        InvalidResourceQuantityError: names ``<path>.<side>.<key>`` and the value.
    """
    for (side, key), value in iter_quantities(resources):
        if (reason := _broken_rule(key, value)) is not None:
            raise InvalidResourceQuantityError(path=f"{path}.{side}.{key}", value=value, reason=reason)
