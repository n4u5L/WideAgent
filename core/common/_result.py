"""A single-pass API stream. Only its producer can publish a final result."""

from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Generic, Self, TypeVar

import httpx2

from .types import StreamError

_Event = TypeVar("_Event")
_Final = TypeVar("_Final")


@contextmanager
def preserve_error(primary: object) -> Iterator[None]:
    """Report cleanup failures without replacing an error or cancellation."""
    try:
        yield
    except Exception as cleanup:
        if not isinstance(primary, BaseException) or isinstance(primary, GeneratorExit):
            raise
        if primary.__cause__ is not None:
            raise primary from BaseExceptionGroup("While closing the stream", [primary.__cause__, cleanup])
        raise primary from cleanup


@contextmanager
def close_stream(stream: Generator | httpx2.Response) -> Iterator[None]:
    try:
        yield
    except BaseException as exc:
        with preserve_error(exc):
            stream.close()
        raise
    else:
        stream.close()


@asynccontextmanager
async def aclose_stream(stream: AsyncGenerator | httpx2.Response) -> AsyncIterator[None]:
    try:
        yield
    except BaseException as exc:
        with preserve_error(exc):
            await stream.aclose()
        raise
    else:
        await stream.aclose()


class Result(Generic[_Final]):
    value: _Final | None = None

    def get(self) -> _Final:
        if self.value is None:
            raise StreamError("Stream was closed before a final result was available.")
        return self.value


class Stream(Iterator[_Event], Generic[_Event, _Final]):
    """Iterate to completion or use a with block when stopping early."""

    def __init__(self, generate: Callable[[Result[_Final]], Generator[_Event, None, None]]) -> None:
        self._result: Result[_Final] = Result()
        self._events = generate(self._result)

    def __next__(self) -> _Event:
        return next(self._events)

    def get_final_response(self) -> _Final:
        """Consume remaining events and return the provider's terminal result."""
        for _ in self:
            pass
        return self._result.get()

    def close(self) -> None:
        self._events.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        with preserve_error(exc_info[1]):
            self.close()


class AsyncStream(AsyncIterator[_Event], Generic[_Event, _Final]):
    """Iterate to completion or use an async with block when stopping early."""

    def __init__(self, generate: Callable[[Result[_Final]], AsyncGenerator[_Event, None]]) -> None:
        self._result: Result[_Final] = Result()
        self._events = generate(self._result)

    async def __anext__(self) -> _Event:
        return await anext(self._events)

    async def get_final_response(self) -> _Final:
        """Consume remaining events and return the provider's terminal result."""
        async for _ in self:
            pass
        return self._result.get()

    async def aclose(self) -> None:
        await self._events.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        with preserve_error(exc_info[1]):
            await self.aclose()
