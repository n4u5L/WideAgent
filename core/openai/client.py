"""Public synchronous and asynchronous OpenAI clients."""

import json
from collections.abc import AsyncGenerator, Generator
from contextlib import aclosing, closing
from typing import Literal, TypeVar, overload

from pydantic import TypeAdapter

from ..common import _client
from . import _requests, types
from ._api_client import BaseApiClient

_ResponseT = TypeVar("_ResponseT", bound=types.Model | types._APIResponse)
# The server can return a standard list even when client_version is set.
_LIST_RESPONSE: TypeAdapter[types.ListModelsResponse] = TypeAdapter(
    types.ListModelsResponse
)


def _output_format(text: types.ResponseTextParam | None) -> types._OutputFormat:
    """Keep only the parser selection, independent of later edits to text."""
    # This helper and response.text.format both reflect the request-level
    # format. If a configuration_update switches schemas, the caller must
    # parse the final answer with the latest schema from the input history.
    # https://developers.openai.com/api/docs/guides/structured-outputs#change-the-response-format-mid-conversation
    fmt = text.get("format") if text else None
    if fmt is None or isinstance(fmt, type):
        return fmt
    return fmt.get("type")


def _decode_models(
    client: _client._BaseClient[BaseApiClient],
    response: types.HttpResponse,
) -> types.ListModelsResponse:
    """Either catalog can be served from either model list endpoint."""
    data = json.loads(response.body or "")
    if client._strict_response_validation or not isinstance(data, dict):
        result = _LIST_RESPONSE.validate_python(data, context="api_response")
    elif "models" in data and not isinstance(data.get("data"), list):
        result = client._process_response_data(types.CodexModelsResponse, data)
    else:
        result = client._process_response_data(types.OpenAIModelsResponse, data)
    result.http_response = types.HttpResponse(headers=response.headers)
    client._api_client._verify_response(result)
    return result


def _decode_response(
    client: _client._BaseClient[BaseApiClient],
    response: types.HttpResponse,
    result_type: type[_ResponseT],
    text_format: types._OutputFormat = None,
) -> _ResponseT:
    data = json.loads(response.body or "")
    result = client._process_response_data(result_type, data)
    if isinstance(result, types._APIResponse):
        result.http_response = types.HttpResponse(headers=response.headers)
    if text_format is not None:
        output = (
            result.response if isinstance(result, types.ResponseStreamEvent) else result
        )
        if isinstance(output, types.Response):
            output._text_format = text_format
    client._api_client._verify_response(result)
    return result


class Client(_client.SyncClient[BaseApiClient]):
    """Synchronous OpenAI model queries, token counting and generation."""

    _api_client_type = BaseApiClient

    def get(
        self, *, model: str, http_options: types.HttpOptionsInput | None = None
    ) -> types.Model:
        """Fetch metadata for one model by ID."""
        path = _requests.prepare_get_model(model)
        response = self._api_client.request("get", path, {}, http_options)
        return _decode_response(self, response, types.Model)

    def list(
        self,
        *,
        params: types.ListModelsParams | None = None,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.ListModelsResponse:
        """Fetch a standard model list or Codex catalog in one request."""
        path, query = _requests.prepare_list_models(params)
        response = self._api_client.request("get", path, {}, http_options, params=query)
        return _decode_models(self, response)

    def count_tokens(
        self,
        *,
        model: str,
        input: types.ResponseInput,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        params: types.CountTokensParams | None = None,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.CountTokensResponse:
        """Count input tokens for a Responses API request."""
        body = _requests.prepare_response(
            model, input, params, tools=tools, tool_choice=tool_choice, text=text
        )
        response = self._api_client.request(
            "post", "responses/input_tokens", body, http_options
        )
        return _decode_response(self, response, types.CountTokensResponse)

    @overload
    def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        params: types.ResponseCreateParams | None = None,
        stream: Literal[False] = False,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.Response: ...

    @overload
    def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        params: types.ResponseCreateParams | None = None,
        stream: Literal[True],
        http_options: types.HttpOptionsInput | None = None,
    ) -> Generator[types.ResponseStreamEvent, None, None]: ...

    def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        params: types.ResponseCreateParams | None = None,
        stream: bool = False,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.Response | Generator[types.ResponseStreamEvent, None, None]:
        """Create a response or stream named Responses API events.

        Input accepts messages, bare multimodal parts and prior output items.
        Python tools are declared only. Use call.to_tool_output() and
        response.next_input() to continue, using the final response for streams.
        A Pydantic model in text["format"] enables typed output_parsed.
        """
        body = _requests.prepare_response(
            model,
            input,
            params,
            tools=tools,
            tool_choice=tool_choice,
            text=text,
            stream=stream,
        )
        path = "responses"
        text_format = _output_format(text)
        if stream:
            return self._stream(
                path, body, http_options, types.ResponseStreamEvent, text_format
            )
        response = self._api_client.request("post", path, body, http_options)
        return _decode_response(self, response, types.Response, text_format)

    @overload
    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        params: types.ChatCompletionCreateParams | None = None,
        stream: Literal[False] = False,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.ChatCompletion: ...

    @overload
    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        params: types.ChatCompletionCreateParams | None = None,
        stream: Literal[True],
        http_options: types.HttpOptionsInput | None = None,
    ) -> Generator[types.ChatCompletionChunk, None, None]: ...

    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        params: types.ChatCompletionCreateParams | None = None,
        stream: bool = False,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.ChatCompletion | Generator[types.ChatCompletionChunk, None, None]:
        """Create a chat completion or stream incremental choice deltas.

        A previous choice.message can be passed alongside message dictionaries.
        """
        body = _requests.prepare_create_chat_completion(
            model, messages, params, stream=stream
        )
        path = "chat/completions"
        if stream:
            return self._stream(path, body, http_options, types.ChatCompletionChunk)
        response = self._api_client.request("post", path, body, http_options)
        return _decode_response(self, response, types.ChatCompletion)

    def _stream(
        self,
        path: str,
        body: dict[str, object],
        http_options: types.HttpOptionsInput | None,
        event_type: type[_ResponseT],
        text_format: types._OutputFormat = None,
    ) -> Generator[_ResponseT, None, None]:
        responses = self._api_client.request_streamed("post", path, body, http_options)
        with closing(responses):
            for response in responses:
                yield _decode_response(self, response, event_type, text_format)


class AsyncClient(_client.AsyncClient[BaseApiClient]):
    """Asynchronous OpenAI model queries, token counting and generation."""

    _api_client_type = BaseApiClient

    async def get(
        self, *, model: str, http_options: types.HttpOptionsInput | None = None
    ) -> types.Model:
        """Fetch metadata for one model by ID."""
        path = _requests.prepare_get_model(model)
        response = await self._api_client.async_request("get", path, {}, http_options)
        return _decode_response(self, response, types.Model)

    async def list(
        self,
        *,
        params: types.ListModelsParams | None = None,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.ListModelsResponse:
        """Fetch a standard model list or Codex catalog in one request."""
        path, query = _requests.prepare_list_models(params)
        response = await self._api_client.async_request(
            "get", path, {}, http_options, params=query
        )
        return _decode_models(self, response)

    async def count_tokens(
        self,
        *,
        model: str,
        input: types.ResponseInput,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        params: types.CountTokensParams | None = None,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.CountTokensResponse:
        """Count input tokens for a Responses API request."""
        body = _requests.prepare_response(
            model, input, params, tools=tools, tool_choice=tool_choice, text=text
        )
        response = await self._api_client.async_request(
            "post", "responses/input_tokens", body, http_options
        )
        return _decode_response(self, response, types.CountTokensResponse)

    @overload
    async def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        params: types.ResponseCreateParams | None = None,
        stream: Literal[False] = False,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.Response: ...

    @overload
    async def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        params: types.ResponseCreateParams | None = None,
        stream: Literal[True],
        http_options: types.HttpOptionsInput | None = None,
    ) -> AsyncGenerator[types.ResponseStreamEvent, None]: ...

    async def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        params: types.ResponseCreateParams | None = None,
        stream: bool = False,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.Response | AsyncGenerator[types.ResponseStreamEvent, None]:
        """Create a response or stream named Responses API events.

        Input accepts messages, bare multimodal parts and prior output items.
        Python tools are declared only. Use call.to_tool_output() and
        response.next_input() to continue, using the final response for streams.
        A Pydantic model in text["format"] enables typed output_parsed.
        """
        body = _requests.prepare_response(
            model,
            input,
            params,
            tools=tools,
            tool_choice=tool_choice,
            text=text,
            stream=stream,
        )
        path = "responses"
        text_format = _output_format(text)
        if stream:
            return self._stream(
                path, body, http_options, types.ResponseStreamEvent, text_format
            )
        response = await self._api_client.async_request(
            "post", path, body, http_options
        )
        return _decode_response(self, response, types.Response, text_format)

    @overload
    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        params: types.ChatCompletionCreateParams | None = None,
        stream: Literal[False] = False,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.ChatCompletion: ...

    @overload
    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        params: types.ChatCompletionCreateParams | None = None,
        stream: Literal[True],
        http_options: types.HttpOptionsInput | None = None,
    ) -> AsyncGenerator[types.ChatCompletionChunk, None]: ...

    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        params: types.ChatCompletionCreateParams | None = None,
        stream: bool = False,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.ChatCompletion | AsyncGenerator[types.ChatCompletionChunk, None]:
        """Create a chat completion or stream incremental choice deltas.

        A previous choice.message can be passed alongside message dictionaries.
        """
        body = _requests.prepare_create_chat_completion(
            model, messages, params, stream=stream
        )
        path = "chat/completions"
        if stream:
            return self._stream(path, body, http_options, types.ChatCompletionChunk)
        response = await self._api_client.async_request(
            "post", path, body, http_options
        )
        return _decode_response(self, response, types.ChatCompletion)

    async def _stream(
        self,
        path: str,
        body: dict[str, object],
        http_options: types.HttpOptionsInput | None,
        event_type: type[_ResponseT],
        text_format: types._OutputFormat = None,
    ) -> AsyncGenerator[_ResponseT, None]:
        responses = await self._api_client.async_request_streamed(
            "post", path, body, http_options
        )
        async with aclosing(responses):
            async for response in responses:
                yield _decode_response(self, response, event_type, text_format)
