"""Execution of Python functions registered for a Gemini request."""

import asyncio
import inspect
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple, cast

from pydantic import TypeAdapter

from . import types

logger = logging.getLogger(__name__)

MAX_CALLS_PER_TURN = 128


class _Function(NamedTuple):
    adapter: TypeAdapter[Any]
    is_async: bool


_FunctionMap = Mapping[str, _Function]


def _function_adapter(
    tool: Callable[..., Any], *, allow_async: bool = False
) -> _Function:
    is_async = inspect.iscoroutinefunction(tool)
    if not allow_async and is_async:
        raise ValueError(
            f"Coroutine function {tool.__name__} cannot be called synchronously."
        )
    # TypeAdapter also supports callables, beyond the type forms in its signature.
    return _Function(TypeAdapter(cast(Any, tool)), is_async)


def prepare(
    tools: types.Tools,
    options: types.AutomaticFunctionCallingConfig | None,
    *,
    allow_async: bool = False,
) -> tuple[int, dict[str, _Function]] | None:
    """Return the turn limit and registered functions, or None for manual use."""
    limit = options.get("maximum_remote_calls") if options else None
    if limit is None:
        limit = types.DEFAULT_MAX_REMOTE_CALLS
    if type(limit) is not int:
        raise ValueError("maximum_remote_calls must be an integer.")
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

    functions: dict[str, _Function] = {}
    for tool in tools:
        if inspect.isfunction(tool) or inspect.ismethod(tool):
            if tool.__name__ in functions:
                raise ValueError(f"Duplicate Gemini function name {tool.__name__!r}.")
            functions[tool.__name__] = _function_adapter(tool, allow_async=allow_async)
    return (limit, functions) if functions else None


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
    content: types.Content, functions: _FunctionMap
) -> list[tuple[types.FunctionCall, _Function]]:
    """Resolve the whole batch before invoking the first function."""
    calls = []
    ids = set()
    for part in content.parts or ():
        call = part.function_call
        if call is None:
            continue
        # Fragmented arguments remain available to the caller. A complete
        # zero-argument call can omit args.
        if (
            part.thought or not call.name or call.will_continue or call.partial_args is not None
            or ("args" in call.model_fields_set and call.args is None)
        ):
            return []
        if any(value is not None for value in (
            part.text, part.inline_data, part.file_data, part.function_response,
            part.executable_code, part.code_execution_result, part.tool_call, part.tool_response,
        )):
            raise types.StreamError("Ambiguous Gemini function-call part.")
        if len(calls) >= MAX_CALLS_PER_TURN:
            raise types.ResponseLimitError("Too many automatic Gemini function calls.")
        if call.name not in functions:
            raise types.StreamError(f"Unregistered Gemini function {call.name!r}.")
        if call.id is not None:
            if not call.id or call.id in ids:
                raise types.StreamError("Invalid or duplicate Gemini function call ID.")
            ids.add(call.id)
        calls.append((call, functions[call.name]))
    return calls


def response_parts(
    content: types.Content, functions: _FunctionMap
) -> list[types.Part]:
    """Execute the requested functions in order and preserve their call IDs."""
    parts = []
    for call, function in _completed_calls(content, functions):
        try:
            # A callable TypeAdapter validates the declared arguments and invokes
            # the function. JSON mode also handles encoded dates and UUIDs.
            arguments = json.dumps(_normalize_numbers(call.args or {}))
            result = function.adapter.validate_json(arguments, strict=True)
            payload = {"result": result}
        except Exception as exc:
            payload = {"error": str(exc)}
        parts.append(_reply(call, payload))
    return parts


async def response_parts_async(
    content: types.Content, functions: _FunctionMap
) -> list[types.Part]:
    """Run tools in call order without blocking the event loop on sync functions."""
    parts = []
    for call, function in _completed_calls(content, functions):
        try:
            # Create and await a coroutine on the same loop. Cancellation of
            # a worker thread must not leave an unawaited coroutine behind.
            arguments = json.dumps(_normalize_numbers(call.args or {}))
            validate = function.adapter.validate_json
            if function.is_async:
                result = await validate(arguments, strict=True)
            else:
                result = await asyncio.to_thread(validate, arguments, strict=True)
                if inspect.isawaitable(result):
                    result = await result
            payload = {"result": result}
        except Exception as exc:
            payload = {"error": str(exc)}
        parts.append(_reply(call, payload))
    return parts
