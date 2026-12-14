"""Build Gemini request paths and JSON bodies for both clients."""

import inspect
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from pydantic import TypeAdapter
from pydantic.alias_generators import to_camel

from . import types


def _model_path(model: str) -> str:
    if not model:
        raise ValueError("model is required.")
    if (
        ".." in model
        or re.search(r"[\x00-\x20\x7f?#&\\{}]|%(?:2f|5c|3f|23|00|25)", model, re.I)
        or any(
            part.partition(";")[0] in (".", "..")
            for part in model.lower().replace("%2e", ".").split("/")
        )
    ):
        raise ValueError("Invalid model path.")
    return model if model.startswith(("models/", "tunedModels/")) else f"models/{model}"


def prepare_get_model(
    model: str, config: types.GetModelConfigOrDict | None
) -> tuple[str, types.HttpOptions | None]:
    params = types._GetModelParameters.model_validate(
        {"model": model, "config": config}
    )
    options = params.config.http_options if params.config is not None else None
    return _model_path(params.model), options


def list_config(config: types.ListModelsConfigOrDict | None) -> types.ListModelsConfig:
    if not isinstance(config, types.ListModelsConfig):
        config = types._ListModelsParameters.model_validate({"config": config}).config
    if config is None:
        return types.ListModelsConfig(query_base=True)
    if config.query_base is None:
        return config.model_copy(update={"query_base": True})
    return config


def list_path(config: types.ListModelsConfig) -> str:
    path = "models" if config.query_base else "tunedModels"
    query = config.model_dump(
        include={"page_size", "page_token", "filter"}, by_alias=True, exclude_none=True
    )
    return f"{path}?{urlencode(query)}" if query else path


def _part(value: types.PartUnion) -> types.Part:
    if isinstance(value, str):
        return types.Part(text=value)
    if isinstance(value, types.FileData):
        return types.Part(file_data=value)
    return value


def _message(value: types.ContentUnion) -> types.Content:
    if isinstance(value, types.Content):
        return value
    if isinstance(value, list):
        if not value:
            raise ValueError("Content parts are required.")
        return types.Content(role="user", parts=[_part(item) for item in value])
    part = _part(value)
    role = "model" if part.function_call is not None else "user"
    return types.Content(role=role, parts=[part])


def _messages(value: types.ContentListUnion) -> list[types.Content]:
    items = value if isinstance(value, list) else [value]
    if not items:
        raise ValueError("Contents are required.")

    # Only adjacent implicit parts can share a message. Explicit turns stay intact.
    result: list[types.Content] = []
    previous_role = None
    for item in items:
        message = _message(item)
        role = None if isinstance(item, (types.Content, list)) else message.role
        if role is not None and role == previous_role:
            parts = result[-1].parts
            assert parts is not None and message.parts is not None
            parts.extend(message.parts)
        else:
            result.append(message)
        previous_role = role
    return result


def _content(value: types.ContentUnion) -> dict[str, Any]:
    return _message(value).model_dump(mode="json", by_alias=True, exclude_none=True)


def _contents(value: types.ContentListUnion) -> list[dict[str, Any]]:
    return [_content(message) for message in _messages(value)]


def function_followup(
    contents: types.ContentListUnion | types.ContentListUnionDict,
    history: list[types.Content],
    model_output: list[types.Content],
    replies: list[types.Part],
    config: types.GenerateContentConfig | None,
) -> tuple[list[types.Content], types.GenerateContentConfig | None]:
    """Start a new model turn with all calls followed by a single user reply."""
    if not history:
        original = TypeAdapter(types.ContentListUnion).validate_python(contents)
        history = _messages(original)
    user_turn = types.Content(role="user", parts=replies)
    if config and config.continuation_token is not None:
        config = config.model_copy(update={"continuation_token": None})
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
        if isinstance(tool, types.Tool):
            fields = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
            declarations.extend(fields.pop("functionDeclarations", []))
            if fields:
                result.append(fields)
        elif inspect.isfunction(tool) or inspect.ismethod(tool):
            declaration = types.FunctionDeclaration(
                name=tool.__name__,
                description=inspect.getdoc(tool),
                parameters_json_schema=TypeAdapter(tool).json_schema(),
            )
            declarations.append(declaration.model_dump(by_alias=True, exclude_none=True))
        else:
            raise ValueError("Expected a tool specification, function or bound method.")
    if declarations:
        result.append({"functionDeclarations": declarations})
    return result


def _generation_config(
    config: types.GenerateContentConfig, request: dict[str, Any]
) -> dict[str, Any]:
    generation = config.model_dump(
        mode="json",
        by_alias=True,
        exclude_none=True,
        exclude={
            "http_options",
            "should_return_http_response",
            "automatic_function_calling",
            "automatic_continuation",
            "system_instruction",
            "tools",
            "response_schema",
        },
    )
    if config.system_instruction is not None:
        request["systemInstruction"] = _content(config.system_instruction)
    if config.tools is not None:
        request["tools"] = _tools(config.tools)
    if config.response_schema is not None:
        generation["responseSchema"] = _response_schema(config.response_schema)
    if isinstance(config.speech_config, str):
        generation["speechConfig"] = {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": config.speech_config}}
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
    if config.cached_content is not None and "/" not in config.cached_content:
        request["cachedContent"] = f"cachedContents/{config.cached_content}"

    return generation


def prepare_count_tokens(
    model: str,
    contents: types.ContentListUnion | types.ContentListUnionDict,
    config: types.CountTokensConfigOrDict | None,
) -> tuple[str, dict[str, object], types.HttpOptions | None]:
    params = types._CountTokensParameters.model_validate(
        {"model": model, "contents": contents, "config": config}
    )
    path = f"{_model_path(params.model)}:countTokens"
    request: dict[str, object] = {"contents": _contents(params.contents)}
    options = None
    if params.config is not None:
        for field in ("system_instruction", "tools", "generation_config"):
            if getattr(params.config, field) is not None:
                raise ValueError(
                    f"{field} parameter is only supported in Gemini Enterprise "
                    "Agent Platform mode."
                )
        options = params.config.http_options
    return path, request, options


def prepare_create(
    model: str,
    contents: types.ContentListUnion | types.ContentListUnionDict,
    config: types.GenerateContentConfigOrDict | None,
    *,
    stream: bool,
) -> tuple[str, dict[str, Any], types.GenerateContentConfig | None]:
    params = types._GenerateContentParameters.model_validate(
        {"model": model, "contents": contents, "config": config}
    )
    if params.model is None or params.contents is None:
        raise ValueError("model and contents are required.")
    if stream and params.config and params.config.should_return_http_response:
        raise ValueError(
            "Accessing the raw HTTP response is not supported in streaming methods."
        )

    method = "streamGenerateContent?alt=sse" if stream else "generateContent"
    path = f"{_model_path(params.model)}:{method}"
    request: dict[str, Any] = {"contents": _contents(params.contents)}
    if params.config is not None:
        request["generationConfig"] = _generation_config(params.config, request)
    return path, request, params.config
