"""Public synchronous and asynchronous OpenAI clients."""

from collections.abc import AsyncGenerator, Generator
from contextlib import aclosing, closing
from typing import Literal, Self, TypeVar, overload

from pydantic import TypeAdapter

from . import _requests, types
from ._api_client import BaseApiClient

_ResponseT = TypeVar("_ResponseT", bound=types.Model | types._APIResponse)
# The server can return a standard list even when client_version is set.
_LIST_RESPONSE: TypeAdapter[types.ListModelsResponse] = TypeAdapter(
    types.ListModelsResponse
)


class _BaseClient:
    """Use a caller-managed API client or build one from an API key and HTTP options."""

    _mode: Literal["sync", "async"]

    def __init__(
        self,
        api_client: BaseApiClient | None = None,
        *,
        api_key: str | None = None,
        http_options: types.HttpOptionsOrDict | None = None,
    ) -> None:
        self._owns_api_client = api_client is None
        if api_client is None:
            api_client = BaseApiClient(
                api_key=api_key, http_options=http_options, _mode=self._mode
            )
        elif api_key is not None or http_options is not None:
            raise ValueError("Pass either api_client or api_key and http_options.")
        self._api_client = api_client

    def _decode(
        self,
        response: types.HttpResponse,
        result_type: type[_ResponseT] | TypeAdapter[_ResponseT],
    ) -> _ResponseT:
        body = response.body or ""
        if isinstance(result_type, TypeAdapter):
            result = result_type.validate_json(body, context="api_response")
        else:
            result = result_type.model_validate_json(body, context="api_response")
        if isinstance(result, types._APIResponse):
            result.http_response = types.HttpResponse(headers=response.headers)
        self._api_client._verify_response(result)
        return result


class Client(_BaseClient):
    """Synchronous OpenAI model queries, token counting and generation."""

    _mode = "sync"

    def get(
        self, *, model: str, config: types.GetModelConfigOrDict | None = None
    ) -> types.Model:
        """Fetch metadata for one model by ID."""
        path, options = _requests.prepare_get_model(model, config)
        response = self._api_client.request("get", path, {}, options)
        return self._decode(response, types.Model)

    def list(
        self, *, config: types.ListModelsConfigOrDict | None = None
    ) -> types.ListModelsResponse:
        """Fetch a standard model list or Codex catalog in one request."""
        path, options = _requests.prepare_list_models(config)
        response = self._api_client.request("get", path, {}, options)
        return self._decode(response, _LIST_RESPONSE)

    def count_tokens(
        self,
        *,
        model: str,
        input: types.ResponseInput,
        config: types.CountTokensConfigOrDict | None = None,
    ) -> types.CountTokensResponse:
        """Count input tokens for a Responses API request."""
        path, request, options = _requests.prepare_count_tokens(model, input, config)
        response = self._api_client.request("post", path, request, options)
        return self._decode(response, types.CountTokensResponse)

    @overload
    def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        config: types.CreateResponseConfigOrDict | None = None,
        stream: Literal[False] = False,
    ) -> types.Response: ...

    @overload
    def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        config: types.CreateResponseConfigOrDict | None = None,
        stream: Literal[True],
    ) -> Generator[types.ResponseStreamEvent, None, None]: ...

    def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        config: types.CreateResponseConfigOrDict | None = None,
        stream: bool = False,
    ) -> types.Response | Generator[types.ResponseStreamEvent, None, None]:
        """Create a response or stream named Responses API events."""
        request = _requests.prepare_create_response(model, input, config, stream=stream)
        if stream:
            return self._stream(request, types.ResponseStreamEvent)
        response = self._api_client.request("post", *request)
        return self._decode(response, types.Response)

    @overload
    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        config: types.CreateChatCompletionConfigOrDict | None = None,
        stream: Literal[False] = False,
    ) -> types.ChatCompletion: ...

    @overload
    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        config: types.CreateChatCompletionConfigOrDict | None = None,
        stream: Literal[True],
    ) -> Generator[types.ChatCompletionChunk, None, None]: ...

    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        config: types.CreateChatCompletionConfigOrDict | None = None,
        stream: bool = False,
    ) -> types.ChatCompletion | Generator[types.ChatCompletionChunk, None, None]:
        """Create a chat completion or stream incremental choice deltas."""
        request = _requests.prepare_create_chat_completion(
            model, messages, config, stream=stream
        )
        if stream:
            return self._stream(request, types.ChatCompletionChunk)
        response = self._api_client.request("post", *request)
        return self._decode(response, types.ChatCompletion)

    def _stream(
        self, request: _requests._PostRequest, event_type: type[_ResponseT]
    ) -> Generator[_ResponseT, None, None]:
        responses = self._api_client.request_streamed("post", *request)
        with closing(responses):
            for response in responses:
                yield self._decode(response, event_type)

    def close(self) -> None:
        if self._owns_api_client:
            self._api_client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class AsyncClient(_BaseClient):
    """Asynchronous OpenAI model queries, token counting and generation."""

    _mode = "async"

    async def get(
        self, *, model: str, config: types.GetModelConfigOrDict | None = None
    ) -> types.Model:
        """Fetch metadata for one model by ID."""
        path, options = _requests.prepare_get_model(model, config)
        response = await self._api_client.async_request("get", path, {}, options)
        return self._decode(response, types.Model)

    async def list(
        self, *, config: types.ListModelsConfigOrDict | None = None
    ) -> types.ListModelsResponse:
        """Fetch a standard model list or Codex catalog in one request."""
        path, options = _requests.prepare_list_models(config)
        response = await self._api_client.async_request("get", path, {}, options)
        return self._decode(response, _LIST_RESPONSE)

    async def count_tokens(
        self,
        *,
        model: str,
        input: types.ResponseInput,
        config: types.CountTokensConfigOrDict | None = None,
    ) -> types.CountTokensResponse:
        """Count input tokens for a Responses API request."""
        path, request, options = _requests.prepare_count_tokens(model, input, config)
        response = await self._api_client.async_request("post", path, request, options)
        return self._decode(response, types.CountTokensResponse)

    @overload
    async def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        config: types.CreateResponseConfigOrDict | None = None,
        stream: Literal[False] = False,
    ) -> types.Response: ...

    @overload
    async def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        config: types.CreateResponseConfigOrDict | None = None,
        stream: Literal[True],
    ) -> AsyncGenerator[types.ResponseStreamEvent, None]: ...

    async def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        config: types.CreateResponseConfigOrDict | None = None,
        stream: bool = False,
    ) -> types.Response | AsyncGenerator[types.ResponseStreamEvent, None]:
        """Create a response or stream named Responses API events."""
        request = _requests.prepare_create_response(model, input, config, stream=stream)
        if stream:
            return self._stream(request, types.ResponseStreamEvent)
        response = await self._api_client.async_request("post", *request)
        return self._decode(response, types.Response)

    @overload
    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        config: types.CreateChatCompletionConfigOrDict | None = None,
        stream: Literal[False] = False,
    ) -> types.ChatCompletion: ...

    @overload
    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        config: types.CreateChatCompletionConfigOrDict | None = None,
        stream: Literal[True],
    ) -> AsyncGenerator[types.ChatCompletionChunk, None]: ...

    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        config: types.CreateChatCompletionConfigOrDict | None = None,
        stream: bool = False,
    ) -> types.ChatCompletion | AsyncGenerator[types.ChatCompletionChunk, None]:
        """Create a chat completion or stream incremental choice deltas."""
        request = _requests.prepare_create_chat_completion(
            model, messages, config, stream=stream
        )
        if stream:
            return self._stream(request, types.ChatCompletionChunk)
        response = await self._api_client.async_request("post", *request)
        return self._decode(response, types.ChatCompletion)

    async def _stream(
        self, request: _requests._PostRequest, event_type: type[_ResponseT]
    ) -> AsyncGenerator[_ResponseT, None]:
        responses = await self._api_client.async_request_streamed("post", *request)
        async with aclosing(responses):
            async for response in responses:
                yield self._decode(response, event_type)

    async def aclose(self) -> None:
        if self._owns_api_client:
            await self._api_client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()
