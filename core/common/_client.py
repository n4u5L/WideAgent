"""Shared response construction and lifetime management for API clients."""

from typing import Any, Generic, Literal, Self, TypeVar

from ._api_client import HttpClient
from ._json import JsonBudget, loads
from ._models import construct_model
from ._result import preserve_error
from .types import ApiError, ApiModel, HttpOptionsInput, HttpResponse, StreamError

_ClientT = TypeVar("_ClientT", bound=HttpClient)
_ModelT = TypeVar("_ModelT", bound=ApiModel)


_HEARTBEATS = {"ping", "heartbeat", "keepalive", "keep-alive"}


def is_heartbeat(response: HttpResponse) -> bool:
    if response.event in (None, "error", "response.error"):
        return False
    body = (response.body or "").strip()
    if not body or body in _HEARTBEATS:
        return True
    if response.event in _HEARTBEATS and not body.startswith("{"):
        return True
    if body.startswith("{") and (response.event in _HEARTBEATS or len(body) < 256 and '"type"' in body):
        data = loads(body)
        return isinstance(data, dict) and not data.get("error") and (
            response.event in _HEARTBEATS or isinstance(data.get("type"), str) and data["type"] in _HEARTBEATS
        )
    return False


class _BaseClient(Generic[_ClientT]):
    _api_client_type: type[_ClientT]
    _mode: Literal["sync", "async"]

    def __init__(
        self,
        api_client: _ClientT | None = None,
        *,
        api_key: str | None = None,
        http_options: HttpOptionsInput | None = None,
        _strict_response_validation: bool = False,
        gateway_compatibility: bool = False,
    ) -> None:
        """Construct nested responses by default, or validate them with Pydantic.

        The validation setting belongs to this client, even when sharing an HTTP client.
        """
        self._strict_response_validation = _strict_response_validation
        self._gateway_compatibility = gateway_compatibility
        self._owns_api_client = api_client is None
        if api_client is None:
            api_client = self._api_client_type(
                api_key=api_key, http_options=http_options, _mode=self._mode
            )
        elif api_key is not None or http_options is not None:
            raise ValueError("Pass either api_client or api_key and http_options.")
        self._api_client = api_client

    def _decode_json(self, response: HttpResponse, budget: JsonBudget | None = None) -> dict[str, Any]:
        error_event = response.event in ("error", "response.error")
        prefix = self._api_client_type._stream_error_prefix
        if response.event is None:
            prefix = prefix.replace("stream error", "error")
        try:
            data = loads(response.body or "", budget)
        except ValueError as exc:
            if error_event or response.event == "response.failed":
                raise ApiError(prefix, response, response.body) from exc
            raise
        if error_event or isinstance(data, dict) and (
            data.get("type") in ("error", "response.error")
            or (data.get("error") is not None and not (
                response.event is None and data.get("object") == "response"
                and data.get("status") == "failed" and isinstance(data.get("id"), str)
                and data["id"]
            ))
        ):
            raise ApiError(prefix, response, data)
        if not isinstance(data, dict):
            raise StreamError("Expected a JSON object from the API.")
        return data

    def _process_response_data(self, model: type[_ModelT], data: Any) -> _ModelT:
        if self._strict_response_validation or not isinstance(data, dict):
            return model.model_validate(data, context="api_response")
        return construct_model(model, data)


class SyncClient(_BaseClient[_ClientT]):
    _mode = "sync"

    def close(self) -> None:
        if self._owns_api_client:
            self._api_client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        with preserve_error(exc_info[1]):
            self.close()


class AsyncClient(_BaseClient[_ClientT]):
    _mode = "async"

    async def aclose(self) -> None:
        if self._owns_api_client:
            await self._api_client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        with preserve_error(exc_info[1]):
            await self.aclose()
