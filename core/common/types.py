"""Shared validation rules and HTTP types for API clients."""

from typing import Any, Literal

import httpx2
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    """Reject unknown input fields and tolerate new fields in API responses."""

    model_config = ConfigDict(
        extra="forbid",
        arbitrary_types_allowed=True,
        hide_input_in_errors=True,
    )

    @model_validator(mode="before")
    @classmethod
    def _filter_response_fields(cls, value: Any, info: ValidationInfo) -> Any:
        if (
            info.context != "api_response"
            or cls.model_config.get("extra") == "allow"
            or not isinstance(value, dict)
        ):
            return value
        fields = cls.model_fields
        aliases = {field.alias for field in fields.values()}
        return {k: v for k, v in value.items() if k in fields or k in aliases}


class CamelCaseModel(ApiModel):
    """Accept snake_case names and camelCase aliases."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )


class HttpRetryOptions(CamelCaseModel):
    """Retry policy for HTTP requests."""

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
    exp_base: float = Field(default=2, gt=0, description="Base for exponential backoff.")
    jitter: float = Field(
        default=1, ge=0, description="Maximum random delay in seconds added to backoff."
    )
    http_status_codes: tuple[int, ...] = Field(
        default=(408, 429, 500, 502, 503, 504, 529),
        description="HTTP status codes that trigger a retry.",
    )


class HttpOptions(CamelCaseModel):
    """HTTP settings shared by API clients and individual requests."""

    base_url: str | None = Field(
        default=None,
        description="Gateway URL. Required when creating a client and inherited by requests.",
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
        default=None, repr=False, description="Additional HTTP request headers."
    )
    extra_query: dict[str, Any] | None = Field(
        default=None, description="Additional URL query parameters."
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
        default=None, description="Additional fields for the request body."
    )
    retry_options: HttpRetryOptions | None = Field(
        default=None, description="Retry policy. Retries are disabled by default."
    )

    @property
    def timeout_seconds(self) -> float | None:
        return self.timeout / 1000 if self.timeout else None

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        url = AnyHttpUrl(value.strip())
        if url.username or url.password:
            raise ValueError("base_url must not contain credentials")
        if url.query is not None or url.fragment is not None:
            raise ValueError("base_url must not contain a query or fragment")
        return str(url).rstrip("/")


HttpOptionsOrDict = HttpOptions | dict[str, Any]


class HttpResponse(CamelCaseModel):
    """HTTP headers and optional response text."""

    headers: dict[str, str] | None = Field(
        default=None, description="HTTP response headers."
    )
    body: str | None = Field(
        default=None, description="JSON text of the response or a single stream event."
    )
