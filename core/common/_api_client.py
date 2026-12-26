"""HTTP transport shared by synchronous and asynchronous API clients."""

from collections.abc import AsyncGenerator, Callable, Generator, Iterator, Mapping
from contextlib import aclosing
from typing import Any, Literal, NamedTuple, cast

import httpx2
import tenacity

from ._body import async_read_response, read_response
from ._result import aclose_stream, close_stream
from ._streaming import EventStream
from .types import (
    ApiModel,
    HttpOptions,
    HttpOptionsInput,
    HttpResponse,
    HttpRetryOptions,
    _decode_dot_segment,
)

# Some gateways flush compressed output only when a buffer fills. Request
# identity encoding for SSE so small events can arrive as they are written.
_STREAM_HEADERS = {
    "Accept": "text/event-stream", "Accept-Encoding": "identity", "Cache-Control": "no-cache",
}
_Body = dict[str, object] | bytes
_Params = Mapping[str, Any] | None
_BuildRequest = Callable[[httpx2.Client | httpx2.AsyncClient], httpx2.Request]


class _PostOptions(NamedTuple):
    options: HttpOptions
    headers: dict[str, str] | None


def _merge_headers(*sources: dict[str, str] | None) -> dict[str, str]:
    """Match header names case-insensitively and keep the last spelling."""
    headers = {}
    for source in sources:
        for name, value in (source or {}).items():
            headers[name.lower()] = (name, value)
    return dict(headers.values())


def _query_items(key: str, value: Any) -> Iterator[tuple[str, Any]]:
    """Use bracket notation for nested keys and repeated array elements."""
    if isinstance(value, Mapping):
        for name, item in value.items():
            yield from _query_items(f"{key}[{name}]", item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _query_items(f"{key}[]", item)
    elif value is not None:
        yield key, value


def _query_params(
    params: _Params, extra: _Params, defaults: httpx2.QueryParams
) -> httpx2.QueryParams | None:
    """Protect API values and let httpx2 apply the client defaults."""
    if not params and not extra:
        return None
    query = httpx2.QueryParams(
        [pair for k, v in (extra or {}).items() for pair in _query_items(k, v)]
    )
    if not params:
        return query

    api = httpx2.QueryParams(params)
    for source in (query, defaults):
        for key in api.keys() & source.keys():
            if source.get_list(key) != api.get_list(key):
                raise ValueError(f"Cannot override API query parameter {key!r}.")
    return api.merge(query) if query else api


def _retry_args(options: HttpRetryOptions | None) -> dict[str, Any] | None:
    if options is None or options.attempts <= 1:
        return None

    def should_retry(error: BaseException) -> bool:
        if isinstance(error, httpx2.HTTPStatusError):
            return error.response.status_code in options.http_status_codes
        return isinstance(error, (httpx2.ConnectError, httpx2.TimeoutException))

    return {
        "stop": tenacity.stop_after_attempt(options.attempts),
        "retry": tenacity.retry_if_exception(should_retry),
        "wait": tenacity.wait_exponential_jitter(
            multiplier=options.initial_delay,
            max=options.max_delay,
            exp_base=options.exp_base,
            jitter=options.jitter,
        ),
        "reraise": True,
    }


class HttpClient:
    """Manage requests, retries and the lifetime of internally created clients.

    Caller-supplied clients can share a connection pool and remain caller-owned.
    Provider credentials are attached to individual requests. Redirects are disabled.
    Pass a relative path and separate API params. Extra query settings cannot
    change the values required by the API.
    """

    _default_api_version: str | None = None
    _base_url_version: str | None = None  # Recognize this suffix without adding it.
    _stream_error_prefix = "API stream error"

    def _auth_headers(self) -> dict[str, str]:
        raise NotImplementedError

    def __init__(
        self,
        api_key: str | None = None,
        http_options: HttpOptionsInput | None = None,
        *,
        _mode: Literal["sync", "async", "both"] = "both",
    ) -> None:
        if api_key is not None and (not isinstance(api_key, str) or not api_key.strip()):
            raise ValueError("api_key must be a non-empty string.")
        self.api_key = api_key.strip() if api_key else None

        options = HttpOptions.model_validate(
            {} if http_options is None else http_options
        ).model_copy()
        if not isinstance(options.base_url, httpx2.URL):
            raise ValueError("http_options.base_url is required.")
        self.base_url = options.base_url
        # Keep escaped separators in gateway prefixes, e.g. /tenant%2Fname.
        self._base_path = self.base_url.raw_path.decode("ascii").rstrip("/")
        self.is_default_api_version = options.api_version is None
        if self.is_default_api_version:
            options.api_version = self._default_api_version
        # A gateway may accept anonymous requests or client-level auth headers.
        # Keep credentials protected from per-request overrides in either case.
        auth_headers = self._auth_headers() if self.api_key else {}
        self._protected_headers = {"host", "authorization", "x-goog-api-key"} | {name.lower() for name in auth_headers}
        options.headers = _merge_headers(
            {"Content-Type": "application/json", "Accept-Encoding": "gzip, deflate"},
            options.headers,
            auth_headers,
        )
        self._http_options = options

        self._httpx_client = options.httpx_client
        self._async_httpx_client = options.httpx_async_client
        if _mode != "async" and self._httpx_client is None:
            self._httpx_client = httpx2.Client(**self._client_args(options.client_args))
        try:
            if _mode != "sync" and self._async_httpx_client is None:
                self._async_httpx_client = httpx2.AsyncClient(
                    **self._client_args(options.async_client_args)
                )
        except Exception:
            self.close()
            raise

    def _client_args(self, overrides: dict[str, Any] | None) -> dict[str, Any]:
        args = dict(overrides or {})
        args["base_url"] = self.base_url
        args.setdefault("timeout", self._http_options.timeout_seconds)
        return args

    def _build_url(self, options: HttpOptions, path: str) -> httpx2.URL:
        if "?" in path or "#" in path:
            raise ValueError("Pass query parameters via params and omit fragments.")
        if path.startswith("//") or "\\" in path or not path.isprintable():
            raise ValueError(
                "API path cannot start with // or contain backslashes or controls."
            )
        path = path.removeprefix("/")
        if ":" in path.partition("/")[0] or path != path.strip(" "):
            raise ValueError("Expected a relative API path without surrounding spaces.")
        if any(_decode_dot_segment(part) in (".", "..") for part in path.split("/")):
            raise ValueError("API path must not contain dot segments.")
        return self.base_url.copy_with(path=self._api_path(options, path))

    def _api_path(self, options: HttpOptions, path: str) -> str:
        prefix = self._base_path
        version = options.api_version
        if options.base_url_resource_scope == "COLLECTION":
            version = None
        elif version:
            suffix = prefix.rsplit("/", 1)[-1]
            if suffix in (
                version,
                self._http_options.api_version,
                self._base_url_version,
            ):
                prefix = prefix.removesuffix(f"/{suffix}")

        if "{api_version}" in path:
            if not version:
                path = path.replace("{api_version}/", "").replace("/{api_version}", "")
            path = path.replace("{api_version}", version or "")
        elif version:
            prefix = f"{prefix}/{version}"
        return f"{prefix}/{path}" if path else prefix

    def _request_options(self, overrides: HttpOptionsInput | None) -> HttpOptions:
        """Merge only request overrides and keep the client's defaults intact."""
        defaults = self._http_options
        if overrides is None:
            return defaults

        patch = (
            overrides
            if isinstance(overrides, HttpOptions)
            else HttpOptions.model_validate(overrides)
        )
        if patch.base_url not in (None, self.base_url):
            raise ValueError("base_url cannot be changed per request.")
        for name in patch.headers or ():
            if name.lower() in self._protected_headers:
                raise ValueError(f"{name} cannot be set per request.")

        updates = {key: value for key, value in patch if value is not None}
        if patch.headers is not None:
            updates["headers"] = _merge_headers(defaults.headers, patch.headers)
        if patch.extra_query is not None:
            updates["extra_query"] = (defaults.extra_query or {}) | patch.extra_query
        return defaults.model_copy(update=updates)

    def _merge_body(
        self, data: dict[str, object], extra: dict[str, Any], *, defaults: bool = False
    ) -> dict[str, object]:
        return extra | data if defaults else data | extra

    def _headers_and_body(
        self, method: str, data: _Body, options: HttpOptions
    ) -> tuple[dict[str, str] | None, _Body]:
        """Apply provider-specific headers and body options before serialization."""
        if method.lower() != "get" and isinstance(data, dict):
            defaults = self._http_options.extra_body
            if defaults:
                data = self._merge_body(data, defaults, defaults=True)
            if options.extra_body and options.extra_body is not defaults:
                data = self._merge_body(data, options.extra_body)
        return options.headers, data

    def prepare_post(
        self, data: dict[str, Any], overrides: HttpOptionsInput | None
    ) -> tuple[dict[str, Any], _PostOptions]:
        """Resolve body overrides once, before they drive stream or follow-up state."""
        options = self._request_options(overrides)
        headers, body = self._headers_and_body("post", data, options)
        return cast(dict[str, Any], body), _PostOptions(options, headers)

    def _prepare_request(
        self,
        method: str,
        path: str,
        data: _Body,
        overrides: HttpOptionsInput | _PostOptions | None,
        params: _Params,
    ) -> tuple[_BuildRequest, HttpRetryOptions | None]:
        """Validate now, then build once using the sending client's defaults."""
        if isinstance(overrides, _PostOptions):
            options, headers = overrides
        else:
            options = self._request_options(overrides)
            headers, data = self._headers_and_body(method, data, options)
        url = self._build_url(options, path)
        send_json = isinstance(data, dict) and (bool(data) or method.lower() == "post")

        def build(client: httpx2.Client | httpx2.AsyncClient) -> httpx2.Request:
            return client.build_request(
                method=method,
                url=url,
                params=_query_params(params, options.extra_query, client.params),
                headers=headers,
                json=data if send_json else None,
                content=data if isinstance(data, bytes) else None,
                timeout=options.timeout_seconds,
            )

        return build, options.retry_options

    def _request(
        self,
        build: _BuildRequest,
        retry_options: HttpRetryOptions | None,
        *,
        stream: bool = False,
    ) -> httpx2.Response | HttpResponse:
        client = self._httpx_client
        if client is None:
            raise RuntimeError("This client only supports asynchronous requests.")
        # JSON and byte bodies are buffered by httpx2 and can be sent again.
        request = build(client)
        if stream:
            request.headers.update(_STREAM_HEADERS)

        def send() -> httpx2.Response | HttpResponse:
            response = client.send(request, stream=True, follow_redirects=False)
            if stream and response.status_code == 200:
                return response
            return read_response(response)

        retry = _retry_args(retry_options)
        return tenacity.Retrying(**retry)(send) if retry else send()

    async def _async_request(
        self,
        build: _BuildRequest,
        retry_options: HttpRetryOptions | None,
        *,
        stream: bool = False,
    ) -> httpx2.Response | HttpResponse:
        client = self._async_httpx_client
        if client is None:
            raise RuntimeError("This client only supports synchronous requests.")
        request = build(client)
        if stream:
            request.headers.update(_STREAM_HEADERS)

        async def send() -> httpx2.Response | HttpResponse:
            response = await client.send(request, stream=True, follow_redirects=False)
            if stream and response.status_code == 200:
                return response
            return await async_read_response(response)

        retry = _retry_args(retry_options)
        if retry is None:
            return await send()
        return await tenacity.AsyncRetrying(**retry)(send)

    def request(
        self,
        http_method: str,
        path: str,
        body: _Body,
        http_options: HttpOptionsInput | _PostOptions | None = None,
        *,
        params: _Params = None,
    ) -> HttpResponse:
        """Send a synchronous request and return the response headers and text."""
        build, retry = self._prepare_request(
            http_method, path, body, http_options, params
        )
        return cast(HttpResponse, self._request(build, retry))

    async def async_request(
        self,
        http_method: str,
        path: str,
        body: _Body,
        http_options: HttpOptionsInput | _PostOptions | None = None,
        *,
        params: _Params = None,
    ) -> HttpResponse:
        build, retry = self._prepare_request(
            http_method, path, body, http_options, params
        )
        return cast(HttpResponse, await self._async_request(build, retry))

    def request_streamed(
        self,
        http_method: str,
        path: str,
        body: _Body,
        http_options: HttpOptionsInput | _PostOptions | None = None,
        *,
        params: _Params = None,
    ) -> Generator[HttpResponse, None, None]:
        """Retry only the initial request and release the stream on early exit."""
        build, retry = self._prepare_request(
            http_method, path, body, http_options, params
        )
        response = cast(httpx2.Response, self._request(build, retry, stream=True))
        with close_stream(response):
            yield from EventStream(response)

    async def async_request_streamed(
        self,
        http_method: str,
        path: str,
        body: _Body,
        http_options: HttpOptionsInput | _PostOptions | None = None,
        *,
        params: _Params = None,
    ) -> AsyncGenerator[HttpResponse, None]:
        build, retry = self._prepare_request(
            http_method, path, body, http_options, params
        )

        async def events() -> AsyncGenerator[HttpResponse, None]:
            # Acquire the connection only when the caller starts iterating.
            response = cast(httpx2.Response, await self._async_request(build, retry, stream=True))
            async with (
                aclose_stream(response),
                aclosing(EventStream(response).__aiter__()) as messages,
            ):
                async for event in messages:
                    yield event

        return events()

    def _verify_response(self, response_model: ApiModel) -> None:
        """Replay clients can override this hook to check the returned model."""

    def close(self) -> None:
        if self._httpx_client is not None and self._http_options.httpx_client is None:
            self._httpx_client.close()

    async def aclose(self) -> None:
        if (
            self._async_httpx_client is not None
            and self._http_options.httpx_async_client is None
        ):
            await self._async_httpx_client.aclose()
