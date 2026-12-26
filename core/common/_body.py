"""Bound the HTTP representation before interpreting it as JSON or SSE."""

import asyncio
import logging
import zlib
from time import monotonic_ns
from collections.abc import AsyncGenerator, Generator, Iterator
from contextlib import aclosing, contextmanager

import httpx2

from ._result import aclose_stream, close_stream
from .types import HttpResponse, ResponseLimitError, StreamError

MAX_BODY_BYTES = 64 << 20
MAX_ERROR_BYTES = 1 << 20
MAX_GZIP_MEMBERS = 1024
_BLOCK = 64 << 10


def is_json(response: httpx2.Response, *, streaming: bool = False) -> bool:
    values = response.headers.get_list("content-type")
    if len(values) != 1:
        raise StreamError("Expected one Content-Type header.")
    media = values[0].partition(";")[0].strip(" \t").lower()
    # Some relays label SSE as plain text or binary. Only streaming requests
    # accept these labels, and the body still has to pass the SSE parser.
    if streaming and media in ("text/event-stream", "application/event-stream", "text/plain", "application/octet-stream"):
        return False
    if media == "application/json" or (
        media.startswith("application/") and media.endswith("+json")
        and len(media) > len("application/+json")
        and all(c.isascii() and (c.isalnum() or c in "!#$%&'*+-.^_\x60|~") for c in media[12:])
    ):
        return True
    raise StreamError(f"Unexpected response Content-Type {media[:100]!r}.")


@contextmanager
def _read_errors() -> Iterator[None]:
    # httpx2 closes its raw iterator in finally. A CloseError there can
    # replace the active read error or cancellation before we see either.
    try:
        yield
    except httpx2.CloseError as exc:
        primary = exc.__context__
        if isinstance(primary, (httpx2.TransportError, asyncio.CancelledError)):
            raise primary from exc
        raise


class ResponseBody:
    """Yield the allowed prefix *before* reporting an overrun, even within a chunk.

    httpx2 handles transfer framing. For live compressed bodies, check the trailer
    and handle concatenated gzip members (zlib.flush alone does neither).
    """

    def __init__(self, response: httpx2.Response) -> None:
        self.response = response
        # Timestamp each httpx2 read before decompression. Decoding one read
        # into several blocks must not create artificial gaps between events.
        self.received_ns = None
        self.limit = MAX_BODY_BYTES if response.status_code == 200 else MAX_ERROR_BYTES
        self.remaining = self.limit
        self.encoded = 0
        self.cached = response.is_stream_consumed
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in ("identity", "gzip", "x-gzip", "deflate"):
            raise httpx2.DecodingError(
                f"Unsupported Content-Encoding {encoding[:100]!r}.", request=response.request
            )
        self.gzip = encoding in ("gzip", "x-gzip")
        self.members = 1
        self.decoder = None
        if not self.cached and encoding != "identity":
            self.decoder = zlib.decompressobj(31 if self.gzip else 15)

    def _decode(self, raw: bytes) -> Iterator[bytes]:
        if self.decoder is None:
            yield raw
            return
        # Bound input too, including headers and empty compressed members.
        start = 0
        while start < len(raw):
            block = raw[start:start + min(_BLOCK, self.limit * 2 - self.encoded)]
            if not block:
                raise ResponseLimitError("Encoded HTTP body is too large.")
            start += len(block)
            self.encoded += len(block)
            while block:
                if self.decoder.eof:
                    if not self.gzip:
                        raise httpx2.DecodingError("Trailing deflate data.", request=self.response.request)
                    self.members += 1
                    if self.members > MAX_GZIP_MEMBERS:
                        raise ResponseLimitError("Too many gzip members.")
                    self.decoder = zlib.decompressobj(31)
                # zlib raises without returning any prefix from a bad call.
                # Recover exactly the output preceding the first failing byte,
                # just as if the transport had supplied one byte at a time.
                before = self.decoder.copy() if len(block) > 1 else None
                try:
                    data = self.decoder.decompress(block, _BLOCK)
                except zlib.error as exc:
                    if before is not None:
                        for byte in block:
                            try:
                                prefix = before.decompress(bytes([byte]), _BLOCK)
                            except zlib.error:
                                break
                            if prefix:
                                yield prefix
                    raise httpx2.DecodingError(str(exc), request=self.response.request) from exc
                if data:
                    yield data
                block = self.decoder.unused_data if self.decoder.eof else self.decoder.unconsumed_tail

    def _feed(self, raw: bytes) -> Iterator[bytes]:
        for data in self._decode(raw):
            if len(data) > self.remaining:
                if self.remaining:
                    yield data[:self.remaining]
                raise ResponseLimitError("HTTP response body is too large.")
            self.remaining -= len(data)
            if data:
                yield data

    def _finish(self) -> None:
        if self.decoder is not None and not self.decoder.eof:
            raise httpx2.DecodingError("Truncated compressed response.", request=self.response.request)

    def chunks(self) -> Generator[bytes, None, None]:
        source = self.response.iter_bytes() if self.cached else self.response.iter_raw()
        try:
            with _read_errors():
                for raw in source:
                    self.received_ns = monotonic_ns()
                    yield from self._feed(raw)
                self._finish()
        finally:
            if isinstance(source, Generator):
                source.close()

    async def async_chunks(self) -> AsyncGenerator[bytes, None]:
        source = self.response.aiter_bytes() if self.cached else self.response.aiter_raw()
        async with aclosing(source):
            with _read_errors():
                async for raw in source:
                    self.received_ns = monotonic_ns()
                    logging.getLogger(__name__).debug("stream raw ns=%d bytes=%d", self.received_ns, len(raw))
                    for data in self._feed(raw):
                        yield data
                self._finish()


@contextmanager
def _buffer(response: httpx2.Response) -> Iterator[bytearray]:
    """Preserve HTTP status even if the diagnostic body cannot be read in full."""
    data = bytearray()
    if response.status_code == 200:
        is_json(response)
        yield data
        return

    try:
        response.raise_for_status()
    except httpx2.HTTPStatusError as exc:
        error = exc
    else:
        error = httpx2.HTTPStatusError(
            f"Expected HTTP 200, received {response.status_code}.",
            request=response.request, response=response,
        )
    cause = None
    try:
        yield data
    except (httpx2.HTTPError, ResponseLimitError, OSError) as exc:
        cause = exc
    # Bytes here are already decoded. Keep the original headers for diagnostics.
    buffered = httpx2.Response(
        response.status_code, content=bytes(data), request=response.request,
        extensions=response.extensions, history=response.history,
    )
    buffered.headers = response.headers
    error.response = buffered
    raise error from cause


def _document(response: httpx2.Response, data: bytearray) -> HttpResponse:
    result = HttpResponse(
        status_code=response.status_code, headers=dict(response.headers),
        body=data.decode("utf-8-sig"),
    )
    result._request = response.request
    return result


def read_response(response: httpx2.Response) -> HttpResponse:
    with close_stream(response), _buffer(response) as data:
        for chunk in ResponseBody(response).chunks():
            data.extend(chunk)
    return _document(response, data)


async def async_read_response(response: httpx2.Response) -> HttpResponse:
    async with aclose_stream(response):
        with _buffer(response) as data:
            async for chunk in ResponseBody(response).async_chunks():
                data.extend(chunk)
    return _document(response, data)
