"""HTTP client for the OpenAI API."""

from urllib.parse import urlsplit

from ..common._api_client import HttpClient
from ..common.types import HttpOptions

CODEX_MODELS_PATH = "backend-api/codex/models"


class BaseApiClient(HttpClient):
    """Send bearer-authenticated requests using v1 by default."""

    _default_api_version = "v1"
    _stream_error_prefix = "OpenAI stream error"

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _build_url(self, options: HttpOptions, path: str = "") -> str:
        if path.partition("?")[0] != CODEX_MODELS_PATH:
            return super()._build_url(options, path)

        # The direct catalog is a sibling of the versioned API.
        base = urlsplit(options.base_url or self.base_url)
        prefix = base.path.removesuffix("/v1").removesuffix("/backend-api/codex")
        return f"{base.scheme}://{base.netloc}{prefix}/{path}"
