"""Decode API JSON without silently changing ambiguous or non-finite values."""

import json
import math
from typing import Any, NoReturn

from .types import ResponseLimitError

MAX_DEPTH = 96
MAX_CONTAINERS_AND_SEPARATORS = 65536
MAX_STREAM_NODES = 1 << 20


def _check_size(text: str) -> None:
    # A few megabytes can otherwise materialize millions of tiny objects.
    # Skip the scan when even counting punctuation in strings is safe.
    openings = text.count("[") + text.count("{")
    if openings <= MAX_DEPTH and openings + text.count(",") <= MAX_CONTAINERS_AND_SEPARATORS:
        return
    depth = size = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            size += 1
        elif char in "]}":
            depth -= 1
        elif char == ",":
            size += 1
        if depth > MAX_DEPTH or size > MAX_CONTAINERS_AND_SEPARATORS:
            raise ResponseLimitError("JSON structure exceeds the response limit.")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON object member.")
    return result


def _invalid_number(value: str) -> NoReturn:
    raise ValueError("Non-finite JSON number.")


def _number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _invalid_number(value)
    return number


def _nodes(value: Any, check_unicode: bool) -> int:
    if isinstance(value, dict):
        if check_unicode:
            for key in value:
                key.encode("utf-8")
        values = value.values()
    elif isinstance(value, list):
        values = value
    else:
        if check_unicode and isinstance(value, str):
            # JSON escapes can denote a lone surrogate even though UTF-8 cannot.
            value.encode("utf-8")
        return 1
    return 1 + sum(_nodes(child, check_unicode) for child in values)


class JsonBudget:
    """Limit the total number of JSON values before building typed events."""

    def __init__(self) -> None:
        self.remaining = MAX_STREAM_NODES


def loads(text: str, budget: JsonBudget | None = None) -> Any:
    _check_size(text)
    value = json.loads(
        text, object_pairs_hook=_object, parse_constant=_invalid_number, parse_float=_number
    )
    escaped = "\\u" in text
    if budget is not None or escaped:
        count = _nodes(value, escaped)
        if budget is not None:
            budget.remaining -= count
            if budget.remaining < 0:
                raise ResponseLimitError("Too many JSON values in the stream.")
    return value
