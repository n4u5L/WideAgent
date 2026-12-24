"""Gemini authentication and request formatting."""

import math
from copy import deepcopy
from typing import Any

from ..common._api_client import HttpClient, _Body, _merge_headers
from .types import HttpOptions


class BaseApiClient(HttpClient):
    """Send Gemini API requests using v1beta by default."""

    _default_api_version = "v1beta"
    _stream_error_prefix = "Gemini stream error"

    def _auth_headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.api_key}

    def _merge_body(
        self, data: dict[str, object], extra: dict[str, Any], *, defaults: bool = False
    ) -> dict[str, object]:
        """Keep the API field spelling when an extension uses snake_case."""
        result = data.copy()
        names = {key.replace("_", "").lower(): key for key in data}
        for key, value in extra.items():
            name = names.setdefault(key.replace("_", "").lower(), key)
            current = result.get(name)
            if isinstance(current, dict) and isinstance(value, dict):
                if defaults and name in ("responseSchema", "responseJsonSchema"):
                    continue
                result[name] = self._merge_body(current, value, defaults=defaults)
            elif not defaults or name not in result:
                result[name] = deepcopy(value)
        return result

    def _headers_and_body(
        self, method: str, data: _Body, options: HttpOptions
    ) -> tuple[dict[str, str] | None, _Body]:
        if isinstance(data, dict):
            # Routing metadata is separate from the JSON body.
            data = {k: v for k, v in data.items() if not k.startswith("_")}
        headers, body = super()._headers_and_body(method, data, options)
        if options.timeout and (timeout := options.timeout_seconds):
            headers = _merge_headers(
                {"X-Server-Timeout": str(math.ceil(timeout))}, headers
            )

        if isinstance(data, dict) and isinstance(body, dict) and body is not data:
            if (
                "continuationToken" in data
                and body.get("continuationToken") != data["continuationToken"]
            ):
                raise ValueError(
                    "extra_body cannot replace an active continuation token."
                )
            config = data.get("generationConfig")
            merged = body.get("generationConfig")
            schemas = {"responseSchema", "responseJsonSchema"}
            if isinstance(config, dict) and schemas.intersection(config):
                for field in schemas:
                    if not isinstance(merged, dict) or merged.get(field) != config.get(
                        field
                    ):
                        raise ValueError(
                            f"extra_body cannot replace generationConfig.{field}."
                        )
        return headers, body
