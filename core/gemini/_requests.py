"""Build Gemini request paths and JSON bodies for both clients."""

import inspect
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar, cast

from pydantic import TypeAdapter
from pydantic.alias_generators import to_camel, to_snake

from ..common._models import construct_model
from . import types

_ParamsT = TypeVar("_ParamsT", bound=Mapping[str, Any])


def _model_path(model: str) -> str:
    if not model:
        raise ValueError("model is required.")
    if (
        ".." in model
        or re.search(
            r"[\x00-\x20\x7f?#&\\{}]|%(?:2f|5c|3f|23|00|25)", model, re.IGNORECASE
        )
        or any(
            part.partition(";")[0] in (".", "..")
            for part in model.lower().replace("%2e", ".").split("/")
        )
    ):
        raise ValueError("Invalid model path.")
    return model if model.startswith(("models/", "tunedModels/")) else f"models/{model}"


def prepare_get_model(
    model: str, params: types.GetModelParams | None
) -> tuple[str, types.HttpOptionsInput | None]:
    options = _snake_keys(params).get("http_options") if params else None
    return _model_path(model), options


def list_params(params: types.ListModelsParams | None) -> types.ListModelsParams:
    settings: types.ListModelsParams = _snake_keys(params) if params else {}
    if settings.get("query_base") is None:
        settings["query_base"] = True
    return settings


def prepare_list_models(
    params: types.ListModelsParams,
) -> tuple[str, dict[str, str | int]]:
    path = "tunedModels" if params.get("query_base") is False else "models"
    query = {
        key: value
        for key, value in (
            ("pageSize", params.get("page_size")),
            ("pageToken", params.get("page_token")),
            ("filter", params.get("filter")),
        )
        if value is not None
    }
    return path, query


def _snake_keys(params: _ParamsT) -> _ParamsT:
    """Accept camelCase aliases without changing nested application data."""
    return cast(_ParamsT, {to_snake(k): v for k, v in params.items()})


def _normalize_tool(
    tool: types.ToolParam | Callable[..., Any],
) -> types.ToolParam | Callable[..., Any]:
    if isinstance(tool, dict):
        return _snake_keys(tool)
    # MCP is optional. Its objects can only be present if it is already loaded.
    if "mcp" in sys.modules:
        session = getattr(sys.modules["mcp"], "ClientSession", ())
        spec = getattr(sys.modules.get("mcp.types"), "Tool", ())
        if isinstance(tool, session):
            raise ValueError("MCP sessions are not supported in synchronous methods.")
        if isinstance(tool, spec):
            schema = getattr(tool, "input_schema", None)
            declaration = types.FunctionDeclarationParam(
                name=tool.name,
                description=tool.description,
                parameters_json_schema=tool.inputSchema if schema is None else schema,
            )
            return {"function_declarations": [declaration]}
    return tool


def content_params(
    params: types.GenerateContentParams | None,
) -> types.GenerateContentParams | None:
    if not params:
        return None
    settings = _snake_keys(params)
    automatic = settings.get("automatic_function_calling")
    if automatic is not None:
        settings["automatic_function_calling"] = _snake_keys(automatic)
    tools = settings.get("tools")
    if tools is not None:
        settings["tools"] = [_normalize_tool(tool) for tool in tools]
    return settings


def _part(value: types.PartUnion) -> types.Part | types.PartParam:
    """Keep supplied objects intact until the request is serialized."""
    if isinstance(value, str):
        return {"text": value}
    if isinstance(value, types.Part):
        return value
    if isinstance(value, types.Blob):
        return {"inline_data": value}
    if isinstance(value, types.FileData):
        return {"file_data": value}
    if isinstance(value, types.FunctionCall):
        return {"function_call": value}
    if isinstance(value, types.FunctionResponse):
        return {"function_response": value}
    if isinstance(value, types.ToolCall):
        return {"tool_call": value}
    if isinstance(value, types.ToolResponse):
        return {"tool_response": value}
    if not isinstance(value, dict):
        raise TypeError("Expected a Gemini content part or message.")
    if (
        "file_uri" in value
        or "fileUri" in value
        or (
            value
            and value.keys() <= {"mime_type", "mimeType", "display_name", "displayName"}
        )
    ):
        return {"file_data": cast(types.FileDataParam, value)}
    return cast(types.PartParam, value)


def _messages(
    value: types.ContentListUnion,
) -> list[types.Content | types.ContentParam]:
    """Group adjacent implicit parts while keeping explicit messages intact."""
    items = (
        value if isinstance(value, Sequence) and not isinstance(value, str) else [value]
    )
    if not items:
        raise ValueError("Contents are required.")

    result: list[types.Content | types.ContentParam] = []
    previous_role = None
    parts: list[types.Part | types.PartParam] = []
    for item in items:
        if isinstance(item, types.Content) or (
            isinstance(item, dict) and (not item or "role" in item or "parts" in item)
        ):
            result.append(cast(types.Content | types.ContentParam, item))
            previous_role = None
            continue
        if isinstance(item, Sequence) and not isinstance(item, str):
            if not item:
                raise ValueError("Content parts are required.")
            result.append({"role": "user", "parts": [_part(part) for part in item]})
            previous_role = None
            continue

        part = _part(cast(types.PartUnion, item))
        if isinstance(part, types.Part):
            is_call = part.function_call is not None or part.tool_call is not None
        else:
            is_call = any(
                part.get(key) is not None
                for key in ("function_call", "functionCall", "tool_call", "toolCall")
            )
        role = "model" if is_call else "user"
        if role != previous_role:
            parts = []
            result.append({"role": role, "parts": parts})
            previous_role = role
        parts.append(part)
    return result


def _contents(value: types.ContentListUnion) -> list[dict[str, Any]]:
    return types._api_fields(_messages(value))


def function_followup(
    contents: types.ContentListUnion,
    history: list[types.Content],
    model_output: list[types.Content],
    replies: list[types.Part],
    params: types.GenerateContentParams | None,
) -> tuple[list[types.Content], types.GenerateContentParams | None]:
    """Start a new model turn with all calls followed by a single user reply."""
    if not history:
        history = [
            item
            if isinstance(item, types.Content)
            else construct_model(
                types.Content, types._api_fields(item, for_history=True)
            )
            for item in _messages(contents)
        ]
    user_turn = types.Content(role="user", parts=replies)
    if params and params.get("continuation_token") is not None:
        params = {**params, "continuation_token": None}
    return [*history, *model_output, user_turn], params


def _response_schema(value: Any) -> dict[str, Any]:
    """Convert a Python type or schema to Gemini's responseSchema format."""
    schema = value if isinstance(value, dict) else TypeAdapter(value).json_schema()
    definitions = schema.get("$defs", {})

    def convert(node: dict[str, Any], refs: tuple[str, ...] = ()) -> dict[str, Any]:
        result = {
            (to_camel(key) if "_" in key else key): field
            for key, field in node.items()
            if key != "$defs" and field is not None
        }
        if ref := result.pop("$ref", None):
            name = ref.removeprefix("#/$defs/")
            if name not in definitions or name in refs:
                raise ValueError(f"Cannot inline response_schema reference {ref!r}.")
            return convert({**definitions[name], **result}, (*refs, name))
        if result.get("additionalProperties"):
            raise ValueError("Use response_json_schema for additionalProperties.")
        if result.get("type") == "null":
            del result["type"]
            result["nullable"] = True
        elif "type" in result:
            if not isinstance(result["type"], str):
                raise ValueError("Use response_json_schema for multiple schema types.")
            result["type"] = result["type"].upper()
        if "const" in result:
            result["enum"] = [result.pop("const")]
        if "anyOf" in result:
            choices = result.pop("anyOf")
            variants = [convert(c, refs) for c in choices if c.get("type") != "null"]
            if len(variants) < len(choices):
                result["nullable"] = True
            if len(variants) == 1:
                result.update(variants[0])
            elif variants:
                result["anyOf"] = variants
        if "items" in result:
            result["items"] = convert(result["items"], refs)
        if "prefixItems" in result:
            result["prefixItems"] = [
                convert(item, refs) for item in result["prefixItems"]
            ]
        if "properties" in result:
            properties = result["properties"]
            result["properties"] = {k: convert(v, refs) for k, v in properties.items()}
            if len(properties) > 1:
                result.setdefault("propertyOrdering", list(properties))
        return result

    return convert(schema)


def _tools(tools: list[types.ToolParam | Callable[..., Any]]) -> list[dict[str, Any]]:
    """Group function declarations in one tool and preserve other tool settings."""
    result = []
    declarations = []
    for tool in tools:
        if isinstance(tool, dict):
            fields = types._api_fields(tool)
            declarations.extend(fields.pop("functionDeclarations", []))
            if fields:
                result.append(fields)
        elif inspect.isfunction(tool) or inspect.ismethod(tool):
            declaration = types.FunctionDeclarationParam(
                name=tool.__name__,
                description=inspect.getdoc(tool),
                parameters_json_schema=TypeAdapter(cast(Any, tool)).json_schema(),
            )
            declarations.append(types._api_fields(declaration))
        else:
            raise ValueError("Expected a tool specification, function or bound method.")
    if declarations:
        result.append({"functionDeclarations": declarations})
    return result


def _generation_config(
    params: types.GenerateContentParams, request: dict[str, Any]
) -> dict[str, Any]:
    handled_separately = {
        "http_options",
        "should_return_http_response",
        "automatic_function_calling",
        "automatic_continuation",
        "system_instruction",
        "tools",
        "response_schema",
    }
    generation = types._api_fields(
        {k: v for k, v in params.items() if k not in handled_separately}
    )
    instruction = params.get("system_instruction")
    if instruction is not None:
        # An instruction containing several parts is one explicit message.
        request["systemInstruction"] = _contents([instruction])[0]
    tools = params.get("tools")
    if tools is not None:
        request["tools"] = _tools(tools)
    schema = params.get("response_schema")
    if schema is not None:
        generation["responseSchema"] = _response_schema(schema)
    voice = params.get("speech_config")
    if isinstance(voice, str):
        generation["speechConfig"] = {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}
        }

    for key in (
        "safetySettings",
        "toolConfig",
        "labels",
        "cachedContent",
        "serviceTier",
        "continuationToken",
        "store",
        "cacheControl",
    ):
        if key in generation:
            request[key] = generation.pop(key)
    cached = params.get("cached_content")
    if cached is not None and "/" not in cached:
        request["cachedContent"] = f"cachedContents/{cached}"

    return generation


def prepare_count_tokens(
    model: str,
    contents: types.ContentListUnion,
    params: types.CountTokensParams | None,
) -> tuple[str, dict[str, object], types.HttpOptionsInput | None]:
    path = f"{_model_path(model)}:countTokens"
    options = None
    if params:
        params = _snake_keys(params)
        for field in ("system_instruction", "tools", "generation_config"):
            if params.get(field) is not None:
                raise ValueError(
                    f"{field} parameter is only supported in Gemini Enterprise "
                    "Agent Platform mode."
                )
        options = params.get("http_options")
    return path, {"contents": _contents(contents)}, options


def prepare_create(
    model: str,
    contents: types.ContentListUnion,
    params: types.GenerateContentParams | None,
    *,
    stream: bool,
) -> tuple[str, dict[str, Any], types.HttpOptionsInput | None]:
    if model is None or contents is None:
        raise ValueError("model and contents are required.")
    if stream and params and params.get("should_return_http_response"):
        raise ValueError(
            "Accessing the raw HTTP response is not supported in streaming methods."
        )

    method = "streamGenerateContent" if stream else "generateContent"
    path = f"{_model_path(model)}:{method}"
    request: dict[str, Any] = {"contents": _contents(contents)}
    if params is not None:
        request["generationConfig"] = _generation_config(params, request)
    return path, request, params.get("http_options") if params else None
