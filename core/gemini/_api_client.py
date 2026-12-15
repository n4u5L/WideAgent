"""Gemini authentication and request formatting."""

import math
from copy import deepcopy
from typing import Any

from ..common._api_client import HttpClient, _Body, _merge_headers
from .types import HttpOptions


def _merge_body(body: dict[str, object], extra: dict[str, Any]) -> dict[str, object]:
    """Match snake_case and camelCase keys without modifying either input."""
    result = body.copy()
    names = {key.replace("_", "").lower(): key for key in body}
    for key, value in extra.items():
        name = names.get(key.replace("_", "").lower(), key)
        current = result.get(name)
        if isinstance(current, dict) and isinstance(value, dict):
            result[name] = _merge_body(current, value)
        else:
            result[name] = deepcopy(value)
    return result


class BaseApiClient(HttpClient):
    """Send Gemini API requests using v1beta by default."""

    _default_api_version = "v1beta"
    _stream_error_prefix = "Gemini stream error"

    def _auth_headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.api_key}

    def _headers_and_body(
        self, method: str, data: _Body, options: HttpOptions
    ) -> tuple[dict[str, str] | None, _Body]:
        headers = options.headers
        if timeout := options.timeout_seconds:
            headers = _merge_headers(
                {"X-Server-Timeout": str(math.ceil(timeout))}, headers
            )

        if isinstance(data, dict):
            # Routing metadata is separate from the JSON body.
            data = {k: v for k, v in data.items() if not k.startswith("_")}
            if options.extra_body:
                data = _merge_body(data, options.extra_body)
        return headers, data
