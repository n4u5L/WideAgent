"""Execution of Python functions registered for a Gemini request."""

import asyncio
import inspect
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any, cast

from pydantic import TypeAdapter

from . import types

logger = logging.getLogger(__name__)

_FunctionMap = Mapping[str, TypeAdapter[Any]]


def _function_adapter(
    tool: Callable[..., Any], *, allow_async: bool = False
) -> TypeAdapter[Any]:
    if not allow_async and inspect.iscoroutinefunction(tool):
        raise ValueError(
            f"Coroutine function {tool.__name__} cannot be called synchronously."
        )
    # TypeAdapter also supports callables, beyond the type forms in its signature.
    return TypeAdapter(cast(Any, tool))


def prepare(
    tools: types.Tools,
    options: types.AutomaticFunctionCallingConfig | None,
    *,
    allow_async: bool = False,
) -> tuple[int, dict[str, TypeAdapter[Any]]] | None:
    """Return the turn limit and registered functions, or None for manual use."""
    limit = options.get("maximum_remote_calls") if options else None
    if limit is None:
        limit = types.DEFAULT_MAX_REMOTE_CALLS
    if limit <= 0:
        logger.warning("A nonpositive maximum_remote_calls disables automatic calling.")
        return None
    if options and options.get("disable"):
        return None

    manual = [
        i
        for i, tool in enumerate(tools)
        if isinstance(tool, dict)
        and (tool.get("function_declarations") or tool.get("mcp_servers"))
    ]
    if manual:
        if len(manual) != len(tools):
            logger.warning(
                "Tools at indices %s disable automatic function calling.", manual
            )
        return None

    functions: dict[str, TypeAdapter[Any]] = {}
    for tool in tools:
        if inspect.isfunction(tool) or inspect.ismethod(tool):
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


def _reply(call: types.FunctionCall, payload: dict[str, Any]) -> types.Part:
    reply = types.FunctionResponse(name=call.name, response=payload)
    if call.id is not None:
        reply.id = call.id
    return types.Part(function_response=reply)


def _completed_calls(
    contents: list[types.Content], finish_reason: str | None, functions: _FunctionMap
) -> list[tuple[types.FunctionCall, TypeAdapter[Any]]]:
    """Only automatically execute a complete candidate, never a partial batch."""
    if finish_reason != "STOP":
        return []
    calls = []
    for content in contents:
        for part in content.parts or ():
            if not isinstance(part, types.Part) or part.function_call is None:
                continue
            call = part.function_call
            # Leave fragmented arguments for the caller, including the last
            # fragment. An absent args on a complete zero-argument call is valid.
            if (
                not isinstance(call, types.FunctionCall)
                or not isinstance(call.name, str)
                or call.will_continue
                or call.partial_args is not None
                or (call.args is not None and not isinstance(call.args, dict))
            ):
                return []
            # Resolve the whole batch before running the first tool.
            calls.append((call, functions[call.name]))
    return calls


def response_parts(
    contents: list[types.Content], finish_reason: str | None, functions: _FunctionMap
) -> list[types.Part]:
    """Execute the requested functions in order and preserve their call IDs."""
    parts = []
    for call, function in _completed_calls(contents, finish_reason, functions):
        try:
            # A callable TypeAdapter validates the declared arguments and invokes
            # the function. JSON mode also handles encoded dates and UUIDs.
            arguments = json.dumps(_normalize_numbers(call.args or {}))
            result = function.validate_json(arguments, strict=True)
            payload = {"result": result}
        except Exception as exc:
            payload = {"error": str(exc)}
        parts.append(_reply(call, payload))
    return parts


async def response_parts_async(
    contents: list[types.Content], finish_reason: str | None, functions: _FunctionMap
) -> list[types.Part]:
    """Run tools in call order without blocking the event loop on sync functions."""
    parts = []
    for call, function in _completed_calls(contents, finish_reason, functions):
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
        parts.append(_reply(call, payload))
    return parts
