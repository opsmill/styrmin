"""Strict checks for config dicts sent through a generated GraphQL input model.

The generated input models ignore unknown keys, so under full replacement a
misspelled key would be dropped and the stored value it meant to keep removed.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Any, get_args, get_origin

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pydantic.fields import FieldInfo


def _find_class[T](annotation: object, base: type[T]) -> type[T] | None:
    """Return the subclass of *base* inside an annotation such as ``X | None`` or ``list[X]``."""
    origin = get_origin(annotation)
    if origin is None:
        return annotation if isinstance(annotation, type) and issubclass(annotation, base) else None
    if origin is dict:
        return None
    return next((found for arg in get_args(annotation) if (found := _find_class(arg, base)) is not None), None)


def _fields_by_key(model: type[BaseModel]) -> dict[str, FieldInfo]:
    """Map every field name and alias of *model* to its field."""
    fields: dict[str, FieldInfo] = {}
    for name, field in model.model_fields.items():
        fields[name] = field
        if field.alias:
            fields[field.alias] = field
    return fields


def _takes_list(annotation: object) -> bool:
    """Whether a field annotated ``list[X]`` or ``list[X] | None`` holds a list."""
    return get_origin(annotation) is list or any(get_origin(arg) is list for arg in get_args(annotation))


def _key_problems(model: type[BaseModel], data: object, path: str) -> Iterator[tuple[str, str | None]]:
    """Walk *data* as *model* reads it, at any depth.

    Yields ``(path, None)`` for an unknown key, and ``(name path, alias path)`` for a field
    written under its name and its alias, of which the model keeps one. A value of the wrong
    shape is not walked: the model refuses it for its type.
    """
    if isinstance(data, list):
        for i, item in enumerate(data):
            yield from _key_problems(model, item, f"{path}[{i}]")
        return
    if not isinstance(data, dict):
        return
    prefix = f"{path}." if path else ""
    for name, field in model.model_fields.items():
        if field.alias and field.alias != name and name in data and field.alias in data:
            yield f"{prefix}{name}", f"{prefix}{field.alias}"
    fields = _fields_by_key(model)
    for key, value in data.items():
        field = fields.get(str(key))
        if field is None:
            yield f"{prefix}{key}", None
            continue
        nested = _find_class(field.annotation, BaseModel)
        if nested is not None and isinstance(value, list) == _takes_list(field.annotation):
            yield from _key_problems(nested, value, f"{prefix}{key}")


def unknown_key_paths(model: type[BaseModel], data: object, path: str = "") -> list[str]:
    """Paths of the keys of *data* that are neither a field name nor an alias of *model*, at any depth."""
    return [found for found, alias_path in _key_problems(model, data, path) if alias_path is None]


def validate_input_strict(
    model: type[BaseModel],
    data: Any,  # noqa: ANN401
    *,
    path: str = "",
    refuse_both_names: bool = False,
) -> None:
    """Refuse the keys of *data* that *model* would drop without an error.

    Args:
        model: The input model that reads *data*.
        data: The config, as the user wrote it.
        path: Where *data* sits in what the user wrote. Every reported path starts with it.
        refuse_both_names: Also refuse a field written under both its name and its alias.

    Raises:
        ValueError: Naming the path of every unknown key (``dedicated_ingress.servce``), or the
            two paths of a field written under both names.
    """
    problems = list(_key_problems(model, data, path))
    unknown = [found for found, alias_path in problems if alias_path is None]
    if unknown:
        subject = f"{path} has unknown keys" if path else "Unknown config key(s)"
        raise ValueError(f"{subject}: {', '.join(unknown)}")
    if refuse_both_names and problems:
        name_path, alias_path = problems[0]
        raise ValueError(f"{name_path} and {alias_path} are both set: keep one")


def _enum_key(value: str) -> str:
    return value.replace("_", "").upper()


def _field_value_with_enum_names(field: FieldInfo | None, value: object) -> object:
    if field is None:
        return value
    if (nested := _find_class(field.annotation, BaseModel)) is not None:
        return to_graphql_enum_names(nested, value)
    enum = _find_class(field.annotation, Enum)
    if enum is None or not isinstance(value, str):
        return value
    return next((member.value for member in enum if _enum_key(member.value) == _enum_key(value)), value)


def to_graphql_enum_names(model: type[BaseModel], data: Any) -> Any:  # noqa: ANN401
    """Return *data* with stored enum values (``http``, ``NoSchedule``) replaced by GraphQL names (``HTTP``, ``NO_SCHEDULE``).

    A config read back from the API holds the stored values, which the input models refuse.
    """
    if isinstance(data, list):
        return [to_graphql_enum_names(model, item) for item in data]
    if not isinstance(data, dict):
        return data
    fields = _fields_by_key(model)
    return {key: _field_value_with_enum_names(fields.get(key), value) for key, value in data.items()}
