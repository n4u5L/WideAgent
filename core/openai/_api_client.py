"""HTTP client for the OpenAI API."""

from typing import Any

from ..common._api_client import HttpClient, _Body
from ..common.types import HttpOptions

CODEX_MODELS_PATH = "backend-api/codex/models"


class BaseApiClient(HttpClient):
    """Use the supplied API prefix, including /v1 when required by the gateway."""

    _base_url_version = "v1"
    _stream_error_prefix = "OpenAI stream error"

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _merge_body(
        self, data: dict[str, object], extra: dict[str, Any], *, defaults: bool = False
    ) -> dict[str, object]:
        if defaults:
            data, extra = extra, data
        merged = data | extra
        text, patch = data.get("text"), extra.get("text")
        if isinstance(text, dict) and isinstance(patch, dict):
            merged["text"] = text | patch
        return merged

    def _headers_and_body(
        self, method: str, data: _Body, options: HttpOptions
    ) -> tuple[dict[str, str] | None, _Body]:
        headers, body = super()._headers_and_body(method, data, options)
        if isinstance(data, dict) and isinstance(body, dict) and body is not data:
            if body.get("stream", False) is not data.get("stream", False):
                raise ValueError("extra_body cannot change the response stream mode.")
            text, merged = data.get("text"), body.get("text")
            fmt = text.get("format") if isinstance(text, dict) else None
            if isinstance(fmt, dict) and fmt.get("type") in (
                "json_schema",
                "json_object",
            ):
                if not isinstance(merged, dict) or merged.get("format") != fmt:
                    raise ValueError(
                        "extra_body cannot replace the response text format."
                    )
        return headers, body

    def _api_path(self, options: HttpOptions, path: str) -> str:
        if path != CODEX_MODELS_PATH:
            return super()._api_path(options, path)

        # The direct catalog is a sibling of the versioned API.
        prefix = self._base_path.removesuffix("/v1").removesuffix("/backend-api/codex")
        return f"{prefix}/{path}"
