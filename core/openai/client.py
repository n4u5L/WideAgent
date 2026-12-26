"""Public synchronous and asynchronous OpenAI clients."""

from collections.abc import AsyncGenerator, Generator
from typing import Any, Literal, Protocol, TypeVar, Unpack, overload

from pydantic import TypeAdapter

from ..common import _client
from ..common._api_client import _PostOptions
from ..common._json import JsonBudget
from ..common._result import Result, aclose_stream, close_stream
from . import _requests, types
from ._api_client import BaseApiClient
from ._chat import ChatState
from ._responses import ResponseState

_ResponseT = TypeVar("_ResponseT", bound=types.Model | types._APIResponse)
_EventT_co = TypeVar("_EventT_co", bound=types._APIResponse, covariant=True)
_FinalT_co = TypeVar("_FinalT_co", bound=types._APIResponse, covariant=True)
# The server can return a standard list even when client_version is set.
_LIST_RESPONSE: TypeAdapter[types.ListModelsResponse] = TypeAdapter(
    types.ListModelsResponse
)


class _ResponseOptions(types.ResponseCreateParams, total=False):
    input: types.ResponseInput | None
    tools: types.ResponseTools | None
    tool_choice: types.ResponseToolChoice | None
    text: types.ResponseTextParam | None
    http_options: types.HttpOptionsInput | None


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
    data = client._decode_json(response)
    if client._strict_response_validation or not isinstance(data, dict):
        result = _LIST_RESPONSE.validate_python(data, context="api_response")
    elif "models" in data and not isinstance(data.get("data"), list):
        result = client._process_response_data(types.CodexModelsResponse, data)
    else:
        result = client._process_response_data(types.OpenAIModelsResponse, data)
    result.http_response = response.metadata()
    client._api_client._verify_response(result)
    return result


def _decode_response(
    client: _client._BaseClient[BaseApiClient],
    response: types.HttpResponse,
    result_type: type[_ResponseT],
    text_format: types._OutputFormat = None,
) -> _ResponseT:
    data = client._decode_json(response)
    result = client._process_response_data(result_type, data)
    if isinstance(result, types._APIResponse):
        result.http_response = response.metadata()
    if isinstance(result, types.Response):
        result._text_format = text_format
    client._api_client._verify_response(result)
    return result


class _State(Protocol[_EventT_co, _FinalT_co]):
    budget: JsonBudget
    def add(self, data: dict[str, Any]) -> _EventT_co: ...
    def finish(self, done: bool) -> _FinalT_co: ...


def _decode_event(
    client: _client._BaseClient[BaseApiClient],
    response: types.HttpResponse,
    state: _State[_EventT_co, _FinalT_co],
    text_format: types._OutputFormat,
) -> _EventT_co | None:
    if response.event == "message" and response.body == "[DONE]":
        return None
    data = client._decode_json(response, state.budget)
    if response.event is None:
        if data.get("type") == "response.failed" or data.get("error") is not None:
            raise types.ApiError("OpenAI error", response, data)
        raise types.StreamError("Expected OpenAI SSE, received a JSON document.")
    if client._gateway_compatibility and response.event and response.event.startswith("response."):
        data.setdefault("type", response.event)
    if response.event != "message" and response.event != data.get("type"):
        raise types.StreamError("OpenAI SSE event name disagrees with the JSON type.")
    try:
        event = state.add(data)
    except ValueError as exc:
        # A gateway can emit a synthetic failure even after streaming an
        # upstream response with a different ID. Never disguise it as EOF.
        if data.get("type") == "response.failed":
            raise types.ApiError("OpenAI stream error", response, data) from exc
        raise
    event.http_response = response.metadata()
    if isinstance(event, types.ResponseStreamEvent) and event.response is not None:
        event.response._text_format = text_format
    client._api_client._verify_response(event)
    return event


def _finish(
    state: _State[_EventT_co, _FinalT_co],
    last: types.HttpResponse | None,
    done: bool,
    text_format: types._OutputFormat,
) -> _FinalT_co:
    final = state.finish(done)
    if last is not None:
        final.http_response = last.metadata()
    if isinstance(final, types.Response):
        final._text_format = text_format
    return final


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
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ListModelsParams],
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
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.CountTokensParams],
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
        stream: Literal[False] = False,
        **params: Unpack[_ResponseOptions],
    ) -> types.Response: ...

    @overload
    def create_response(
        self,
        *,
        model: str,
        stream: Literal[True],
        **params: Unpack[_ResponseOptions],
    ) -> types.Stream[types.ResponseStreamEvent, types.Response]: ...

    def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        stream: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ResponseCreateParams],
    ) -> types.Response | types.Stream[types.ResponseStreamEvent, types.Response]:
        """Create a response or stream named Responses API events.

        Input accepts messages, bare multimodal parts and prior output items.
        Python tools are declared only. Use call.to_tool_output() and
        response.next_input() to continue, using the final response for streams.
        A Pydantic model in text["format"] enables typed output_parsed.
        Stream.get_final_response() drains and returns the terminal response,
        including failed or incomplete statuses. Use a context for early exit.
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
                path, body, http_options, ResponseState(self._strict_response_validation, gateway=self._gateway_compatibility), text_format
            )
        response = self._api_client.request("post", path, body, http_options)
        return _decode_response(self, response, types.Response, text_format)

    @overload
    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        stream: Literal[False] = False,
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ChatCompletionCreateParams],
    ) -> types.ChatCompletion: ...

    @overload
    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        stream: Literal[True],
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ChatCompletionCreateParams],
    ) -> types.Stream[types.ChatCompletionChunk, types.ChatCompletion]: ...

    def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        stream: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ChatCompletionCreateParams],
    ) -> types.ChatCompletion | types.Stream[types.ChatCompletionChunk, types.ChatCompletion]:
        """Create a chat completion or stream incremental choice deltas.

        A previous choice.message can be passed alongside message dictionaries.
        Stream.get_final_response() consumes the stream through [DONE].
        """
        body = _requests.prepare_create_chat_completion(
            model, messages, params, stream=stream
        )
        path = "chat/completions"
        if stream:
            body, options = self._api_client.prepare_post(body, http_options)
            return self._stream(path, body, options, ChatState(body, gateway=self._gateway_compatibility))
        response = self._api_client.request("post", path, body, http_options)
        return _decode_response(self, response, types.ChatCompletion)

    def _stream(
        self,
        path: str,
        body: dict[str, object],
        http_options: types.HttpOptionsInput | _PostOptions | None,
        state: _State[_EventT_co, _FinalT_co],
        text_format: types._OutputFormat = None,
    ) -> types.Stream[_EventT_co, _FinalT_co]:
        def events(result: Result[_FinalT_co]) -> Generator[_EventT_co, None, None]:
            responses = self._api_client.request_streamed(
                "post", path, body, http_options
            )
            last = None
            done = False
            with close_stream(responses):
                for response in responses:
                    if self._gateway_compatibility and _client.is_heartbeat(response):
                        continue
                    event = _decode_event(self, response, state, text_format)
                    if event is None:
                        done = True
                        break
                    last = response
                    yield event
                    if self._gateway_compatibility and isinstance(state, ResponseState) and state.final is not None:
                        break
            if self._gateway_compatibility and isinstance(state, ChatState) and last is not None and last.framed:
                done = True
            result.value = _finish(state, last, done, text_format)

        return types.Stream(events)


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
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ListModelsParams],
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
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.CountTokensParams],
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
        stream: Literal[False] = False,
        **params: Unpack[_ResponseOptions],
    ) -> types.Response: ...

    @overload
    async def create_response(
        self,
        *,
        model: str,
        stream: Literal[True],
        **params: Unpack[_ResponseOptions],
    ) -> types.AsyncStream[types.ResponseStreamEvent, types.Response]: ...

    async def create_response(
        self,
        *,
        model: str,
        input: types.ResponseInput | None = None,
        tools: types.ResponseTools | None = None,
        tool_choice: types.ResponseToolChoice | None = None,
        text: types.ResponseTextParam | None = None,
        stream: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ResponseCreateParams],
    ) -> types.Response | types.AsyncStream[types.ResponseStreamEvent, types.Response]:
        """Create a response or stream named Responses API events.

        Input accepts messages, bare multimodal parts and prior output items.
        Python tools are declared only. Use call.to_tool_output() and
        response.next_input() to continue, using the final response for streams.
        A Pydantic model in text["format"] enables typed output_parsed.
        Stream.get_final_response() drains and returns the terminal response,
        including failed or incomplete statuses. Use a context for early exit.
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
                path, body, http_options, ResponseState(self._strict_response_validation, gateway=self._gateway_compatibility), text_format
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
        stream: Literal[False] = False,
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ChatCompletionCreateParams],
    ) -> types.ChatCompletion: ...

    @overload
    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        stream: Literal[True],
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ChatCompletionCreateParams],
    ) -> types.AsyncStream[types.ChatCompletionChunk, types.ChatCompletion]: ...

    async def create_chat_completion(
        self,
        *,
        model: str,
        messages: types.ChatMessages,
        stream: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ChatCompletionCreateParams],
    ) -> types.ChatCompletion | types.AsyncStream[types.ChatCompletionChunk, types.ChatCompletion]:
        """Create a chat completion or stream incremental choice deltas.

        A previous choice.message can be passed alongside message dictionaries.
        Stream.get_final_response() consumes the stream through [DONE].
        """
        body = _requests.prepare_create_chat_completion(
            model, messages, params, stream=stream
        )
        path = "chat/completions"
        if stream:
            body, options = self._api_client.prepare_post(body, http_options)
            return self._stream(path, body, options, ChatState(body, gateway=self._gateway_compatibility))
        response = await self._api_client.async_request(
            "post", path, body, http_options
        )
        return _decode_response(self, response, types.ChatCompletion)

    def _stream(
        self,
        path: str,
        body: dict[str, object],
        http_options: types.HttpOptionsInput | _PostOptions | None,
        state: _State[_EventT_co, _FinalT_co],
        text_format: types._OutputFormat = None,
    ) -> types.AsyncStream[_EventT_co, _FinalT_co]:
        async def events(result: Result[_FinalT_co]) -> AsyncGenerator[_EventT_co, None]:
            responses = await self._api_client.async_request_streamed(
                "post", path, body, http_options
            )
            last = None
            done = False
            async with aclose_stream(responses):
                async for response in responses:
                    if self._gateway_compatibility and _client.is_heartbeat(response):
                        continue
                    event = _decode_event(self, response, state, text_format)
                    if event is None:
                        done = True
                        break
                    last = response
                    yield event
                    if self._gateway_compatibility and isinstance(state, ResponseState) and state.final is not None:
                        break
            if self._gateway_compatibility and isinstance(state, ChatState) and last is not None and last.framed:
                done = True
            result.value = _finish(state, last, done, text_format)

        return types.AsyncStream(events)
