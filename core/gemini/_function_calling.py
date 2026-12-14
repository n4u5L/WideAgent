"""Execution of Python functions registered for a Gemini request."""

import asyncio
import inspect
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import TypeAdapter

from . import types

logger = logging.getLogger(__name__)

_FunctionMap = Mapping[str, TypeAdapter[Any]]


def _function_adapter(
    tool: Callable[..., Any], *, allow_async: bool = False
) -> TypeAdapter[Any]:
    if not (inspect.isfunction(tool) or inspect.ismethod(tool)):
        raise ValueError("Expected a tool specification, function or bound method.")
    if not allow_async and inspect.iscoroutinefunction(tool):
        raise ValueError(
            f"Coroutine function {tool.__name__} cannot be called synchronously."
        )
    return TypeAdapter(tool)


def prepare(
    config: types.GenerateContentConfig | None, *, allow_async: bool = False
) -> tuple[int, dict[str, TypeAdapter[Any]]] | None:
    """Return the turn limit and registered functions, or None for manual use."""
    options = config.automatic_function_calling if config else None
    limit = options.maximum_remote_calls if options else None
    if limit is None:
        limit = types.DEFAULT_MAX_REMOTE_CALLS
    if limit <= 0:
        logger.warning("A nonpositive maximum_remote_calls disables automatic calling.")
        return None
    if options and options.disable:
        return None

    tools = config.tools if config and config.tools else []
    manual = [
        i
        for i, tool in enumerate(tools)
        if isinstance(tool, types.Tool)
        and (tool.function_declarations or tool.mcp_servers)
    ]
    if manual:
        if len(manual) != len(tools):
            logger.warning(
                "Tools at indices %s disable automatic function calling.", manual
            )
        return None

    functions: dict[str, TypeAdapter[Any]] = {}
    for tool in tools:
        if isinstance(tool, types.Tool):
            continue
        functions[tool.__name__] = _function_adapter(tool, allow_async=allow_async)
    return limit, functions


def _normalize_numbers(value: Any) -> Any:
    """Gemini can represent integer arguments as whole-valued JSON floats."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    return value


def response_parts(
    calls: list[types.FunctionCall], functions: _FunctionMap
) -> list[types.Part]:
    """Execute the requested functions in order and preserve their call IDs."""
    parts = []
    for call in calls:
        if call.name is None or call.args is None:
            continue
        function = functions[call.name]
        try:
            # A callable TypeAdapter validates the declared arguments and invokes
            # the function. JSON mode also handles encoded dates and UUIDs.
            arguments = json.dumps(_normalize_numbers(call.args))
            result = function.validate_json(arguments, strict=True)
            payload = {"result": result}
        except Exception as exc:
            payload = {"error": str(exc)}
        reply = types.FunctionResponse(id=call.id, name=call.name, response=payload)
        parts.append(types.Part(function_response=reply))
    return parts


def get_function_response_parts(
    response: types.GenerateContentResponse, function_map: _FunctionMap
) -> list[types.Part]:
    """Answer the first candidate's function calls in a full response or event."""
    return response_parts(response.function_calls or [], function_map)


async def get_function_response_parts_async(
    response: types.GenerateContentResponse, function_map: _FunctionMap
) -> list[types.Part]:
    """Run tools in call order without blocking the event loop on sync functions."""
    parts = []
    for call in response.function_calls or ():
        if call.name is None:
            continue
        function = function_map[call.name]
        try:
            # The adapter invokes the function. For an async tool this creates
            # a coroutine whose body runs on the caller's event loop.
            arguments = json.dumps(_normalize_numbers(call.args or {}))
            result = await asyncio.to_thread(
                function.validate_json, arguments, strict=True
            )
            if inspect.isawaitable(result):
                result = await result
            payload = {"result": result}
        except Exception as exc:
            payload = {"error": str(exc)}
        reply = types.FunctionResponse(id=call.id, name=call.name, response=payload)
        parts.append(types.Part(function_response=reply))
    return parts
