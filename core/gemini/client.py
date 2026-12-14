"""Public synchronous and asynchronous Gemini clients."""

import json
from collections.abc import AsyncGenerator, Iterator
from contextlib import aclosing
from enum import EnumMeta
from typing import Any, Literal, TypeVar, overload

from pydantic import TypeAdapter

from . import _continuation, _function_calling, _requests, types
from ._api_client import BaseApiClient
from .pagers import AsyncPager, Pager

_Contents = types.ContentListUnion | types.ContentListUnionDict
_Config = types.GenerateContentConfigOrDict | None
_Response = types.GenerateContentResponse
_ResponseT = TypeVar(
    "_ResponseT",
    types.GenerateContentResponse,
    types.CountTokensResponse,
    types.Model,
    types.ListModelsResponse,
)


def _decode_response(
    response: types.HttpResponse, result_type: type[_ResponseT]
) -> _ResponseT:
    """Decode one Gemini response and retain its HTTP headers."""
    data = json.loads(response.body) if response.body else {}
    result = result_type.model_validate(data, context="api_response")
    if not isinstance(result, types.Model):
        result.http_response = types.HttpResponse(headers=response.headers)
    return result


def _parse_structured_output(
    response: types.GenerateContentResponse, config: types.GenerateContentConfig | None
) -> Any:
    if config is None:
        return None
    schema = config.response_schema
    if schema is None:
        schema = config.response_json_schema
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

    def __init__(self, config: types.GenerateContentConfigOrDict | None) -> None:
        if isinstance(config, dict):
            config = types.GenerateContentConfig.model_validate(config)
        self.config = config
        self.result: types.GenerateContentResponse | None = None

    def observe(self, response: types.GenerateContentResponse) -> bool:
        resumed = self.result is not None
        if self.result is None:
            self.result = response
        else:
            self.result = _continuation.merge_responses(self.result, response)
        if self.config is not None and self.config.automatic_continuation is False:
            return False

        token = _continuation.next_token(response)
        if token:
            base = self.config or types.GenerateContentConfig()
            self.config = base.model_copy(update={"continuation_token": token})
            return True

        # A JSON value can span multiple continuation responses.
        if resumed and self.config is not None and (
            self.config.response_schema is not None
            or self.config.response_json_schema is not None
        ):
            self.result.parsed = _parse_structured_output(self.result, self.config)
        return False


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

    def _verify_response(self, result: _ResponseT) -> _ResponseT:
        self._api_client._verify_response(result)
        return result

    def _generate_content_response(
        self, response: types.HttpResponse, config: types.GenerateContentConfig | None
    ) -> types.GenerateContentResponse:
        """Decode and verify one complete response or a single stream event."""
        if config is not None and config.should_return_http_response:
            result = types.GenerateContentResponse(http_response=response)
        else:
            result = _decode_response(response, types.GenerateContentResponse)
            result.parsed = _parse_structured_output(result, config)
        return self._verify_response(result)


class Client(_BaseClient):
    """Synchronous Gemini generation, model queries and token counting."""

    _mode = "sync"

    def get(
        self, *, model: str, config: types.GetModelConfigOrDict | None = None
    ) -> types.Model:
        """Fetch metadata for a base or tuned model."""
        path, options = _requests.prepare_get_model(model, config)
        response = self._api_client.request("get", path, {}, options)
        return self._verify_response(_decode_response(response, types.Model))

    def _list(
        self, *, config: types.ListModelsConfigOrDict | None = None
    ) -> types.ListModelsResponse:
        """Fetch a single page of models."""
        config = _requests.list_config(config)
        response = self._api_client.request(
            "get", _requests.list_path(config), {}, config.http_options
        )
        result = _decode_response(response, types.ListModelsResponse)
        return self._verify_response(result)

    def list(
        self, *, config: types.ListModelsConfigOrDict | None = None
    ) -> Pager[types.Model]:
        """Fetch the first page and load subsequent pages during iteration."""
        config = _requests.list_config(config)
        return Pager("models", self._list, self._list(config=config), config)

    def count_tokens(
        self,
        *,
        model: str,
        contents: _Contents,
        config: types.CountTokensConfigOrDict | None = None,
    ) -> types.CountTokensResponse:
        """Count text and multimodal input tokens using the model's countTokens API."""
        path, request, options = _requests.prepare_count_tokens(model, contents, config)
        response = self._api_client.request("post", path, request, options)
        result = _decode_response(response, types.CountTokensResponse)
        return self._verify_response(result)

    @overload
    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
        stream: Literal[False] = False,
    ) -> _Response: ...

    @overload
    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
        stream: Literal[True],
    ) -> Iterator[_Response]: ...

    def create(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
        stream: bool = False,
    ) -> _Response | Iterator[_Response]:
        """Generate a response or iterate over chunks with stream=True.

        Continuations and registered Python tools run automatically by default.
        Set automatic_function_calling.disable to handle tool calls manually.
        """
        if stream:
            return self._create_stream(model=model, contents=contents, config=config)
        if isinstance(config, dict):
            config = types.GenerateContentConfig(**config) if config else None
        automatic = _function_calling.prepare(config)
        if automatic is None:
            return self._generate_content_with_continuation(
                model=model, contents=contents, config=config
            )

        remaining, functions = automatic
        history: list[types.Content] = []
        while True:
            response = self._generate_content_with_continuation(
                model=model, contents=history or contents, config=config
            )
            remaining -= 1
            # Never run a tool if there is no model call left to submit its result.
            if not remaining or not functions or not response.candidates:
                break
            model_turn = response.candidates[0].content
            if model_turn is None:
                break
            replies = _function_calling.get_function_response_parts(response, functions)
            if not replies:
                break

            history, config = _requests.function_followup(
                contents, history, [model_turn], replies, config
            )

        options = config.automatic_function_calling if config else None
        if not options or not options.ignore_call_history:
            response.automatic_function_calling_history = history
        return response

    def _create_stream(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> Iterator[types.GenerateContentResponse]:
        """Stream model events across continuations and Python tool calls.

        Registered functions run as their calls arrive. Their replies are sent
        together at the end of the turn. Set automatic_function_calling.disable
        to handle calls manually.
        """
        if isinstance(config, dict):
            config = types.GenerateContentConfig(**config) if config else None
        automatic = _function_calling.prepare(config)
        if automatic is None or not automatic[1]:
            yield from self._generate_content_stream_with_continuation(
                model=model, contents=contents, config=config
            )
            return

        remaining, functions = automatic
        options = config.automatic_function_calling if config else None
        include_history = not options or not options.ignore_call_history
        history: list[types.Content] = []
        while remaining:
            remaining -= 1
            model_output: list[types.Content] = []
            replies: list[types.Part] = []
            stream = self._generate_content_stream_with_continuation(
                model=model, contents=history or contents, config=config
            )
            try:
                for chunk in stream:
                    # On the last turn, leave calls for the caller to answer.
                    first = chunk.candidates[0] if chunk.candidates else None
                    if remaining and first and first.content is not None:
                        model_output.append(first.content)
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
            finally:
                close = getattr(stream, "close", None)
                if close is not None:
                    close()

            if not replies:
                return
            history, config = _requests.function_followup(
                contents, history, model_output, replies, config
            )

    def _generate_content(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> types.GenerateContentResponse:
        """Send a single non-streaming generateContent request."""
        path, request, config = _requests.prepare_create(
            model, contents, config, stream=False
        )
        options = config.http_options if config is not None else None
        response = self._api_client.request("post", path, request, options)
        return self._generate_content_response(response, config)

    def _generate_content_stream(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> Iterator[types.GenerateContentResponse]:
        """Yield each event from a single streamGenerateContent request."""
        path, request, config = _requests.prepare_create(
            model, contents, config, stream=True
        )
        options = config.http_options if config is not None else None
        responses = self._api_client.request_streamed("post", path, request, options)
        try:
            for response in responses:
                yield self._generate_content_response(response, config)
        finally:
            close = getattr(responses, "close", None)
            if close is not None:
                close()

    def _generate_content_with_continuation(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> types.GenerateContentResponse:
        """Follow continuation tokens by default and return one combined response."""
        state = _ContentContinuation(config)
        while True:
            response = self._generate_content(
                model=model, contents=contents, config=state.config
            )
            if not state.observe(response):
                assert state.result is not None
                return state.result

    def _generate_content_stream_with_continuation(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> Iterator[types.GenerateContentResponse]:
        """Stream events across requests, resuming from the latest checkpoint."""
        state = _continuation.StreamContinuation(config)
        while True:
            call_config = state.start_hop()
            error = None
            stream = None
            try:
                stream = self._generate_content_stream(
                    model=model, contents=contents, config=call_config
                )
                for chunk in stream:
                    yield state.observe(chunk)
            except Exception as exc:
                error = exc
            finally:
                close = getattr(stream, "close", None)
                if close is not None:
                    close()
            if not state.end_hop(error):
                return

    def close(self) -> None:
        if self._owns_api_client:
            self._api_client.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class AsyncClient(_BaseClient):
    """Asynchronous Gemini generation, model queries and token counting."""

    _mode = "async"

    async def get(
        self, *, model: str, config: types.GetModelConfigOrDict | None = None
    ) -> types.Model:
        """Fetch metadata for a base or tuned model."""
        path, options = _requests.prepare_get_model(model, config)
        response = await self._api_client.async_request("get", path, {}, options)
        return self._verify_response(_decode_response(response, types.Model))

    async def _list(
        self, *, config: types.ListModelsConfigOrDict | None = None
    ) -> types.ListModelsResponse:
        """Fetch a single page of models."""
        config = _requests.list_config(config)
        response = await self._api_client.async_request(
            "get", _requests.list_path(config), {}, config.http_options
        )
        result = _decode_response(response, types.ListModelsResponse)
        return self._verify_response(result)

    async def list(
        self, *, config: types.ListModelsConfigOrDict | None = None
    ) -> AsyncPager[types.Model]:
        """Fetch the first page and load subsequent pages during async iteration."""
        config = _requests.list_config(config)
        first = await self._list(config=config)
        return AsyncPager("models", self._list, first, config)

    async def count_tokens(
        self,
        *,
        model: str,
        contents: _Contents,
        config: types.CountTokensConfigOrDict | None = None,
    ) -> types.CountTokensResponse:
        """Count text and multimodal input tokens using the model's countTokens API."""
        path, request, options = _requests.prepare_count_tokens(model, contents, config)
        response = await self._api_client.async_request("post", path, request, options)
        result = _decode_response(response, types.CountTokensResponse)
        return self._verify_response(result)

    @overload
    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
        stream: Literal[False] = False,
    ) -> _Response: ...

    @overload
    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
        stream: Literal[True],
    ) -> AsyncGenerator[_Response, None]: ...

    async def create(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
        stream: bool = False,
    ) -> _Response | AsyncGenerator[_Response, None]:
        """Await a response or an async iterator of chunks with stream=True.

        Continuations and registered Python tools run automatically by default.
        Set automatic_function_calling.disable to handle tool calls manually.
        """
        if stream:
            return await self._create_stream(
                model=model, contents=contents, config=config
            )
        if isinstance(config, dict):
            config = types.GenerateContentConfig(**config) if config else None
        automatic = _function_calling.prepare(config, allow_async=True)
        if automatic is None:
            return await self._generate_content_with_continuation(
                model=model, contents=contents, config=config
            )

        remaining, functions = automatic
        history: list[types.Content] = []
        while True:
            response = await self._generate_content_with_continuation(
                model=model, contents=history or contents, config=config
            )
            remaining -= 1
            if not remaining or not functions or not response.candidates:
                break
            model_turn = response.candidates[0].content
            if model_turn is None:
                break
            replies = await _function_calling.get_function_response_parts_async(
                response, functions
            )
            if not replies:
                break
            history, config = _requests.function_followup(
                contents, history, [model_turn], replies, config
            )

        options = config.automatic_function_calling if config else None
        if not options or not options.ignore_call_history:
            response.automatic_function_calling_history = history
        return response

    async def _create_stream(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> AsyncGenerator[types.GenerateContentResponse, None]:
        """Await this method, then iterate the response events with async for."""
        if isinstance(config, dict):
            config = types.GenerateContentConfig(**config) if config else None
        automatic = _function_calling.prepare(config, allow_async=True)
        if automatic is None or not automatic[1]:
            return self._generate_content_stream_with_continuation(
                model=model, contents=contents, config=config
            )

        limit, functions = automatic
        options = config.automatic_function_calling if config else None
        include_history = not options or not options.ignore_call_history

        async def events() -> AsyncGenerator[types.GenerateContentResponse, None]:
            call_config = config
            history: list[types.Content] = []
            for remaining in reversed(range(limit)):
                model_output: list[types.Content] = []
                replies: list[types.Part] = []
                stream = self._generate_content_stream_with_continuation(
                    model=model, contents=history or contents, config=call_config
                )
                async with aclosing(stream):
                    async for chunk in stream:
                        first = chunk.candidates[0] if chunk.candidates else None
                        if remaining and first and first.content is not None:
                            model_output.append(first.content)
                            parts = (
                                await _function_calling.get_function_response_parts_async(
                                    chunk, functions
                                )
                            )
                            replies.extend(parts)
                        if include_history and history:
                            chunk = chunk.model_copy(
                                update={"automatic_function_calling_history": history}
                            )
                        yield chunk

                if not replies:
                    return
                history, call_config = _requests.function_followup(
                    contents, history, model_output, replies, call_config
                )

        return events()

    async def _generate_content(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> types.GenerateContentResponse:
        path, request, config = _requests.prepare_create(
            model, contents, config, stream=False
        )
        options = config.http_options if config is not None else None
        response = await self._api_client.async_request("post", path, request, options)
        return self._generate_content_response(response, config)

    async def _generate_content_stream(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> AsyncGenerator[types.GenerateContentResponse, None]:
        path, request, config = _requests.prepare_create(
            model, contents, config, stream=True
        )
        options = config.http_options if config is not None else None
        responses = await self._api_client.async_request_streamed(
            "post", path, request, options
        )

        async def events() -> AsyncGenerator[types.GenerateContentResponse, None]:
            async with aclosing(responses):
                async for response in responses:
                    yield self._generate_content_response(response, config)

        return events()

    async def _generate_content_with_continuation(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> types.GenerateContentResponse:
        state = _ContentContinuation(config)
        while True:
            response = await self._generate_content(
                model=model, contents=contents, config=state.config
            )
            if not state.observe(response):
                assert state.result is not None
                return state.result

    async def _generate_content_stream_with_continuation(
        self,
        *,
        model: str,
        contents: _Contents,
        config: _Config = None,
    ) -> AsyncGenerator[types.GenerateContentResponse, None]:
        state = _continuation.StreamContinuation(config)
        while True:
            call_config = state.start_hop()
            error = None
            try:
                stream = await self._generate_content_stream(
                    model=model, contents=contents, config=call_config
                )
                async with aclosing(stream):
                    async for chunk in stream:
                        yield state.observe(chunk)
            except Exception as exc:
                error = exc
            if not state.end_hop(error):
                return

    async def aclose(self) -> None:
        if self._owns_api_client:
            await self._api_client.aclose()

    async def __aenter__(self) -> "AsyncClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()
