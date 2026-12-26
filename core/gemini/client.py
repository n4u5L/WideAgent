"""Public synchronous and asynchronous Gemini clients."""

from collections.abc import AsyncGenerator, Generator
from enum import EnumMeta
import json
from functools import partial
from typing import Any, Literal, NamedTuple, TypeVar, Unpack, overload

import httpx2
from pydantic import TypeAdapter

from ..common import _client
from ..common._api_client import _PostOptions
from ..common._json import loads
from ..common._result import Result, aclose_stream, close_stream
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


class _CreateOptions(types.GenerateContentParams, total=False):
    system_instruction: types.ContentUnion | None
    tools: types.Tools | None
    tool_config: types.ToolConfigParam | None
    response_schema: Any
    response_json_schema: dict[str, Any] | None
    generation_config: types.GenerationConfig | None
    automatic_function_calling: types.AutomaticFunctionCallingConfig | None
    automatic_continuation: bool
    should_return_http_response: bool
    http_options: types.HttpOptionsInput | None


class _Generation(NamedTuple):
    path: str
    body: dict[str, Any]
    http_options: _PostOptions
    schema: Any
    limit: int
    functions: _function_calling._FunctionMap
    include_history: bool


def _prepare_generation(
    client: BaseApiClient,
    model: str,
    contents: _Contents,
    params: types.GenerateContentParams,
    *,
    system_instruction: types.ContentUnion | None,
    tools: types.Tools | None,
    tool_config: types.ToolConfigParam | None,
    response_schema: Any,
    response_json_schema: dict[str, Any] | None,
    generation_config: types.GenerationConfig | None,
    automatic_function_calling: types.AutomaticFunctionCallingConfig | None,
    should_return_http_response: bool,
    http_options: types.HttpOptionsInput | None,
    stream: bool,
    allow_async: bool,
) -> _Generation:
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
    automatic = _function_calling.prepare(normalized, options, allow_async=allow_async)
    limit, functions = automatic or (1, {})
    include_history = automatic is not None and not (
        options and options.get("ignore_call_history")
    )
    if response_schema is not None and not isinstance(
        response_schema, (dict, EnumMeta, TypeAdapter)
    ):
        response_schema = TypeAdapter(response_schema)
    body = _requests.prepare_create(
        contents,
        params,
        system_instruction=system_instruction,
        tools=normalized if tools is not None else None,
        functions=functions,
        tool_config=tool_config,
        generation_config=generation_config,
        response_schema=response_schema,
        response_json_schema=response_json_schema,
    )
    schema = response_schema if response_schema is not None else response_json_schema
    merged, post_options = client.prepare_post(body, http_options)
    if functions and limit > 1 and not should_return_http_response and merged.get("tools") != body["tools"]:
        raise ValueError("extra_body cannot replace tools during automatic calling.")
    if "continuation_token" in merged:
        merged["continuationToken"] = merged.pop("continuation_token")
    return _Generation(
        path, merged, post_options, schema, limit, functions, include_history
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
    should_return_http_response: bool = False,
) -> _ResponseT:
    """Validate control fields before a response can drive continuation or tools."""
    if should_return_http_response:
        raw = response.metadata()
        raw.body = response.body
        result = client._process_response_data(result_type, {"http_response": raw})
    else:
        data = client._decode_json(response)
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
            result.http_response = response.metadata()
    client._api_client._verify_response(result)
    return result


def _observe(
    client: _client._BaseClient[BaseApiClient],
    response: types.HttpResponse,
    state: _continuation.Generation,
) -> _Response:
    body = response.body or ""
    data = client._decode_json(response, state.budget)
    if response.event not in (None, "message") and not client._gateway_compatibility:
        raise types.StreamError("Unexpected Gemini generation event.")
    if client._gateway_compatibility:
        usage = data.get("usageMetadata", data.get("usage_metadata"))
        if isinstance(usage, dict):
            changed = False
            for key, value in usage.items():
                if key.endswith(("TokenCount", "_token_count")) and isinstance(value, float):
                    usage[key] = int(value) if value.is_integer() else None
                    changed = True
            if changed:
                body = json.dumps(data, ensure_ascii=False)
    state.check_size(data, len(body.encode("utf-8")))
    # Strict JSON mode also accepts wire timestamps (modelStatus.retirementTime).
    # The first pass protects the envelope and bounds typed model creation.
    del data
    chunk = _Response.model_validate_json(body, strict=True, context="api_response")
    if not chunk.model_fields_set.intersection({
        "candidates", "usage_metadata", "prompt_feedback", "model_version",
        "response_id", "model_status",
    }):
        raise types.StreamError("Unexpected Gemini generation event.")
    chunk.parsed = None
    chunk.automatic_function_calling_history = None
    chunk.http_response = response.metadata()
    client._api_client._verify_response(chunk)
    return state.observe(chunk, allow_id_change=client._gateway_compatibility)


def _parse_structured_output(response: _Response, schema: Any) -> Any:
    candidate = response._first_candidate
    if (
        schema is None or candidate is None or candidate.finish_reason != "STOP"
        or response._prompt_blocked
        or any(part.function_call is not None for part in response._valid_parts())
    ):
        return None
    text = response.text
    if text is None:
        return None
    if isinstance(schema, EnumMeta):
        # text/x.enum can return a bare value instead of JSON.
        try:
            return schema(text)
        except ValueError:
            pass
    data = loads(text)
    if isinstance(schema, dict):
        return data
    if isinstance(schema, TypeAdapter):
        return schema.validate_json(text)
    return schema(data)


def _model_turn(
    response: _Response, request: _Generation, remaining: int
) -> types.Content | None:
    """Only one unblocked, complete candidate can authorize a batch of calls."""
    if (
        not remaining or not request.functions or len(response.candidates or ()) != 1
        or response._prompt_blocked
    ):
        return None
    candidate = response._first_candidate
    if candidate is None or candidate.finish_reason != "STOP":
        return None
    if any(rating.blocked for rating in candidate.safety_ratings or ()):
        return None
    content = candidate.content
    return content if content and content.role in (None, "model") else None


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
        stream: Literal[False] = False,
        **params: Unpack[_CreateOptions],
    ) -> _Response: ...

    @overload
    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        stream: Literal[True],
        **params: Unpack[_CreateOptions],
    ) -> types.Stream[_Response, _Response]: ...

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
    ) -> _Response | types.Stream[_Response, _Response]:
        """Generate content with optional automatic continuation and Python tools.

        Pass top-level fields as keywords and use generation_config for sampling
        and output settings. Pass candidate.content back intact to retain signatures.
        Automatic calls wait for STOP and complete arguments. Fragmented calls
        are returned for manual handling. Set automatic_function_calling.disable
        to handle all calls manually. For a stream, use a context manager
        for early exit and get_final_response() for the assembled answer.
        """
        request = _prepare_generation(
            self._api_client,
            model,
            contents,
            params,
            system_instruction=system_instruction,
            tools=tools,
            tool_config=tool_config,
            response_schema=response_schema,
            response_json_schema=response_json_schema,
            generation_config=generation_config,
            automatic_function_calling=automatic_function_calling,
            should_return_http_response=should_return_http_response,
            http_options=http_options,
            stream=stream,
            allow_async=False,
        )
        if stream:
            return types.Stream(
                lambda result: self._create_stream(request, automatic_continuation, result)
            )

        body = request.body
        history: list[types.Content] = []
        remaining = request.limit
        while True:
            remaining -= 1
            state = _continuation.Generation(automatic_continuation, body)
            while True:
                response = self._api_client.request(
                    "post", request.path, _requests.resume(body, state.start_hop()), request.http_options
                )
                if should_return_http_response:
                    return _decode_response(self, response, _Response, True)
                _observe(self, response, state)
                if not state.end_hop():
                    break
            result = state.result
            model_turn = _model_turn(result, request, remaining)
            if model_turn is None:
                break
            replies = _function_calling.response_parts(
                model_turn, request.functions
            )
            if not replies:
                break
            history, body = _requests.function_followup(body, history, model_turn, replies)

        result.parsed = _parse_structured_output(result, request.schema)
        if request.include_history:
            result.automatic_function_calling_history = history
        return result

    def _create_stream(
        self,
        request: _Generation,
        automatic_continuation: bool,
        final: Result[_Response],
    ) -> Generator[_Response, None, None]:
        body = request.body
        history: list[types.Content] = []
        remaining = request.limit
        while True:
            remaining -= 1
            state = _continuation.Generation(automatic_continuation, body)
            visible_history = [item.model_copy(deep=True) for item in history] if request.include_history else []
            while True:
                token = state.start_hop()
                error = None
                try:
                    responses = self._api_client.request_streamed(
                        "post", request.path, _requests.resume(body, token), request.http_options,
                        params={"alt": "sse"},
                    )
                    with close_stream(responses):
                        for response in responses:
                            if self._gateway_compatibility:
                                if _client.is_heartbeat(response):
                                    continue
                                if response.event and (response.body or "").strip() == "[DONE]":
                                    state.finish_text()
                                    break
                            chunk = _observe(self, response, state)
                            if visible_history:
                                chunk.automatic_function_calling_history = visible_history
                            yield chunk
                except (httpx2.ReadError, httpx2.ReadTimeout, httpx2.RemoteProtocolError) as exc:
                    error = exc
                if not state.end_hop(error):
                    break

            result = state.result
            model_turn = _model_turn(result, request, remaining)
            if model_turn is None:
                break
            replies = _function_calling.response_parts(
                model_turn, request.functions
            )
            if not replies:
                break
            history, body = _requests.function_followup(body, history, model_turn, replies)

        result.parsed = _parse_structured_output(result, request.schema)
        if request.include_history:
            result.automatic_function_calling_history = history
        final.value = result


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
        stream: Literal[False] = False,
        **params: Unpack[_CreateOptions],
    ) -> _Response: ...

    @overload
    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        stream: Literal[True],
        **params: Unpack[_CreateOptions],
    ) -> types.AsyncStream[_Response, _Response]: ...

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
    ) -> _Response | types.AsyncStream[_Response, _Response]:
        """Generate content with optional automatic continuation and Python tools.

        Pass top-level fields as keywords and use generation_config for sampling
        and output settings. Pass candidate.content back intact to retain signatures.
        Automatic calls wait for STOP and complete arguments. Fragmented calls
        are returned for manual handling. Set automatic_function_calling.disable
        to handle all calls manually. For a stream, use a context manager
        for early exit and get_final_response() for the assembled answer.
        """
        request = _prepare_generation(
            self._api_client,
            model,
            contents,
            params,
            system_instruction=system_instruction,
            tools=tools,
            tool_config=tool_config,
            response_schema=response_schema,
            response_json_schema=response_json_schema,
            generation_config=generation_config,
            automatic_function_calling=automatic_function_calling,
            should_return_http_response=should_return_http_response,
            http_options=http_options,
            stream=stream,
            allow_async=True,
        )
        if stream:
            return types.AsyncStream(
                lambda result: self._create_stream(request, automatic_continuation, result)
            )

        body = request.body
        history: list[types.Content] = []
        remaining = request.limit
        while True:
            remaining -= 1
            state = _continuation.Generation(automatic_continuation, body)
            while True:
                response = await self._api_client.async_request(
                    "post", request.path, _requests.resume(body, state.start_hop()), request.http_options
                )
                if should_return_http_response:
                    return _decode_response(self, response, _Response, True)
                _observe(self, response, state)
                if not state.end_hop():
                    break
            result = state.result
            model_turn = _model_turn(result, request, remaining)
            if model_turn is None:
                break
            replies = await _function_calling.response_parts_async(
                model_turn, request.functions
            )
            if not replies:
                break
            history, body = _requests.function_followup(body, history, model_turn, replies)

        result.parsed = _parse_structured_output(result, request.schema)
        if request.include_history:
            result.automatic_function_calling_history = history
        return result

    async def _create_stream(
        self,
        request: _Generation,
        automatic_continuation: bool,
        final: Result[_Response],
    ) -> AsyncGenerator[_Response, None]:
        body = request.body
        history: list[types.Content] = []
        remaining = request.limit
        while True:
            remaining -= 1
            state = _continuation.Generation(automatic_continuation, body)
            visible_history = [item.model_copy(deep=True) for item in history] if request.include_history else []
            while True:
                token = state.start_hop()
                error = None
                try:
                    responses = await self._api_client.async_request_streamed(
                        "post", request.path, _requests.resume(body, token), request.http_options,
                        params={"alt": "sse"},
                    )
                    async with aclose_stream(responses):
                        async for response in responses:
                            if self._gateway_compatibility:
                                if _client.is_heartbeat(response):
                                    continue
                                if response.event and (response.body or "").strip() == "[DONE]":
                                    state.finish_text()
                                    break
                            chunk = _observe(self, response, state)
                            if visible_history:
                                chunk.automatic_function_calling_history = visible_history
                            yield chunk
                except (httpx2.ReadError, httpx2.ReadTimeout, httpx2.RemoteProtocolError) as exc:
                    error = exc
                if not state.end_hop(error):
                    break

            result = state.result
            model_turn = _model_turn(result, request, remaining)
            if model_turn is None:
                break
            replies = await _function_calling.response_parts_async(
                model_turn, request.functions
            )
            if not replies:
                break
            history, body = _requests.function_followup(body, history, model_turn, replies)

        result.parsed = _parse_structured_output(result, request.schema)
        if request.include_history:
            result.automatic_function_calling_history = history
        final.value = result
