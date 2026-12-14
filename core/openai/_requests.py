"""Build OpenAI request paths and JSON bodies for both clients."""

from urllib.parse import quote, urlencode

from . import types
from ._api_client import CODEX_MODELS_PATH


def prepare_get_model(
    model: str, config: types.GetModelConfigOrDict | None
) -> tuple[str, types.HttpOptions | None]:
    if not isinstance(model, str) or not model.strip() or model in (".", ".."):
        raise ValueError("A valid model ID is required.")
    options = None
    if config is not None:
        options = types.GetModelConfig.model_validate(config).http_options
    # Treat the whole ID as a single path segment, including namespaced IDs.
    return f"models/{quote(model, safe=':')}", options


def prepare_list_models(
    config: types.ListModelsConfigOrDict | None,
) -> tuple[str, types.HttpOptions | None]:
    if config is None:
        return "models", None
    settings = types.ListModelsConfig.model_validate(config)
    path = CODEX_MODELS_PATH if settings.endpoint == "codex" else "models"
    query = settings.model_dump(include={"client_version", "format"}, exclude_none=True)
    if query:
        path = f"{path}?{urlencode(query)}"
    return path, settings.http_options


_PostRequest = tuple[str, dict[str, object], types.HttpOptions | None]


def _prepare_post(
    path: str,
    params: types._CountTokensParameters
    | types._CreateResponseParameters
    | types._CreateChatCompletionParameters,
    *,
    stream: bool = False,
) -> _PostRequest:
    request = params.model_dump(mode="json", exclude={"config"}, exclude_none=True)
    if stream:
        request["stream"] = True
    options = None
    if params.config is not None:
        options = params.config.http_options
        # Preserve explicit nulls while omitting unspecified settings.
        request.update(
            params.config.model_dump(
                mode="json", exclude={"http_options"}, exclude_unset=True
            )
        )
    return path, request, options


def prepare_count_tokens(
    model: str,
    input: types.ResponseInput,
    config: types.CountTokensConfigOrDict | None,
) -> _PostRequest:
    params = types._CountTokensParameters.model_validate(
        {"model": model, "input": input, "config": config}
    )
    return _prepare_post("responses/input_tokens", params)


def prepare_create_response(
    model: str,
    input: types.ResponseInput | None,
    config: types.CreateResponseConfigOrDict | None,
    *,
    stream: bool,
) -> _PostRequest:
    params = types._CreateResponseParameters.model_validate(
        {"model": model, "input": input, "config": config}
    )
    return _prepare_post("responses", params, stream=stream)


def prepare_create_chat_completion(
    model: str,
    messages: types.ChatMessages,
    config: types.CreateChatCompletionConfigOrDict | None,
    *,
    stream: bool,
) -> _PostRequest:
    params = types._CreateChatCompletionParameters.model_validate(
        {"model": model, "messages": messages, "config": config}
    )
    return _prepare_post("chat/completions", params, stream=stream)
