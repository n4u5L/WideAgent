"""Build OpenAI request paths and JSON bodies for both clients."""

from collections.abc import Iterable
from typing import Any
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


def _response_body(model: str, input: types.ResponseInput | None) -> dict[str, object]:
    body: dict[str, object] = {"model": model}
    if input is not None:
        body["input"] = (
            input
            if isinstance(input, str)
            else _history(input, types.ResponseOutputItem)
        )
    return body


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


def prepare_count_tokens(
    model: str,
    input: types.ResponseInput,
    params: types.CountTokensParams | None,
) -> _PostRequest:
    return _prepare_post("responses/input_tokens", _response_body(model, input), params)


def prepare_create_response(
    model: str,
    input: types.ResponseInput | None,
    params: types.ResponseCreateParams | None,
    *,
    stream: bool,
) -> _PostRequest:
    return _prepare_post(
        "responses", _response_body(model, input), params, stream=stream
    )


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
