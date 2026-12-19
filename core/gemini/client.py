"""Public synchronous and asynchronous Gemini clients."""

import json
from collections.abc import AsyncGenerator, Generator
from contextlib import aclosing, closing
from enum import EnumMeta
from functools import partial
from typing import Any, Literal, TypeVar, Unpack, overload

import httpx2
from pydantic import TypeAdapter

from ..common import _client
from . import _continuation, _function_calling, _requests, types
from ._api_client import BaseApiClient
from .pagers import AsyncPager, Pager

_Contents = types.ContentListUnion
_Response = types.GenerateContentResponse
_ResponseT = TypeVar(
    "_ResponseT",
    types.GenerateContentResponse,
    types.CountTokensResponse,
    types.Model,
    types.ListModelsResponse,
)


def _tool_http_options(
    http_options: types.HttpOptionsInput | None, tools: object
) -> types.HttpOptions | None:
    """Keep the remote declarations consistent with locally registered functions."""
    if http_options is None:
        return None
    options = types.HttpOptions.model_validate(http_options)
    if options.extra_body:
        for key, value in options.extra_body.items():
            if key.replace("_", "").lower() == "tools" and value != tools:
                raise ValueError(
                    "extra_body cannot replace tools during automatic calling."
                )
    return options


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
    schema: Any = None,
    should_return_http_response: bool = False,
) -> _ResponseT:
    """Verify the final result, including structured output or the raw response."""
    if should_return_http_response:
        result = client._process_response_data(result_type, {"http_response": response})
    else:
        data = json.loads(response.body or "")
        if result_type is types.Model:
            data = _model_data(data)
        elif result_type is types.ListModelsResponse and isinstance(data, dict):
            _model_page(data)
        result = client._process_response_data(result_type, data)
        if isinstance(
            result,
            (
                types.GenerateContentResponse,
                types.CountTokensResponse,
                types.ListModelsResponse,
            ),
        ):
            result.http_response = types.HttpResponse(headers=response.headers)
        if isinstance(result, types.GenerateContentResponse):
            result.parsed = _parse_structured_output(result, schema)
    client._api_client._verify_response(result)
    return result


def _parse_structured_output(
    response: types.GenerateContentResponse, schema: Any
) -> Any:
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


class Client(_client.SyncClient[BaseApiClient]):
    """Synchronous Gemini generation, model queries and token counting."""

    _api_client_type = BaseApiClient

    def get(
        self, *, model: str, http_options: types.HttpOptionsInput | None = None
    ) -> types.Model:
        path = _requests.model_path(model)
        response = self._api_client.request("get", path, {}, http_options)
        return _decode_response(self, response, types.Model)

    def _list(
        self,
        *,
        params: types.ListModelsParams,
        http_options: types.HttpOptionsInput | None,
    ) -> types.ListModelsResponse:
        path, query = _requests.prepare_list_models(params)
        response = self._api_client.request("get", path, {}, http_options, params=query)
        return _decode_response(self, response, types.ListModelsResponse)

    def list(
        self,
        *,
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ListModelsParams],
    ) -> Pager[types.Model]:
        """Fetch the first page and reuse its HTTP options for subsequent pages."""
        params = _requests.list_params(params)
        fetch = partial(self._list, http_options=http_options)
        first = fetch(params=params)
        return Pager("models", fetch, first, params)

    def count_tokens(
        self,
        *,
        model: str,
        contents: _Contents,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.CountTokensResponse:
        path = f"{_requests.model_path(model)}:countTokens"
        body: dict[str, object] = {"contents": _requests.contents_body(contents)}
        response = self._api_client.request("post", path, body, http_options)
        return _decode_response(self, response, types.CountTokensResponse)

    @overload
    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        system_instruction: types.ContentUnion | None = None,
        tools: types.Tools | None = None,
        tool_config: types.ToolConfigParam | None = None,
        response_schema: Any = None,
        response_json_schema: dict[str, Any] | None = None,
        generation_config: types.GenerationConfig | None = None,
        automatic_function_calling: types.AutomaticFunctionCallingConfig | None = None,
        automatic_continuation: bool = True,
        should_return_http_response: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        stream: Literal[False] = False,
        **params: Unpack[types.GenerateContentParams],
    ) -> _Response: ...

    @overload
    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        system_instruction: types.ContentUnion | None = None,
        tools: types.Tools | None = None,
        tool_config: types.ToolConfigParam | None = None,
        response_schema: Any = None,
        response_json_schema: dict[str, Any] | None = None,
        generation_config: types.GenerationConfig | None = None,
        automatic_function_calling: types.AutomaticFunctionCallingConfig | None = None,
        automatic_continuation: bool = True,
        should_return_http_response: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        stream: Literal[True],
        **params: Unpack[types.GenerateContentParams],
    ) -> Generator[_Response, None, None]: ...

    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        system_instruction: types.ContentUnion | None = None,
        tools: types.Tools | None = None,
        tool_config: types.ToolConfigParam | None = None,
        response_schema: Any = None,
        response_json_schema: dict[str, Any] | None = None,
        generation_config: types.GenerationConfig | None = None,
        automatic_function_calling: types.AutomaticFunctionCallingConfig | None = None,
        automatic_continuation: bool = True,
        should_return_http_response: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        stream: bool = False,
        **params: Unpack[types.GenerateContentParams],
    ) -> _Response | Generator[_Response, None, None]:
        """Generate content with optional automatic continuation and Python tools.

        Pass top-level fields as keywords and use generation_config for sampling
        and output settings. Pass candidate.content back intact to retain signatures.
        Set automatic_function_calling.disable to handle calls manually.
        """
        if stream and should_return_http_response:
            raise ValueError("Raw HTTP responses are unavailable when streaming.")
        method = "streamGenerateContent" if stream else "generateContent"
        path = f"{_requests.model_path(model)}:{method}"
        normalized = _requests.normalize_tools(tools)
        options = (
            _requests.snake_keys(automatic_function_calling)
            if automatic_function_calling
            else None
        )
        automatic = _function_calling.prepare(normalized, options)
        body = _requests.prepare_create(
            contents,
            params,
            system_instruction=system_instruction,
            tools=normalized if tools is not None else None,
            tool_config=tool_config,
            generation_config=generation_config,
            response_schema=response_schema,
            response_json_schema=response_json_schema,
        )
        schema = (
            response_schema if response_schema is not None else response_json_schema
        )
        limit, functions = automatic or (1, {})
        if functions and limit > 1 and not should_return_http_response:
            http_options = _tool_http_options(http_options, body["tools"])
        include_history = automatic is not None and not (
            options and options.get("ignore_call_history")
        )
        if stream:
            return self._create_stream(
                path,
                body,
                contents,
                http_options,
                schema,
                automatic_continuation,
                limit,
                functions,
                include_history,
            )

        history: list[types.Content] = []
        for remaining in reversed(range(limit)):
            result: _Response | None = None
            token = None
            while True:
                response = self._api_client.request(
                    "post", path, _requests.resume(body, token), http_options
                )
                part = _decode_response(
                    self, response, _Response, schema, should_return_http_response
                )
                result = (
                    part
                    if result is None
                    else _continuation.merge_responses(result, part)
                )
                if token is not None:
                    result.parsed = _parse_structured_output(result, schema)
                token = (
                    _continuation.next_token(part) if automatic_continuation else None
                )
                if not token:
                    break
            # Leave the final tool call for the caller when no round remains.
            model_turn = result._first_content
            if not remaining or not functions or model_turn is None:
                break
            replies = _function_calling.get_function_response_parts(result, functions)
            if not replies:
                break
            history = _requests.function_followup(
                contents, history, [model_turn], replies
            )
            body = _requests.followup_body(body, history)

        if include_history:
            result.automatic_function_calling_history = history
        return result

    def _create_stream(
        self,
        path: str,
        body: dict[str, Any],
        contents: _Contents,
        http_options: types.HttpOptionsInput | None,
        schema: Any,
        automatic_continuation: bool,
        limit: int,
        functions: _function_calling._FunctionMap,
        include_history: bool,
    ) -> Generator[_Response, None, None]:
        history: list[types.Content] = []
        for remaining in reversed(range(limit)):
            model_output: list[types.Content] = []
            replies: list[types.Part] = []
            stream = self._stream_turn(
                path, body, http_options, schema, automatic_continuation
            )
            with closing(stream):
                for chunk in stream:
                    model_turn = chunk._first_content
                    if remaining and functions and model_turn is not None:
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
            history = _requests.function_followup(
                contents, history, model_output, replies
            )
            body = _requests.followup_body(body, history)

    def _stream_turn(
        self,
        path: str,
        body: dict[str, Any],
        http_options: types.HttpOptionsInput | None,
        schema: Any,
        automatic_continuation: bool,
    ) -> Generator[_Response, None, None]:
        state = _continuation.StreamContinuation(automatic_continuation)
        while True:
            token = state.start_hop()
            error = None
            try:
                responses = self._api_client.request_streamed(
                    "post",
                    path,
                    _requests.resume(body, token),
                    http_options,
                    params={"alt": "sse"},
                )
                try:
                    for response in responses:
                        yield state.observe(
                            _decode_response(self, response, _Response, schema)
                        )
                finally:
                    if close := getattr(responses, "close", None):
                        close()
            except httpx2.HTTPError as exc:
                error = exc
            if not state.end_hop(error):
                return


class AsyncClient(_client.AsyncClient[BaseApiClient]):
    """Asynchronous Gemini generation, model queries and token counting."""

    _api_client_type = BaseApiClient

    async def get(
        self, *, model: str, http_options: types.HttpOptionsInput | None = None
    ) -> types.Model:
        path = _requests.model_path(model)
        response = await self._api_client.async_request("get", path, {}, http_options)
        return _decode_response(self, response, types.Model)

    async def _list(
        self,
        *,
        params: types.ListModelsParams,
        http_options: types.HttpOptionsInput | None,
    ) -> types.ListModelsResponse:
        path, query = _requests.prepare_list_models(params)
        response = await self._api_client.async_request(
            "get", path, {}, http_options, params=query
        )
        return _decode_response(self, response, types.ListModelsResponse)

    async def list(
        self,
        *,
        http_options: types.HttpOptionsInput | None = None,
        **params: Unpack[types.ListModelsParams],
    ) -> AsyncPager[types.Model]:
        """Fetch the first page and reuse its HTTP options for subsequent pages."""
        params = _requests.list_params(params)
        fetch = partial(self._list, http_options=http_options)
        first = await fetch(params=params)
        return AsyncPager("models", fetch, first, params)

    async def count_tokens(
        self,
        *,
        model: str,
        contents: _Contents,
        http_options: types.HttpOptionsInput | None = None,
    ) -> types.CountTokensResponse:
        path = f"{_requests.model_path(model)}:countTokens"
        body: dict[str, object] = {"contents": _requests.contents_body(contents)}
        response = await self._api_client.async_request(
            "post", path, body, http_options
        )
        return _decode_response(self, response, types.CountTokensResponse)

    @overload
    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        system_instruction: types.ContentUnion | None = None,
        tools: types.Tools | None = None,
        tool_config: types.ToolConfigParam | None = None,
        response_schema: Any = None,
        response_json_schema: dict[str, Any] | None = None,
        generation_config: types.GenerationConfig | None = None,
        automatic_function_calling: types.AutomaticFunctionCallingConfig | None = None,
        automatic_continuation: bool = True,
        should_return_http_response: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        stream: Literal[False] = False,
        **params: Unpack[types.GenerateContentParams],
    ) -> _Response: ...

    @overload
    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        system_instruction: types.ContentUnion | None = None,
        tools: types.Tools | None = None,
        tool_config: types.ToolConfigParam | None = None,
        response_schema: Any = None,
        response_json_schema: dict[str, Any] | None = None,
        generation_config: types.GenerationConfig | None = None,
        automatic_function_calling: types.AutomaticFunctionCallingConfig | None = None,
        automatic_continuation: bool = True,
        should_return_http_response: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        stream: Literal[True],
        **params: Unpack[types.GenerateContentParams],
    ) -> AsyncGenerator[_Response, None]: ...

    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        system_instruction: types.ContentUnion | None = None,
        tools: types.Tools | None = None,
        tool_config: types.ToolConfigParam | None = None,
        response_schema: Any = None,
        response_json_schema: dict[str, Any] | None = None,
        generation_config: types.GenerationConfig | None = None,
        automatic_function_calling: types.AutomaticFunctionCallingConfig | None = None,
        automatic_continuation: bool = True,
        should_return_http_response: bool = False,
        http_options: types.HttpOptionsInput | None = None,
        stream: bool = False,
        **params: Unpack[types.GenerateContentParams],
    ) -> _Response | AsyncGenerator[_Response, None]:
        """Generate content with optional automatic continuation and Python tools.

        Pass top-level fields as keywords and use generation_config for sampling
        and output settings. Pass candidate.content back intact to retain signatures.
        Set automatic_function_calling.disable to handle calls manually.
        """
        if stream and should_return_http_response:
            raise ValueError("Raw HTTP responses are unavailable when streaming.")
        method = "streamGenerateContent" if stream else "generateContent"
        path = f"{_requests.model_path(model)}:{method}"
        normalized = _requests.normalize_tools(tools)
        options = (
            _requests.snake_keys(automatic_function_calling)
            if automatic_function_calling
            else None
        )
        automatic = _function_calling.prepare(normalized, options, allow_async=True)
        body = _requests.prepare_create(
            contents,
            params,
            system_instruction=system_instruction,
            tools=normalized if tools is not None else None,
            tool_config=tool_config,
            generation_config=generation_config,
            response_schema=response_schema,
            response_json_schema=response_json_schema,
        )
        schema = (
            response_schema if response_schema is not None else response_json_schema
        )
        limit, functions = automatic or (1, {})
        if functions and limit > 1 and not should_return_http_response:
            http_options = _tool_http_options(http_options, body["tools"])
        include_history = automatic is not None and not (
            options and options.get("ignore_call_history")
        )
        if stream:
            return self._create_stream(
                path,
                body,
                contents,
                http_options,
                schema,
                automatic_continuation,
                limit,
                functions,
                include_history,
            )

        history: list[types.Content] = []
        for remaining in reversed(range(limit)):
            result: _Response | None = None
            token = None
            while True:
                response = await self._api_client.async_request(
                    "post", path, _requests.resume(body, token), http_options
                )
                part = _decode_response(
                    self, response, _Response, schema, should_return_http_response
                )
                result = (
                    part
                    if result is None
                    else _continuation.merge_responses(result, part)
                )
                if token is not None:
                    result.parsed = _parse_structured_output(result, schema)
                token = (
                    _continuation.next_token(part) if automatic_continuation else None
                )
                if not token:
                    break
            # Leave the final tool call for the caller when no round remains.
            model_turn = result._first_content
            if not remaining or not functions or model_turn is None:
                break
            replies = await _function_calling.get_function_response_parts_async(
                result, functions
            )
            if not replies:
                break
            history = _requests.function_followup(
                contents, history, [model_turn], replies
            )
            body = _requests.followup_body(body, history)

        if include_history:
            result.automatic_function_calling_history = history
        return result

    async def _create_stream(
        self,
        path: str,
        body: dict[str, Any],
        contents: _Contents,
        http_options: types.HttpOptionsInput | None,
        schema: Any,
        automatic_continuation: bool,
        limit: int,
        functions: _function_calling._FunctionMap,
        include_history: bool,
    ) -> AsyncGenerator[_Response, None]:
        history: list[types.Content] = []
        for remaining in reversed(range(limit)):
            model_output: list[types.Content] = []
            replies: list[types.Part] = []
            stream = self._stream_turn(
                path, body, http_options, schema, automatic_continuation
            )
            async with aclosing(stream):
                async for chunk in stream:
                    model_turn = chunk._first_content
                    if remaining and functions and model_turn is not None:
                        model_output.append(model_turn)
                        replies.extend(
                            await _function_calling.get_function_response_parts_async(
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
            history = _requests.function_followup(
                contents, history, model_output, replies
            )
            body = _requests.followup_body(body, history)

    async def _stream_turn(
        self,
        path: str,
        body: dict[str, Any],
        http_options: types.HttpOptionsInput | None,
        schema: Any,
        automatic_continuation: bool,
    ) -> AsyncGenerator[_Response, None]:
        state = _continuation.StreamContinuation(automatic_continuation)
        while True:
            token = state.start_hop()
            error = None
            try:
                responses = await self._api_client.async_request_streamed(
                    "post",
                    path,
                    _requests.resume(body, token),
                    http_options,
                    params={"alt": "sse"},
                )
                async with aclosing(responses):
                    async for response in responses:
                        yield state.observe(
                            _decode_response(self, response, _Response, schema)
                        )
            except httpx2.HTTPError as exc:
                error = exc
            if not state.end_hop(error):
                return
