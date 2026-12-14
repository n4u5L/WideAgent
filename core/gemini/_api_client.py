"""Gemini authentication and request formatting."""

import math
from copy import deepcopy
from typing import Any

from ..common._api_client import HttpClient, _HttpRequest, _merge_headers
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

    def _prepare_request(self, request: _HttpRequest, options: HttpOptions) -> None:
        if request.timeout:
            request.headers = _merge_headers(
                {"X-Server-Timeout": str(math.ceil(request.timeout))}, request.headers
            )

        if isinstance(request.data, dict):
            # Routing fields such as _url and _query are already encoded in path.
            data = {
                key: value
                for key, value in request.data.items()
                if not key.startswith("_")
            }
            request.data = (
                _merge_body(data, options.extra_body) if options.extra_body else data
            )
