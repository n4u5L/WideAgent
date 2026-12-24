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
from ._function_calling import _FunctionMap

_ParamsT = TypeVar("_ParamsT", bound=Mapping[str, Any])


def model_path(model: str) -> str:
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


def list_params(params: types.ListModelsParams) -> types.ListModelsParams:
    settings = snake_keys(params)
    if unknown := settings.keys() - types.ListModelsParams.__annotations__.keys():
        raise TypeError(f"Unexpected list parameters: {', '.join(sorted(unknown))}")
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


def snake_keys(params: _ParamsT) -> _ParamsT:
    """Accept camelCase aliases without changing nested application data."""
    return cast(_ParamsT, {to_snake(k): v for k, v in params.items()})


def _normalize_tool(
    tool: types.ToolParam | Callable[..., Any],
) -> types.ToolParam | Callable[..., Any]:
    if isinstance(tool, dict):
        return snake_keys(tool)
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


def normalize_tools(tools: types.Tools | None) -> types.Tools:
    return [_normalize_tool(tool) for tool in tools or ()]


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


def contents_body(value: types.ContentListUnion) -> list[dict[str, Any]]:
    # Alias known fields only. Application JSON and new protocol fields are opaque.
    contents = []
    for item in _messages(value):
        if not isinstance(item, types.Content):
            item = construct_model(types.Content, item)
        contents.append(item.to_dict())
    return contents


def function_followup(
    body: dict[str, Any],
    history: list[types.Content],
    model_output: types.Content,
    replies: list[types.Part],
) -> tuple[list[types.Content], dict[str, Any]]:
    """Start a new model turn with all calls followed by a single user reply."""
    if not history:
        # Use the exact input already sent, even if the caller edited it meanwhile.
        history = [construct_model(types.Content, item) for item in body["contents"]]
    user_turn = types.Content(role="user", parts=replies)
    additions = [model_output, user_turn]
    history = [*history, *additions]
    updated = {**body, "contents": [*body["contents"], *contents_body(additions)]}
    # A tool reply starts a new turn, independent of the last checkpoint.
    updated.pop("continuationToken", None)
    return history, updated


def _response_schema(value: Any) -> dict[str, Any]:
    """Convert a Python type or schema to Gemini's responseSchema format."""
    if isinstance(value, dict):
        schema = value
    elif isinstance(value, TypeAdapter):
        schema = value.json_schema()
    else:
        schema = TypeAdapter(value).json_schema()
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


def _tools(
    tools: types.Tools, functions: _FunctionMap
) -> list[dict[str, Any]]:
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
            function = functions.get(tool.__name__)
            adapter = function.adapter if function else TypeAdapter(cast(Any, tool))
            declaration = types.FunctionDeclarationParam(
                name=tool.__name__,
                description=inspect.getdoc(tool),
                parameters_json_schema=adapter.json_schema(),
            )
            declarations.append(types._api_fields(declaration))
        else:
            raise ValueError("Expected a tool specification, function or bound method.")
    if declarations:
        result.append({"functionDeclarations": declarations})
    return result


def prepare_create(
    contents: types.ContentListUnion,
    params: types.GenerateContentParams,
    *,
    system_instruction: types.ContentUnion | None,
    tools: types.Tools | None,
    functions: _FunctionMap,
    tool_config: types.ToolConfigParam | None,
    generation_config: types.GenerationConfig | None,
    response_schema: Any,
    response_json_schema: dict[str, Any] | None,
) -> dict[str, Any]:
    fields = snake_keys(params)
    if conflicts := fields.keys() & {
        "system_instruction",
        "tool_config",
        "generation_config",
        "http_options",
        "params",
        "extra_headers",
        "extra_query",
        "extra_body",
    }:
        raise TypeError(f"Unexpected body parameters: {', '.join(sorted(conflicts))}")
    body = types._api_fields(fields)
    body["contents"] = contents_body(contents)
    if system_instruction is not None:
        body["systemInstruction"] = contents_body([system_instruction])[0]
    if tools is not None:
        body["tools"] = _tools(tools, functions)
    if tool_config is not None:
        body["toolConfig"] = types._api_fields(tool_config)
    cached = body.get("cachedContent")
    if cached is not None and "/" not in cached:
        body["cachedContent"] = f"cachedContents/{cached}"

    generation = types._api_fields(generation_config or {})
    if response_schema is not None:
        generation["responseSchema"] = _response_schema(response_schema)
    if response_json_schema is not None:
        generation["responseJsonSchema"] = response_json_schema
    voice = generation.get("speechConfig")
    if isinstance(voice, str):
        generation["speechConfig"] = {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}
        }
    if generation:
        body["generationConfig"] = generation
    return body


def resume(body: dict[str, Any], token: str | bytes | None) -> dict[str, Any]:
    if token is None:
        return body
    return {**body, "continuationToken": types._api_fields(token)}
