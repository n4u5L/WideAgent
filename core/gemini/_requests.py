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

_ConfigT = TypeVar("_ConfigT", bound=Mapping[str, Any])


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
    model: str, config: types.GetModelConfig | None
) -> tuple[str, types.HttpOptionsOrDict | None]:
    options = _snake_keys(config).get("http_options") if config else None
    return _model_path(model), options


def list_config(config: types.ListModelsConfig | None) -> types.ListModelsConfig:
    settings: types.ListModelsConfig = _snake_keys(config) if config else {}
    if settings.get("query_base") is None:
        settings["query_base"] = True
    return settings


def prepare_list_models(
    config: types.ListModelsConfig,
) -> tuple[str, dict[str, str | int]]:
    path = "tunedModels" if config.get("query_base") is False else "models"
    query = {
        key: value
        for key, value in (
            ("pageSize", config.get("page_size")),
            ("pageToken", config.get("page_token")),
            ("filter", config.get("filter")),
        )
        if value is not None
    }
    return path, query


def _snake_keys(config: _ConfigT) -> _ConfigT:
    """Accept camelCase aliases without changing nested application data."""
    return cast(_ConfigT, {to_snake(k): v for k, v in config.items()})


def _normalize_tool(
    tool: types.Tool | Callable[..., Any],
) -> types.Tool | Callable[..., Any]:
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
            declaration = types.FunctionDeclaration(
                name=tool.name,
                description=tool.description,
                parameters_json_schema=tool.inputSchema if schema is None else schema,
            )
            return {"function_declarations": [declaration]}
    return tool


def content_config(
    config: types.GenerateContentConfig | None,
) -> types.GenerateContentConfig | None:
    if not config:
        return None
    settings = _snake_keys(config)
    automatic = settings.get("automatic_function_calling")
    if automatic is not None:
        settings["automatic_function_calling"] = _snake_keys(automatic)
    tools = settings.get("tools")
    if tools is not None:
        settings["tools"] = [_normalize_tool(tool) for tool in tools]
    return settings


def _part(value: types.PartUnion) -> dict[str, Any]:
    if isinstance(value, str):
        return {"text": value}
    fields = types._api_fields(value)
    if (
        isinstance(value, types.FileData)
        or "fileUri" in fields
        or (fields and fields.keys() <= {"mimeType", "displayName"})
    ):
        return {"fileData": fields}
    return fields


def _message(value: types.ContentUnion) -> tuple[dict[str, Any], str | None]:
    """Return the message and its role if it can join an adjacent implicit turn."""
    if isinstance(value, types.Content) or (
        isinstance(value, dict) and (not value or "role" in value or "parts" in value)
    ):
        return types._api_fields(value), None
    if isinstance(value, Sequence) and not isinstance(value, str):
        if not value:
            raise ValueError("Content parts are required.")
        return {"role": "user", "parts": [_part(item) for item in value]}, None
    part = _part(cast(types.PartUnion, value))
    role = "model" if part.get("functionCall") is not None else "user"
    return {"role": role, "parts": [part]}, role


def _contents(value: types.ContentListUnion) -> list[dict[str, Any]]:
    items = (
        value if isinstance(value, Sequence) and not isinstance(value, str) else [value]
    )
    if not items:
        raise ValueError("Contents are required.")

    # Only adjacent implicit parts can share a message. Explicit turns stay intact.
    result: list[dict[str, Any]] = []
    previous_role = None
    for item in items:
        message, role = _message(item)
        if role is not None and role == previous_role:
            result[-1]["parts"].extend(message["parts"])
        else:
            result.append(message)
        previous_role = role
    return result


def function_followup(
    contents: types.ContentListUnion,
    history: list[types.Content],
    model_output: list[types.Content],
    replies: list[types.Part],
    config: types.GenerateContentConfig | None,
) -> tuple[list[types.Content], types.GenerateContentConfig | None]:
    """Start a new model turn with all calls followed by a single user reply."""
    if not history:
        history = [construct_model(types.Content, item) for item in _contents(contents)]
    user_turn = types.Content(role="user", parts=replies)
    if config and config.get("continuation_token") is not None:
        config = {**config, "continuation_token": None}
    return [*history, *model_output, user_turn], config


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


def _tools(tools: list[types.Tool | Callable[..., Any]]) -> list[dict[str, Any]]:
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
            declaration = types.FunctionDeclaration(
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
    config: types.GenerateContentConfig, request: dict[str, Any]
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
        {k: v for k, v in config.items() if k not in handled_separately}
    )
    instruction = config.get("system_instruction")
    if instruction is not None:
        request["systemInstruction"], _ = _message(instruction)
    tools = config.get("tools")
    if tools is not None:
        request["tools"] = _tools(tools)
    schema = config.get("response_schema")
    if schema is not None:
        generation["responseSchema"] = _response_schema(schema)
    voice = config.get("speech_config")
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
    cached = config.get("cached_content")
    if cached is not None and "/" not in cached:
        request["cachedContent"] = f"cachedContents/{cached}"

    return generation


def prepare_count_tokens(
    model: str,
    contents: types.ContentListUnion,
    config: types.CountTokensConfig | None,
) -> tuple[str, dict[str, object], types.HttpOptionsOrDict | None]:
    path = f"{_model_path(model)}:countTokens"
    options = None
    if config:
        config = _snake_keys(config)
        for field in ("system_instruction", "tools", "generation_config"):
            if config.get(field) is not None:
                raise ValueError(
                    f"{field} parameter is only supported in Gemini Enterprise "
                    "Agent Platform mode."
                )
        options = config.get("http_options")
    return path, {"contents": _contents(contents)}, options


def prepare_create(
    model: str,
    contents: types.ContentListUnion,
    config: types.GenerateContentConfig | None,
    *,
    stream: bool,
) -> tuple[str, dict[str, Any], types.HttpOptionsOrDict | None]:
    if model is None or contents is None:
        raise ValueError("model and contents are required.")
    if stream and config and config.get("should_return_http_response"):
        raise ValueError(
            "Accessing the raw HTTP response is not supported in streaming methods."
        )

    method = "streamGenerateContent" if stream else "generateContent"
    path = f"{_model_path(model)}:{method}"
    request: dict[str, Any] = {"contents": _contents(contents)}
    if config is not None:
        request["generationConfig"] = _generation_config(config, request)
    return path, request, config.get("http_options") if config else None
