"""Lazy iteration over Gemini list responses."""

from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any, Generic, TypeVar

from . import types

_T = TypeVar("_T")


class _BasePager(Generic[_T]):
    """Keep only the current page and the options for fetching the next page."""

    def __init__(
        self,
        name: str,
        request: Callable[..., Any],
        response: types.ListModelsResponse,
        config: types.ListModelsConfigOrDict,
    ) -> None:
        self.name = name
        self._request = request
        self.config = dict(config)
        self.page: list[_T]
        self._set_page(response)
        size = self.config.get("page_size")
        self.page_size = len(self.page) if size is None else size

    def _set_page(self, response: types.ListModelsResponse) -> None:
        self.page = getattr(response, self.name) or []
        self.http_response = response.http_response
        self.config = {**self.config, "page_token": response.next_page_token}
        self._index = 0

    def __len__(self) -> int:
        return len(self.page)

    def __getitem__(self, index: int) -> _T:
        return self.page[index]

    def _next_item(self) -> _T:
        item = self.page[self._index]
        self._index += 1
        return item


class Pager(_BasePager[_T]):
    def __iter__(self) -> Iterator[_T]:
        self._index = 0
        return self

    def __next__(self) -> _T:
        while self._index >= len(self.page):
            if not self.config["page_token"]:
                raise StopIteration
            self.next_page()
        return self._next_item()

    def next_page(self) -> list[_T]:
        """Fetch exactly one page, raising IndexError after the final page."""
        if not self.config["page_token"]:
            raise IndexError("No more pages to fetch.")
        self._set_page(self._request(config=self.config))
        return self.page


class AsyncPager(_BasePager[_T]):
    def __aiter__(self) -> AsyncIterator[_T]:
        self._index = 0
        return self

    async def __anext__(self) -> _T:
        while self._index >= len(self.page):
            if not self.config["page_token"]:
                raise StopAsyncIteration
            await self.next_page()
        return self._next_item()

    async def next_page(self) -> list[_T]:
        """Fetch exactly one page, raising IndexError after the final page."""
        if not self.config["page_token"]:
            raise IndexError("No more pages to fetch.")
        self._set_page(await self._request(config=self.config))
        return self.page
