from tests.helpers.external_dependencies import is_refusing


def test_the_guard_is_on_in_unit_tests() -> None:
    assert is_refusing()
