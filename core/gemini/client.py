"""Public synchronous and asynchronous Gemini clients."""

import json
from collections.abc import AsyncGenerator, Generator, Iterator
from contextlib import aclosing, closing
from enum import EnumMeta
from typing import Any, Literal, TypeVar, overload

import httpx2
from pydantic import TypeAdapter

from ..common import _client
from . import _continuation, _function_calling, _requests, types
from ._api_client import BaseApiClient
from .pagers import AsyncPager, Pager

_Contents = types.ContentListUnion
_Params = types.GenerateContentParams | None
_Response = types.GenerateContentResponse
_ResponseT = TypeVar(
    "_ResponseT",
    types.GenerateContentResponse,
    types.CountTokensResponse,
    types.Model,
    types.ListModelsResponse,
)


def _model_data(data: Any) -> Any:
    """Tuned-model endpoints place tuning metadata directly on each model."""
    if (
        not isinstance(data, dict)
        or "tunedModelInfo" in data
        or "tuned_model_info" in data
    ):
        return data
    keys = ("baseModel", "createTime", "updateTime")
    tuning = {key: data.pop(key) for key in keys if key in data}
    if tuning:
        data["tunedModelInfo"] = tuning
    return data


def _model_page(data: dict[str, Any]) -> None:
    for key in ("models", "tunedModels", "publisherModels"):
        if data.get(key) is not None:
            models = data.pop(key)
            if isinstance(models, list):
                models = [_model_data(model) for model in models]
            data["models"] = models
            return
    if "models" in data:
        data["models"] = []


def _decode_response(
    client: _client._BaseClient[BaseApiClient],
    response: types.HttpResponse,
    result_type: type[_ResponseT],
    params: types.GenerateContentParams | None = None,
) -> _ResponseT:
    """Verify the final result, including structured output or the raw response."""
    if params and params.get("should_return_http_response"):
        result = client._process_response_data(result_type, {"http_response": response})
    else:
        data = json.loads(response.body or "")
        if result_type is types.Model:
            data = _model_data(data)
        elif result_type is types.ListModelsResponse and isinstance(data, dict):
            _model_page(data)
        result = client._process_response_data(result_type, data)
        if not isinstance(result, types.Model):
            result.http_response = types.HttpResponse(headers=response.headers)
        if isinstance(result, types.GenerateContentResponse):
            result.parsed = _parse_structured_output(result, params)
    client._api_client._verify_response(result)
    return result


def _parse_structured_output(
    response: types.GenerateContentResponse, params: types.GenerateContentParams | None
) -> Any:
    if params is None:
        return None
    schema = params.get("response_schema")
    if schema is None:
        schema = params.get("response_json_schema")
    if schema is None:
        return None

    text = response.text
    if text is None:
        return None
    try:
        if isinstance(schema, dict):
            return json.loads(text)
        if isinstance(schema, EnumMeta):
            # text/x.enum can return a bare value instead of JSON.
            try:
                return schema(text)
            except ValueError:
                pass
        return TypeAdapter(schema).validate_json(text)
    except ValueError:
        # Truncated or schema-incompatible output is still available as text.
        return None


class _ContentContinuation:
    """Combine complete responses and prepare the next request, if needed."""

    def __init__(self, params: types.GenerateContentParams | None) -> None:
        self.params = params
        self.result: types.GenerateContentResponse | None = None

    def observe(self, response: types.GenerateContentResponse) -> bool:
        resumed = self.result is not None
        if self.result is None:
            self.result = response
        else:
            self.result = _continuation.merge_responses(self.result, response)
        if self.params and self.params.get("automatic_continuation") is False:
            return False

        token = _continuation.next_token(response)
        if token:
            self.params = {**(self.params or {}), "continuation_token": token}
            return True

        # A JSON value can span multiple continuation responses.
        if resumed:
            self.result.parsed = _parse_structured_output(self.result, self.params)
        return False


class Client(_client.SyncClient[BaseApiClient]):
    """Synchronous Gemini generation, model queries and token counting."""

    _api_client_type = BaseApiClient

    def get(
        self, *, model: str, params: types.GetModelParams | None = None
    ) -> types.Model:
        """Fetch metadata for a base or tuned model."""
        path, options = _requests.prepare_get_model(model, params)
        response = self._api_client.request("get", path, {}, options)
        return _decode_response(self, response, types.Model)

    def _list(
        self, *, params: types.ListModelsParams | None = None
    ) -> types.ListModelsResponse:
        """Fetch a single page of models."""
        params = params or {}
        path, query = _requests.prepare_list_models(params)
        response = self._api_client.request(
            "get", path, {}, params.get("http_options"), params=query
        )
        return _decode_response(self, response, types.ListModelsResponse)

    def list(
        self, *, params: types.ListModelsParams | None = None
    ) -> Pager[types.Model]:
        """Fetch the first page and load subsequent pages during iteration."""
        params = _requests.list_params(params)
        return Pager("models", self._list, self._list(params=params), params)

    def count_tokens(
        self,
        *,
        model: str,
        contents: _Contents,
        params: types.CountTokensParams | None = None,
    ) -> types.CountTokensResponse:
        """Count text and multimodal input tokens using the model's countTokens API."""
        path, request, options = _requests.prepare_count_tokens(model, contents, params)
        response = self._api_client.request("post", path, request, options)
        return _decode_response(self, response, types.CountTokensResponse)

    @overload
    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
        stream: Literal[False] = False,
    ) -> _Response: ...

    @overload
    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
        stream: Literal[True],
    ) -> Iterator[_Response]: ...

    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
        stream: bool = False,
    ) -> _Response | Iterator[_Response]:
        """Generate a response or iterate over chunks with stream=True.

        Pass a previous candidate.content directly to keep message boundaries
        and thought signatures. Continuations and Python tools run automatically.
        Set automatic_function_calling.disable to handle tool calls manually.
        """
        if stream:
            return self._create_stream(model=model, contents=contents, params=params)
        params = _requests.content_params(params)
        automatic = _function_calling.prepare(params)
        if automatic is None:
            return self._generate_content_with_continuation(
                model=model, contents=contents, params=params
            )

        remaining, functions = automatic
        history: list[types.Content] = []
        while True:
            response = self._generate_content_with_continuation(
                model=model, contents=history or contents, params=params
            )
            remaining -= 1
            # Never run a tool if there is no model call left to submit its result.
            if not remaining or not functions:
                break
            model_turn = response._first_content
            if model_turn is None:
                break
            replies = _function_calling.get_function_response_parts(response, functions)
            if not replies:
                break

            history, params = _requests.function_followup(
                contents, history, [model_turn], replies, params
            )

        options = params.get("automatic_function_calling") if params else None
        if not options or not options.get("ignore_call_history"):
            response.automatic_function_calling_history = history
        return response

    def _create_stream(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> Iterator[types.GenerateContentResponse]:
        """Stream model events across continuations and Python tool calls.

        Registered functions run as their calls arrive. Their replies are sent
        together at the end of the turn. Set automatic_function_calling.disable
        to handle calls manually.
        """
        params = _requests.content_params(params)
        automatic = _function_calling.prepare(params)
        if automatic is None or not automatic[1]:
            yield from self._generate_content_stream_with_continuation(
                model=model, contents=contents, params=params
            )
            return

        remaining, functions = automatic
        options = params.get("automatic_function_calling") if params else None
        include_history = not options or not options.get("ignore_call_history")
        history: list[types.Content] = []
        while remaining:
            remaining -= 1
            model_output: list[types.Content] = []
            replies: list[types.Part] = []
            stream = self._generate_content_stream_with_continuation(
                model=model, contents=history or contents, params=params
            )
            with closing(stream):
                for chunk in stream:
                    # On the last turn, leave calls for the caller to answer.
                    model_turn = chunk._first_content
                    if remaining and model_turn is not None:
                        model_output.append(model_turn)
                        replies.extend(
                            _function_calling.get_function_response_parts(
                                chunk, functions
                            )
                        )
                    if include_history and history:
                        chunk = chunk.model_copy(
                            update={"automatic_function_calling_history": history}
                        )
                    yield chunk

            if not replies:
                return
            history, params = _requests.function_followup(
                contents, history, model_output, replies, params
            )

    def _generate_content(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> types.GenerateContentResponse:
        """Send a single non-streaming generateContent request."""
        path, request, options = _requests.prepare_create(
            model, contents, params, stream=False
        )
        response = self._api_client.request("post", path, request, options)
        return _decode_response(self, response, _Response, params)

    def _generate_content_stream(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> Generator[_Response, None, None]:
        """Yield each event from a single streamGenerateContent request."""
        path, request, options = _requests.prepare_create(
            model, contents, params, stream=True
        )
        responses = self._api_client.request_streamed(
            "post", path, request, options, params={"alt": "sse"}
        )
        # A caller-supplied replay client may return a plain iterator.
        try:
            for response in responses:
                yield _decode_response(self, response, _Response, params)
        finally:
            if close := getattr(responses, "close", None):
                close()

    def _generate_content_with_continuation(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> types.GenerateContentResponse:
        """Follow continuation tokens by default and return one combined response."""
        state = _ContentContinuation(params)
        while True:
            response = self._generate_content(
                model=model, contents=contents, params=state.params
            )
            if not state.observe(response):
                assert state.result is not None
                return state.result

    def _generate_content_stream_with_continuation(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> Generator[_Response, None, None]:
        """Stream events across requests, resuming from the latest checkpoint."""
        state = _continuation.StreamContinuation(params)
        while True:
            call_params = state.start_hop()
            error = None
            try:
                stream = self._generate_content_stream(
                    model=model, contents=contents, params=call_params
                )
                with closing(stream):
                    for chunk in stream:
                        yield state.observe(chunk)
            except httpx2.HTTPError as exc:
                error = exc
            if not state.end_hop(error):
                return


class AsyncClient(_client.AsyncClient[BaseApiClient]):
    """Asynchronous Gemini generation, model queries and token counting."""

    _api_client_type = BaseApiClient

    async def get(
        self, *, model: str, params: types.GetModelParams | None = None
    ) -> types.Model:
        """Fetch metadata for a base or tuned model."""
        path, options = _requests.prepare_get_model(model, params)
        response = await self._api_client.async_request("get", path, {}, options)
        return _decode_response(self, response, types.Model)

    async def _list(
        self, *, params: types.ListModelsParams | None = None
    ) -> types.ListModelsResponse:
        """Fetch a single page of models."""
        params = params or {}
        path, query = _requests.prepare_list_models(params)
        response = await self._api_client.async_request(
            "get", path, {}, params.get("http_options"), params=query
        )
        return _decode_response(self, response, types.ListModelsResponse)

    async def list(
        self, *, params: types.ListModelsParams | None = None
    ) -> AsyncPager[types.Model]:
        """Fetch the first page and load subsequent pages during async iteration."""
        params = _requests.list_params(params)
        first = await self._list(params=params)
        return AsyncPager("models", self._list, first, params)

    async def count_tokens(
        self,
        *,
        model: str,
        contents: _Contents,
        params: types.CountTokensParams | None = None,
    ) -> types.CountTokensResponse:
        """Count text and multimodal input tokens using the model's countTokens API."""
        path, request, options = _requests.prepare_count_tokens(model, contents, params)
        response = await self._api_client.async_request("post", path, request, options)
        return _decode_response(self, response, types.CountTokensResponse)

    @overload
    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
        stream: Literal[False] = False,
    ) -> _Response: ...

    @overload
    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
        stream: Literal[True],
    ) -> AsyncGenerator[_Response, None]: ...

    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
        stream: bool = False,
    ) -> _Response | AsyncGenerator[_Response, None]:
        """Await a response or an async iterator of chunks with stream=True.

        Pass a previous candidate.content directly to keep message boundaries
        and thought signatures. Continuations and Python tools run automatically.
        Set automatic_function_calling.disable to handle tool calls manually.
        """
        params = _requests.content_params(params)
        if stream:
            return self._create_stream(model=model, contents=contents, params=params)
        automatic = _function_calling.prepare(params, allow_async=True)
        if automatic is None:
            return await self._generate_content_with_continuation(
                model=model, contents=contents, params=params
            )

        remaining, functions = automatic
        history: list[types.Content] = []
        while True:
            response = await self._generate_content_with_continuation(
                model=model, contents=history or contents, params=params
            )
            remaining -= 1
            if not remaining or not functions:
                break
            model_turn = response._first_content
            if model_turn is None:
                break
            replies = await _function_calling.get_function_response_parts_async(
                response, functions
            )
            if not replies:
                break
            history, params = _requests.function_followup(
                contents, history, [model_turn], replies, params
            )

        options = params.get("automatic_function_calling") if params else None
        if not options or not options.get("ignore_call_history"):
            response.automatic_function_calling_history = history
        return response

    def _create_stream(
        self,
        *,
        model: str,
        contents: _Contents,
        params: types.GenerateContentParams | None,
    ) -> AsyncGenerator[types.GenerateContentResponse, None]:
        automatic = _function_calling.prepare(params, allow_async=True)
        if automatic is None or not automatic[1]:
            return self._generate_content_stream_with_continuation(
                model=model, contents=contents, params=params
            )

        limit, functions = automatic
        options = params.get("automatic_function_calling") if params else None
        include_history = not options or not options.get("ignore_call_history")

        async def events() -> AsyncGenerator[types.GenerateContentResponse, None]:
            call_params = params
            history: list[types.Content] = []
            for remaining in reversed(range(limit)):
                model_output: list[types.Content] = []
                replies: list[types.Part] = []
                stream = self._generate_content_stream_with_continuation(
                    model=model, contents=history or contents, params=call_params
                )
                async with aclosing(stream):
                    async for chunk in stream:
                        model_turn = chunk._first_content
                        if remaining and model_turn is not None:
                            model_output.append(model_turn)
                            parts = await _function_calling.get_function_response_parts_async(
                                chunk, functions
                            )
                            replies.extend(parts)
                        if include_history and history:
                            chunk = chunk.model_copy(
                                update={"automatic_function_calling_history": history}
                            )
                        yield chunk

                if not replies:
                    return
                history, call_params = _requests.function_followup(
                    contents, history, model_output, replies, call_params
                )

        return events()

    async def _generate_content(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> types.GenerateContentResponse:
        path, request, options = _requests.prepare_create(
            model, contents, params, stream=False
        )
        response = await self._api_client.async_request("post", path, request, options)
        return _decode_response(self, response, _Response, params)

    async def _generate_content_stream(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> AsyncGenerator[types.GenerateContentResponse, None]:
        path, request, options = _requests.prepare_create(
            model, contents, params, stream=True
        )
        responses = await self._api_client.async_request_streamed(
            "post", path, request, options, params={"alt": "sse"}
        )

        async with aclosing(responses):
            async for response in responses:
                yield _decode_response(self, response, _Response, params)

    async def _generate_content_with_continuation(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> types.GenerateContentResponse:
        state = _ContentContinuation(params)
        while True:
            response = await self._generate_content(
                model=model, contents=contents, params=state.params
            )
            if not state.observe(response):
                assert state.result is not None
                return state.result

    async def _generate_content_stream_with_continuation(
        self,
        *,
        model: str,
        contents: _Contents,
        params: _Params = None,
    ) -> AsyncGenerator[types.GenerateContentResponse, None]:
        state = _continuation.StreamContinuation(params)
        while True:
            call_params = state.start_hop()
            error = None
            try:
                stream = self._generate_content_stream(
                    model=model, contents=contents, params=call_params
                )
                async with aclosing(stream):
                    async for chunk in stream:
                        yield state.observe(chunk)
            except httpx2.HTTPError as exc:
                error = exc
            if not state.end_hop(error):
                return
