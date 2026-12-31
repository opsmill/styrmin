"""The strict quantity parser of the resource write checks (035 T026, research.md).

The accepted and refused values were checked with ``kubectl set resources --local`` 1.36.1.
kubectl also reads ``.``, ``+``, ``-`` and ``Gi`` as zero. The parser refuses them, because the
quantity grammar asks for a digit.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from styrmin_sdk.driver_format.context.validation.resources.quantity import (
    parse_quantity,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", "1"),
        ("0", "0"),
        ("-1", "-1"),
        ("+1", "1"),
        ("0.5", "0.5"),
        (".5", "0.5"),
        ("5.", "5"),
        ("00001", "1"),
        ("0.0001", "0.0001"),
        ("1n", "1e-9"),
        ("1u", "1e-6"),
        ("100m", "0.1"),
        ("1k", "1e3"),
        ("1M", "1e6"),
        ("1G", "1e9"),
        ("1T", "1e12"),
        ("1P", "1e15"),
        ("1E", "1e18"),
        ("1Ki", "1024"),
        ("1Mi", "1048576"),
        ("1Gi", "1073741824"),
        ("2.5Gi", "2684354560"),
        ("1Ti", "1099511627776"),
        ("1Pi", "1125899906842624"),
        ("1Ei", "1152921504606846976"),
        ("1e3", "1000"),
        ("1E3", "1000"),
        ("1e+3", "1000"),
        ("1e-3", "0.001"),
        ("1.5e3", "1500"),
    ],
)
def test_reads_a_quantity(value: str, expected: str) -> None:
    assert parse_quantity(value) == Decimal(expected)


@pytest.mark.parametrize(
    "value",
    [
        "",
        " 1",
        "1 ",
        "1\n",
        "1 Gi",
        "abc",
        ".",
        "+",
        "-",
        "Gi",
        "1..5",
        "1,5",
        "1_000",
        "0x10",
        "\u0661",
        "1K",
        "1ki",
        "1mi",
        "1g",
        "1gi",
        "1ei",
        "2Gib",
        "1e",
        "1e3.5",
        "1e3Gi",
        "1e1000000000000000000",
    ],
)
def test_refuses_a_value_that_is_not_a_quantity(value: str) -> None:
    with pytest.raises(ValueError, match="is not a Kubernetes quantity"):
        parse_quantity(value)


def test_compares_across_unit_forms() -> None:
    assert parse_quantity("1000m") == parse_quantity("1") == parse_quantity("1e0")
    assert parse_quantity("1Gi") > parse_quantity("1G")
