"""HTTP client for the OpenAI API."""

from ..common._api_client import HttpClient
from ..common.types import HttpOptions

CODEX_MODELS_PATH = "backend-api/codex/models"


class BaseApiClient(HttpClient):
    """Use the supplied API prefix, including /v1 when required by the gateway."""

    _base_url_version = "v1"
    _stream_error_prefix = "OpenAI stream error"

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _api_path(self, options: HttpOptions, path: str) -> str:
        if path != CODEX_MODELS_PATH:
            return super()._api_path(options, path)

        # The direct catalog is a sibling of the versioned API.
        prefix = self._base_path.removesuffix("/v1").removesuffix("/backend-api/codex")
        return f"{prefix}/{path}"
