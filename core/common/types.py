"""Shared validation rules and HTTP types for API clients."""

from typing import Any, Literal, Self, TypedDict

import httpx2
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel


def _decode_dot_segment(segment: str) -> str:
    """Recognize escaped dot segments without decoding data such as %2F."""
    dots = segment.lower().replace("%2e", ".")
    return dots if dots in (".", "..") else segment


class ApiModel(BaseModel):
    """Keep new API fields accessible on response objects and in model dumps."""

    model_config = ConfigDict(
        extra="allow",
        arbitrary_types_allowed=True,
        hide_input_in_errors=True,
    )

    def to_dict(self) -> dict[str, Any]:
        """Serialize protocol fields with aliases, retaining explicit nulls."""
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True)


class CamelCaseModel(ApiModel):
    """Accept snake_case names and camelCase aliases."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )

    @model_validator(mode="after")
    def _check_aliases(self) -> Self:
        # If both spellings are present Pydantic can keep the second as an
        # extra, making attribute access disagree with the serialized data.
        if self.model_extra and self.model_extra.keys() & type(self).model_fields.keys():
            raise ValueError("Both the name and alias of a field were supplied.")
        return self


class HttpRetryOptions(CamelCaseModel):
    """Retry policy for HTTP requests."""

    model_config = ConfigDict(extra="forbid")

    attempts: int = Field(
        default=5,
        ge=0,
        description="Maximum attempts including the first request. Set to 0 or 1 to disable retries.",
    )
    initial_delay: float = Field(
        default=1, ge=0, description="Delay in seconds before the first retry."
    )
    max_delay: float = Field(
        default=60, ge=0, description="Maximum delay in seconds between attempts."
    )
    exp_base: float = Field(
        default=2, gt=0, description="Base for exponential backoff."
    )
    jitter: float = Field(
        default=1, ge=0, description="Maximum random delay in seconds added to backoff."
    )
    http_status_codes: tuple[int, ...] = Field(
        default=(408, 429, 500, 502, 503, 504, 529),
        description="HTTP status codes that trigger a retry.",
    )


class HttpOptions(CamelCaseModel):
    """HTTP settings shared by API clients and individual requests."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    base_url: str | httpx2.URL | None = Field(
        default=None,
        description=(
            "Gateway URL, stored as an httpx2.URL and serialized as a string. "
            "Required at client creation and fixed for all requests."
        ),
    )
    base_url_resource_scope: Literal["COLLECTION"] | None = Field(
        default=None,
        description="Use COLLECTION to append the resource path directly to the base URL.",
    )
    api_version: str | None = Field(
        default=None,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="API version. Defaults to the client's version.",
    )
    headers: dict[str, str] | None = Field(
        default=None,
        validation_alias=AliasChoices("headers", "extra_headers", "extraHeaders"),
        repr=False,
        description="Requests cannot override Host or the provider's authentication headers.",
    )
    extra_query: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Request values override client defaults, which override httpx2 params. "
            "Conflicting values for query parameters set by the API are rejected."
        ),
    )
    timeout: int | None = Field(
        default=None, ge=0, description="Request timeout in milliseconds."
    )
    client_args: dict[str, Any] | None = Field(
        default=None, description="Keyword arguments for httpx2.Client."
    )
    async_client_args: dict[str, Any] | None = Field(
        default=None, description="Keyword arguments for httpx2.AsyncClient."
    )
    httpx_client: httpx2.Client | None = Field(
        default=None, description="Synchronous client managed by the caller."
    )
    httpx_async_client: httpx2.AsyncClient | None = Field(
        default=None, description="Asynchronous client managed by the caller."
    )
    extra_body: dict[str, Any] | None = Field(
        default=None,
        description="Client defaults fill missing fields. Per-request extras override ordinary body fields.",
    )
    retry_options: HttpRetryOptions | None = Field(
        default=None, description="Retry policy. Retries are disabled by default."
    )

    @property
    def timeout_seconds(self) -> float | None:
        # A long generation can take many reads. Bound each wait, not the turn.
        if self.timeout is None:
            return 300
        return self.timeout / 1000 if self.timeout else None

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | httpx2.URL | None) -> httpx2.URL | None:
        if value is None:
            return None
        raw = value.strip(" ") if isinstance(value, str) else str(value)
        if " " in raw or "\\" in raw or not raw.isprintable():
            raise ValueError("base_url contains whitespace, controls or backslashes")
        if "?" in raw or "#" in raw:
            raise ValueError("base_url must not contain a query or fragment")
        try:
            url = value if isinstance(value, httpx2.URL) else httpx2.URL(raw)
        except httpx2.InvalidURL as exc:
            raise ValueError("Invalid base_url") from exc
        if url.scheme not in ("http", "https") or not url.raw_host:
            raise ValueError("base_url requires http:// or https:// and a host")
        # An empty userinfo marker is normalized away by httpx2.
        if url.userinfo or raw.partition("://")[2].startswith("@"):
            raise ValueError("base_url must not contain credentials")
        if url.port is not None and not 0 <= url.port <= 65535:
            raise ValueError("Invalid base_url port")
        path = url.raw_path.decode("ascii").rstrip("/")
        if "%2e" in path.lower():
            path = "/".join(_decode_dot_segment(part) for part in path.split("/"))
        return url.copy_with(path=path)

    @field_serializer("base_url", when_used="unless-none")
    def _serialize_base_url(self, url: httpx2.URL) -> str:
        return str(url)


class HttpRetryOptionsParam(TypedDict, total=False):
    attempts: int
    initial_delay: float
    max_delay: float
    exp_base: float
    jitter: float
    http_status_codes: list[int] | tuple[int, ...]


class HttpOptionsParam(TypedDict, total=False):
    """Dictionary input normalized by the HTTP client at the transport boundary."""

    base_url: str | httpx2.URL | None
    base_url_resource_scope: Literal["COLLECTION"] | None
    api_version: str | None
    headers: dict[str, str] | None
    extra_headers: dict[str, str] | None
    extra_query: dict[str, Any] | None
    timeout: int | None
    client_args: dict[str, Any] | None
    async_client_args: dict[str, Any] | None
    httpx_client: httpx2.Client | None
    httpx_async_client: httpx2.AsyncClient | None
    extra_body: dict[str, Any] | None
    retry_options: HttpRetryOptions | HttpRetryOptionsParam | None


HttpOptionsInput = HttpOptions | HttpOptionsParam


class HttpResponse(CamelCaseModel):
    """One JSON document or dispatched SSE message, with its HTTP context."""

    _request: httpx2.Request | None = PrivateAttr(default=None)
    # Monotonic time of the read that completed the event. Events completed
    # by the same read share a timestamp, regardless of parsing time.
    received_ns: int | None = None
    # HTTP framing can establish the body boundary. The provider protocol
    # still determines whether generation finished successfully.
    framed: bool = False
    status_code: int | None = None
    headers: dict[str, str] | None = Field(
        default=None, description="HTTP response headers."
    )
    body: str | None = Field(
        default=None, description="JSON text of the response or a single stream event."
    )
    event: str | None = None  # None for a JSON document, "message" for unnamed SSE.
    last_event_id: str | None = None
    retry: int | None = None

    def metadata(self) -> "HttpResponse":
        """Do not retain the request (including credentials) or body in results."""
        return HttpResponse(
            received_ns=self.received_ns,
            framed=self.framed,
            status_code=self.status_code,
            headers=self.headers,
            event=self.event,
            last_event_id=self.last_event_id,
            retry=self.retry,
        )


class StreamError(ValueError):
    """A protocol violation or an unfinished API stream."""


class StreamInterruptedError(StreamError):
    """The stream ended before its protocol completion marker."""


class ResponseLimitError(ValueError):
    """A response exceeded a local resource limit."""


class ApiError(httpx2.RequestError):
    """An error reported by the API inside a successful HTTP response."""

    def __init__(self, prefix: str, response: HttpResponse, data: Any) -> None:
        self.response = response
        self.data = data
        error = data
        if isinstance(data, dict):
            if data.get("type") == "response.failed" and isinstance(data.get("response"), dict):
                error = data["response"]
            error = error.get("error") or error
        message = error.get("message") if isinstance(error, dict) else error
        detail = message[:1024] if isinstance(message, str) else response.event
        super().__init__(f"{prefix}: {detail or 'API error'}", request=response._request)
