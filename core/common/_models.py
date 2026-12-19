"""Construct nested API results without validating the entire response."""

from datetime import datetime
from enum import Enum
from types import UnionType
from typing import Annotated, Any, TypeVar, Union, get_args, get_origin

from pydantic import ConfigDict, TypeAdapter, ValidationError

from .types import ApiModel

_ModelT = TypeVar("_ModelT", bound=ApiModel)
_DATETIME = TypeAdapter(datetime)
_BASE64 = TypeAdapter(bytes, config=ConfigDict(val_json_bytes="base64"))


def construct_model(model: type[_ModelT], data: dict[str, Any]) -> _ModelT:
    """Honor defaults, aliases and explicit nulls while tolerating missing fields."""
    remaining = data.copy()
    values: dict[str, Any] = {}
    fields_set = set()
    for name, field in model.model_fields.items():
        key = field.alias if field.alias in remaining else name
        if key in remaining:
            fields_set.add(name)
            values[name] = _construct_value(field.annotation, remaining.pop(key))
        elif field.is_required():
            values[name] = None

    if remaining.keys() & fields_set:
        raise ValueError("Both the name and alias of a field were supplied.")
    # Never unpack server-supplied extra keys as model_construct arguments.
    result = model.model_construct(_fields_set=fields_set, **values)
    if remaining and result.model_extra is not None:
        result.model_extra.update(remaining)
        result.model_fields_set.update(remaining)
    return result


def _construct_value(annotation: Any, value: Any) -> Any:
    if value is None or annotation is Any:
        return value
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        return _construct_value(args[0], value)
    if origin in (UnionType, Union):
        if type(value) in args:
            return value
        for variant in args:
            if variant is not type(None):
                converted = _construct_value(variant, value)
                if converted is not value:
                    return converted
    elif origin is list and isinstance(value, list) and args:
        return [_construct_value(args[0], item) for item in value]
    elif origin is dict and isinstance(value, dict) and args and args[1] is not Any:
        return {key: _construct_value(args[1], item) for key, item in value.items()}
    elif isinstance(annotation, type):
        if issubclass(annotation, ApiModel) and isinstance(value, dict):
            return construct_model(annotation, value)
        if annotation is float and type(value) is int:
            try:
                number = float(value)
            except OverflowError:
                return value
            return number if number == value else value
        if annotation in (bytes, datetime):
            adapter = _BASE64 if annotation is bytes else _DATETIME
            try:
                return adapter.validate_python(value)
            except ValidationError:
                return value
        if issubclass(annotation, Enum) and isinstance(value, str):
            try:
                return annotation(value)
            except ValueError:
                return value
    return value
