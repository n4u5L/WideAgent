"""HTTP transport shared by synchronous and asynchronous API clients."""

from collections.abc import AsyncGenerator, Generator, Iterator, Mapping
from contextlib import aclosing, closing
from dataclasses import dataclass
from typing import Any, Literal

import httpx2
import tenacity

from ._streaming import EventStream
from .types import (
    ApiModel,
    HttpOptions,
    HttpOptionsOrDict,
    HttpResponse,
    HttpRetryOptions,
)


@dataclass
class _HttpRequest:
    headers: dict[str, str]
    url: str
    method: str
    data: dict[str, object] | bytes
    timeout: float | None = None

    def build(self, client: httpx2.Client | httpx2.AsyncClient) -> httpx2.Request:
        send_json = isinstance(self.data, dict) and (
            bool(self.data) or self.method.lower() == "post"
        )
        return client.build_request(
            method=self.method,
            url=self.url,
            headers=self.headers,
            json=self.data if send_json else None,
            content=self.data if isinstance(self.data, bytes) else None,
            timeout=self.timeout,
        )


def _merge_headers(*sources: dict[str, str] | None) -> dict[str, str]:
    """Match header names case-insensitively and keep the last spelling."""
    headers = {}
    for source in sources:
        for name, value in (source or {}).items():
            headers[name.lower()] = (name, value)
    return dict(headers.values())


def _query_items(key: str, value: Any) -> Iterator[tuple[str, str]]:
    """Use bracket notation for nested keys and repeated array elements."""
    if isinstance(value, Mapping):
        for name, item in value.items():
            yield from _query_items(f"{key}[{name}]", item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _query_items(f"{key}[]", item)
    elif value is not None:
        yield key, str(value).lower() if isinstance(value, bool) else str(value)


def _retry_args(options: HttpRetryOptions | None) -> dict[str, Any]:
    if options is None or options.attempts <= 1:
        return {"stop": tenacity.stop_after_attempt(1), "reraise": True}

    def should_retry(error: BaseException) -> bool:
        if isinstance(error, httpx2.HTTPStatusError):
            return error.response.status_code in options.http_status_codes
        return isinstance(error, (httpx2.ConnectError, httpx2.TimeoutException))

    return {
        "stop": tenacity.stop_after_attempt(options.attempts),
        "retry": tenacity.retry_if_exception(should_retry),
        "wait": tenacity.wait_exponential_jitter(
            initial=options.initial_delay,
            max=options.max_delay,
            exp_base=options.exp_base,
            jitter=options.jitter,
        ),
        "reraise": True,
    }


class HttpClient:
    """Manage requests, retries and the lifetime of internally created clients.

    Caller-supplied clients keep their own settings and must be closed by the caller.
    """

    _default_api_version: str
    _stream_error_prefix = "API stream error"

    def _auth_headers(self) -> dict[str, str]:
        raise NotImplementedError

    def __init__(
        self,
        api_key: str | None = None,
        http_options: HttpOptionsOrDict | None = None,
        *,
        _mode: Literal["sync", "async", "both"] = "both",
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("api_key must be a non-empty string.")
        self.api_key = api_key.strip()

        options = HttpOptions.model_validate(
            {} if http_options is None else http_options
        ).model_copy()
        if options.base_url is None:
            raise ValueError("http_options.base_url is required.")
        self.base_url = options.base_url
        self.is_default_api_version = options.api_version is None
        options.api_version = options.api_version or self._default_api_version
        options.headers = _merge_headers(
            {"Content-Type": "application/json"},
            options.headers,
            self._auth_headers(),
        )
        self._http_options = options
        self._api_url = self._build_url(options)

        retry_kwargs = _retry_args(options.retry_options)
        self._retry = tenacity.Retrying(**retry_kwargs)
        self._async_retry = tenacity.AsyncRetrying(**retry_kwargs)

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
        args["base_url"] = self._api_url
        headers = httpx2.Headers(args.get("headers"))
        headers.update(self._http_options.headers or {})
        args["headers"] = headers
        args.setdefault("timeout", self._http_options.timeout_seconds)
        return args

    def _build_url(self, options: HttpOptions, path: str = "") -> str:
        base_url = options.base_url or self.base_url
        version = options.api_version
        if options.base_url_resource_scope == "COLLECTION":
            version = None
        else:
            # Replace an existing version when a request overrides the default.
            suffix = httpx2.URL(base_url).path.rsplit("/", 1)[-1]
            if suffix and suffix in (self._http_options.api_version, version):
                base_url = base_url.removesuffix(f"/{suffix}")

        path = path.lstrip("/")
        if "{api_version}" in path:
            if not version:
                path = path.replace("{api_version}/", "").replace("/{api_version}", "")
            path = path.replace("{api_version}", version or "")
        elif version:
            base_url = f"{base_url}/{version}"
        return f"{base_url}/{path}" if path else base_url

    def _build_request(
        self,
        http_method: str,
        path: str,
        request_dict: dict[str, object],
        http_options: HttpOptionsOrDict | None = None,
    ) -> _HttpRequest:
        """Build a request without sending it or changing the client defaults."""
        options = self._http_options
        request_headers = None
        if http_options is not None:
            patch = HttpOptions.model_validate(http_options)
            updates = {key: value for key, value in patch if value is not None}
            request_headers = updates.pop("headers", None)
            options = options.model_copy(update=updates)

        url = self._build_url(options, path)
        if options.extra_query:
            query = {**(self._http_options.extra_query or {}), **options.extra_query}
            pairs = tuple(pair for k, v in query.items() for pair in _query_items(k, v))
            if pairs:
                url = str(httpx2.URL(url).copy_merge_params(pairs))

        request = _HttpRequest(
            headers=_merge_headers(options.headers, request_headers),
            url=url,
            method=http_method,
            data=request_dict,
            timeout=options.timeout_seconds,
        )
        self._prepare_request(request, options)
        return request

    def _prepare_request(self, request: _HttpRequest, options: HttpOptions) -> None:
        """Apply provider-specific headers and body options before sending."""
        if (
            options.extra_body
            and request.method.lower() != "get"
            and isinstance(request.data, dict)
        ):
            request.data = {
                **request.data,
                **(self._http_options.extra_body or {}),
                **options.extra_body,
            }

    def _request_once(
        self, http_request: _HttpRequest, stream: bool = False
    ) -> httpx2.Response:
        """Send one HTTP request and raise on an unsuccessful response."""
        if self._httpx_client is None:
            raise RuntimeError("This client only supports asynchronous requests.")
        request = http_request.build(self._httpx_client)
        response = self._httpx_client.send(request, stream=stream)
        if stream and not response.is_success:
            # Preserve the error body and release the connection before retrying.
            try:
                response.read()
            finally:
                response.close()
        response.raise_for_status()
        return response

    async def _async_request_once(
        self, http_request: _HttpRequest, stream: bool = False
    ) -> httpx2.Response:
        if self._async_httpx_client is None:
            raise RuntimeError("This client only supports synchronous requests.")
        request = http_request.build(self._async_httpx_client)
        response = await self._async_httpx_client.send(request, stream=stream)
        if stream and not response.is_success:
            try:
                await response.aread()
            finally:
                await response.aclose()
        response.raise_for_status()
        return response

    def _request(
        self,
        http_request: _HttpRequest,
        http_options: HttpOptions | None = None,
        stream: bool = False,
    ) -> httpx2.Response:
        """Use the request's retry policy when supplied, otherwise the client's."""
        retry = self._retry
        if http_options is not None and http_options.retry_options is not None:
            retry = tenacity.Retrying(**_retry_args(http_options.retry_options))
        return retry(self._request_once, http_request, stream)

    async def _async_request(
        self,
        http_request: _HttpRequest,
        http_options: HttpOptions | None = None,
        stream: bool = False,
    ) -> httpx2.Response:
        if http_options is not None and http_options.retry_options is not None:
            retry = tenacity.AsyncRetrying(**_retry_args(http_options.retry_options))
        else:
            # Concurrent tasks on the same thread need independent retry state.
            retry = self._async_retry.copy()
        return await retry(self._async_request_once, http_request, stream)

    def request(
        self,
        http_method: str,
        path: str,
        request_dict: dict[str, object],
        http_options: HttpOptionsOrDict | None = None,
    ) -> HttpResponse:
        """Send a synchronous request and return the response headers and text."""
        if isinstance(http_options, dict):
            http_options = HttpOptions.model_validate(http_options)
        http_request = self._build_request(
            http_method, path, request_dict, http_options
        )
        response = self._request(http_request, http_options, stream=False)
        return HttpResponse(headers=dict(response.headers), body=response.text)

    async def async_request(
        self,
        http_method: str,
        path: str,
        request_dict: dict[str, object],
        http_options: HttpOptionsOrDict | None = None,
    ) -> HttpResponse:
        if isinstance(http_options, dict):
            http_options = HttpOptions.model_validate(http_options)
        http_request = self._build_request(
            http_method, path, request_dict, http_options
        )
        response = await self._async_request(http_request, http_options, stream=False)
        return HttpResponse(headers=dict(response.headers), body=response.text)

    def request_streamed(
        self,
        http_method: str,
        path: str,
        request_dict: dict[str, object],
        http_options: HttpOptionsOrDict | None = None,
    ) -> Generator[HttpResponse, None, None]:
        """Retry only the initial request and release the stream on early exit."""
        if isinstance(http_options, dict):
            http_options = HttpOptions.model_validate(http_options)
        request = self._build_request(http_method, path, request_dict, http_options)
        with closing(self._request(request, http_options, stream=True)) as response:
            yield from EventStream(response, self._stream_error_prefix)

    async def async_request_streamed(
        self,
        http_method: str,
        path: str,
        request_dict: dict[str, object],
        http_options: HttpOptionsOrDict | None = None,
    ) -> AsyncGenerator[HttpResponse, None]:
        if isinstance(http_options, dict):
            http_options = HttpOptions.model_validate(http_options)
        request = self._build_request(http_method, path, request_dict, http_options)

        async def events() -> AsyncGenerator[HttpResponse, None]:
            # Acquire the connection only when the caller starts iterating.
            response = await self._async_request(request, http_options, stream=True)
            async with aclosing(response):
                async for event in EventStream(response, self._stream_error_prefix):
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
