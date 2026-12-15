"""Build OpenAI request paths and JSON bodies for both clients."""

import inspect
import json
from collections.abc import Iterable
from typing import Any, cast
from urllib.parse import quote

from pydantic import BaseModel, TypeAdapter

from . import types
from ._api_client import CODEX_MODELS_PATH


def prepare_get_model(
    model: str, params: types.GetModelParams | None
) -> tuple[str, types.HttpOptionsInput | None]:
    if not isinstance(model, str) or not model.strip() or model in (".", ".."):
        raise ValueError("A valid model ID is required.")
    # httpx2 accepts a whole path. Escape this ID as one segment, even for "org/id".
    path = f"models/{quote(model, safe=':')}"
    return path, params.get("http_options") if params else None


def prepare_list_models(
    params: types.ListModelsParams | None,
) -> tuple[str, dict[str, str], types.HttpOptionsInput | None]:
    if not params:
        return "models", {}, None
    endpoint = params.get("endpoint", "models")
    if endpoint not in ("models", "codex"):
        raise ValueError("Expected endpoint 'models' or 'codex'.")
    path = CODEX_MODELS_PATH if endpoint == "codex" else "models"
    query = {}
    version = params.get("client_version")
    if version is not None:
        if not version.strip():
            raise ValueError("client_version cannot be blank.")
        query["client_version"] = version
    catalog_format = params.get("format")
    if catalog_format is not None:
        query["format"] = catalog_format
    return path, query, params.get("http_options")


_PostRequest = tuple[str, dict[str, object], types.HttpOptionsInput | None]
_HISTORY = TypeAdapter(list[Any])


def _history(
    items: Iterable[object],
    model_type: type[types.ResponseOutputItem] | type[types.ChatCompletionMessage],
) -> list[dict[str, Any]]:
    """Dump mixed dictionaries and models, including nested content and tool calls.

    Use each object's own serializer without validating it as a request again.
    Explicit nulls and extra fields survive, omitted response fields stay omitted.
    """
    # Both dicts and Pydantic models are themselves iterable. Treat one as a
    # single item, and keep response envelopes (including HTTP headers) out.
    if isinstance(items, (dict, BaseModel)):
        items = [items]
    elif not isinstance(items, list):
        items = list(items)
    if any(not isinstance(item, (dict, model_type)) for item in items):
        raise TypeError(f"Expected dictionaries or {model_type.__name__} objects.")
    history = _HISTORY.dump_python(
        items, mode="json", by_alias=True, exclude_unset=True
    )
    if model_type is types.ChatCompletionMessage:
        # A chat request references prior audio by ID. Citations belong only
        # to the generated message. Leave explicit request dictionaries alone.
        for item, message in zip(items, history):
            if isinstance(item, types.ChatCompletionMessage):
                message.pop("annotations", None)
                if isinstance(item.audio, dict) and "id" in item.audio:
                    message["audio"] = {"id": item.audio["id"]}
    return history


def _response_input(input: types.ResponseInput) -> str | list[dict[str, Any]]:
    if isinstance(input, str):
        return input
    items = types.response_input_items(input)
    # Editing an earlier message or tool result can invalidate later reasoning
    # on models that check the prefix. Look for prefix_mismatch in the response's
    # input_transformations when diagnosing lost reasoning.
    # https://developers.openai.com/api/docs/guides/reasoning#reasoning-item-removal-across-requests
    history = _history(items, types.ResponseOutputItem)
    for original, item in zip(items, history):
        # Only handwritten function calls get the dict shorthand. Never
        # re-encode generated argument strings or change opaque replay items.
        if (
            isinstance(original, dict)
            and item.get("type") == "function_call"
            and isinstance(item.get("arguments"), dict)
        ):
            item["arguments"] = json.dumps(
                item["arguments"], ensure_ascii=False, allow_nan=False
            )
    return history


def _tool(value: object, *, reference: bool) -> dict[str, Any]:
    """Keep API dictionaries intact and describe Python functions without running them."""
    if isinstance(value, dict):
        return value
    if not (inspect.isfunction(value) or inspect.ismethod(value)):
        raise TypeError("Expected a tool dictionary, Python function or bound method.")
    tool: dict[str, Any] = {"type": "function", "name": value.__name__}
    if not reference:
        schema = TypeAdapter(cast(Any, value)).json_schema()
        if schema.get("type") != "object":
            raise ValueError("A function tool must accept named arguments.")
        tool["parameters"] = schema
        # Responses can infer strict mode when the flag is omitted, making
        # optional parameters required. Opt out to preserve Python defaults.
        # https://developers.openai.com/api/docs/guides/function-calling#strict-mode
        tool["strict"] = False
        if description := inspect.getdoc(value):
            tool["description"] = description
    return tool


def _tool_list(tools: Iterable[object], *, references: bool) -> list[dict[str, Any]]:
    if isinstance(tools, (str, bytes, dict)):
        raise TypeError("Pass tools as a list, even for a single tool.")
    return [_tool(tool, reference=references) for tool in tools]


def _strict_schema(schema: dict[str, Any]) -> None:
    """Apply strict object rules to a freshly generated Pydantic schema."""
    # Strict output requires every object to reject extra keys and list every
    # property as required. An optional value is represented by allowing null.
    # https://developers.openai.com/api/docs/guides/structured-outputs#supported-schemas
    if schema.get("type") == "object":
        if schema.get("additionalProperties", False) is not False:
            raise ValueError("Strict JSON output requires objects with fixed fields.")
        schema["additionalProperties"] = False
        schema["required"] = list(schema.get("properties", {}))
    schema.pop("default", None)
    for key in ("$defs", "properties"):
        for child in schema.get(key, {}).values():
            _strict_schema(child)
    for key in ("anyOf", "allOf", "oneOf", "prefixItems"):
        for child in schema.get(key, []):
            _strict_schema(child)
    if isinstance(schema.get("items"), dict):
        _strict_schema(schema["items"])


def _text_format(model: type[BaseModel]) -> types.ResponseTextFormatParam:
    if not issubclass(model, BaseModel):
        raise TypeError("text.format must be a format dictionary or Pydantic model.")
    schema = model.model_json_schema()
    _strict_schema(schema)
    # Recursive models can put their root object in $defs.
    if ref := schema.get("$ref"):
        root = schema.get("$defs", {}).get(ref.removeprefix("#/$defs/"))
        if root is not None:
            del schema["$ref"]
            schema = {**root, **schema}
    if schema.get("type") != "object":
        raise ValueError("Structured output requires a JSON object at the root.")
    return {
        "type": "json_schema",
        "name": model.__name__,
        "strict": True,
        "schema": schema,
    }


def _prepare_post(
    path: str,
    request: dict[str, object],
    params: types._RequestParams | None,
    *,
    stream: bool = False,
) -> _PostRequest:
    if stream:
        request["stream"] = True
    if not params:
        return path, request, None
    # Method arguments control the input and how the response is consumed.
    if params.keys() & {"model", "input", "messages", "stream"}:
        raise ValueError("Pass model, input, messages and stream as method arguments.")
    request.update((k, v) for k, v in params.items() if k != "http_options")
    return path, request, params.get("http_options")


def _prepare_response(
    path: str,
    model: str,
    input: types.ResponseInput | None,
    params: types._ResponseContextParams | None,
    *,
    stream: bool = False,
) -> _PostRequest:
    """Use identical input, tool and format representations for counting and creation."""
    body: dict[str, object] = {"model": model}
    if input is not None:
        body["input"] = _response_input(input)
    path, body, options = _prepare_post(path, body, params, stream=stream)
    if not params:
        return path, body, options

    tools = params.get("tools")
    if tools is not None:
        body["tools"] = _tool_list(tools, references=False)
    choice = params.get("tool_choice")
    if callable(choice):
        body["tool_choice"] = _tool(choice, reference=True)
    elif isinstance(choice, dict) and choice.get("type") == "allowed_tools":
        # Restrict selection through tool_choice while keeping the complete
        # tools list stable across requests for prompt caching.
        # https://developers.openai.com/api/docs/guides/function-calling#tool-choice
        if "tools" not in choice:
            raise ValueError("An allowed_tools choice requires a tools list.")
        body["tool_choice"] = {
            **choice,
            "tools": _tool_list(choice["tools"], references=True),
        }
    text = params.get("text")
    if text and isinstance(fmt := text.get("format"), type):
        body["text"] = {**text, "format": _text_format(fmt)}
    return path, body, options


def prepare_count_tokens(
    model: str,
    input: types.ResponseInput,
    params: types.CountTokensParams | None,
) -> _PostRequest:
    return _prepare_response("responses/input_tokens", model, input, params)


def prepare_create_response(
    model: str,
    input: types.ResponseInput | None,
    params: types.ResponseCreateParams | None,
    *,
    stream: bool,
) -> _PostRequest:
    return _prepare_response("responses", model, input, params, stream=stream)


def prepare_create_chat_completion(
    model: str,
    messages: types.ChatMessages,
    params: types.ChatCompletionCreateParams | None,
    *,
    stream: bool,
) -> _PostRequest:
    request: dict[str, object] = {
        "model": model,
        "messages": _history(messages, types.ChatCompletionMessage),
    }
    return _prepare_post("chat/completions", request, params, stream=stream)
