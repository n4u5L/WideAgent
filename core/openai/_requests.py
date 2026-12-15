"""Build OpenAI request paths and JSON bodies for both clients."""

from urllib.parse import quote

from . import types
from ._api_client import CODEX_MODELS_PATH


def prepare_get_model(
    model: str, config: types.GetModelConfig | None
) -> tuple[str, types.HttpOptionsOrDict | None]:
    if not isinstance(model, str) or not model.strip() or model in (".", ".."):
        raise ValueError("A valid model ID is required.")
    # httpx2 accepts a whole path. Escape this ID as one segment, even for "org/id".
    path = f"models/{quote(model, safe=':')}"
    return path, config.get("http_options") if config else None


def prepare_list_models(
    config: types.ListModelsConfig | None,
) -> tuple[str, dict[str, str], types.HttpOptionsOrDict | None]:
    if not config:
        return "models", {}, None
    endpoint = config.get("endpoint", "models")
    if endpoint not in ("models", "codex"):
        raise ValueError("Expected endpoint 'models' or 'codex'.")
    path = CODEX_MODELS_PATH if endpoint == "codex" else "models"
    query = {}
    version = config.get("client_version")
    if version is not None:
        if not version.strip():
            raise ValueError("client_version cannot be blank.")
        query["client_version"] = version
    catalog_format = config.get("format")
    if catalog_format is not None:
        query["format"] = catalog_format
    return path, query, config.get("http_options")


_PostRequest = tuple[str, dict[str, object], types.HttpOptionsOrDict | None]


def _response_body(model: str, input: types.ResponseInput | None) -> dict[str, object]:
    body: dict[str, object] = {"model": model}
    if input is not None:
        body["input"] = input if isinstance(input, (str, list)) else list(input)
    return body


def _prepare_post(
    path: str,
    request: dict[str, object],
    config: types._RequestConfig | None,
    *,
    stream: bool = False,
) -> _PostRequest:
    if stream:
        request["stream"] = True
    if not config:
        return path, request, None
    # Method arguments control the input and how the response is consumed.
    if config.keys() & {"model", "input", "messages", "stream"}:
        raise ValueError("Pass model, input, messages and stream as method arguments.")
    request.update((k, v) for k, v in config.items() if k != "http_options")
    return path, request, config.get("http_options")


def prepare_count_tokens(
    model: str,
    input: types.ResponseInput,
    config: types.CountTokensConfig | None,
) -> _PostRequest:
    return _prepare_post("responses/input_tokens", _response_body(model, input), config)


def prepare_create_response(
    model: str,
    input: types.ResponseInput | None,
    config: types.CreateResponseConfig | None,
    *,
    stream: bool,
) -> _PostRequest:
    return _prepare_post(
        "responses", _response_body(model, input), config, stream=stream
    )


def prepare_create_chat_completion(
    model: str,
    messages: types.ChatMessages,
    config: types.CreateChatCompletionConfig | None,
    *,
    stream: bool,
) -> _PostRequest:
    request: dict[str, object] = {
        "model": model,
        "messages": messages if isinstance(messages, list) else list(messages),
    }
    return _prepare_post("chat/completions", request, config, stream=stream)
