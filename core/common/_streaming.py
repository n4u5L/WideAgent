"""Interpret UTF-8 server-sent events from one HTTP response."""

import asyncio
import logging
import re
from collections.abc import AsyncGenerator, Iterator
from contextlib import aclosing, closing

import httpx2

from ._body import ResponseBody, is_json
from .types import HttpResponse, ResponseLimitError, StreamError

# One logical line / one dispatch block, independent of transport chunk sizes.
MAX_LINE_BYTES = 16 << 20
MAX_EVENT_BYTES = 32 << 20
MAX_EVENT_LINES = 65536
MAX_EVENTS = 200000
_EOL = re.compile(br"\r\n?|\n")


class _SseLines:
    """CR and LF cannot occur inside a UTF-8 multibyte sequence."""

    def __init__(self) -> None:
        self.pending = bytearray()
        self.after_cr = False

    def _append(self, chunk: bytes, start: int, end: int) -> None:
        if len(self.pending) + end - start > MAX_LINE_BYTES:
            raise ResponseLimitError("SSE line is too long.")
        self.pending.extend(memoryview(chunk)[start:end])

    def feed(self, chunk: bytes) -> Iterator[bytearray]:
        if not chunk:
            return
        start = 1 if self.after_cr and chunk.startswith(b"\n") else 0
        self.after_cr = chunk.endswith(b"\r")
        for end in _EOL.finditer(chunk, start):
            self._append(chunk, start, end.start())
            line, self.pending = self.pending, bytearray()
            yield line
            start = end.end()
        self._append(chunk, start, len(chunk))


class _SseEvents:
    """WHATWG §9.2.6. Only a blank line dispatches. EOF discards pending data."""

    def __init__(self) -> None:
        self.lines = _SseLines()
        self.first = True
        self.data: list[str] = []
        self.event = ""
        self.last_event_id = ""
        self.retry: int | None = None
        self.size = self.count = self.events = 0

    def feed(self, chunk: bytes) -> Iterator[HttpResponse]:
        for raw in self.lines.feed(chunk):
            line = raw.decode("utf-8", errors="replace")
            if self.first:
                self.first = False
                line = line.removeprefix("\ufeff")
            if not line:
                event, self.event = self.event, ""
                self.size = self.count = 0
                if self.data:
                    self.events += 1
                    if self.events > MAX_EVENTS:
                        raise ResponseLimitError("Too many SSE events.")
                    body = "\n".join(self.data)
                    self.data.clear()
                    yield HttpResponse(
                        body=body,
                        event=event or "message",
                        last_event_id=self.last_event_id,
                        retry=self.retry,
                    )
                continue

            self.size += len(raw) + 1
            self.count += 1
            if self.size > MAX_EVENT_BYTES or self.count > MAX_EVENT_LINES:
                raise ResponseLimitError("SSE event is too large.")
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "data":
                self.data.append(value)
            elif field == "event":
                self.event = value
            elif field == "id" and "\0" not in value:
                self.last_event_id = value
            elif field == "retry" and value.isascii() and value.isdigit():
                digits = value.lstrip("0") or "0"
                if len(digits) > 19:
                    raise ResponseLimitError("SSE retry interval is too large.")
                self.retry = int(digits)


class EventStream:
    """Keep a JSON response distinct from an unnamed SSE message."""

    def __init__(self, response: httpx2.Response) -> None:
        self._response = response
        self._json = is_json(response, streaming=True)
        self._body = ResponseBody(response)
        self._events = _SseEvents()
        # With a close-delimited HTTP/1.x body, a dropped connection looks
        # exactly like a normal end of the response.
        self._framed = (
            not response.http_version.startswith("HTTP/1.")
            or "content-length" in response.headers
            or response.headers.get("transfer-encoding", "").lower().strip() == "chunked"
        )
        logging.getLogger(__name__).debug(
            "stream status=%s encoding=%s type=%s transfer=%s via=%s", response.status_code,
            response.headers.get("content-encoding"), response.headers.get("content-type"),
            response.headers.get("transfer-encoding"), response.headers.get("via"),
        )

    def _message(self, message: HttpResponse) -> HttpResponse:
        message.framed = self._framed
        message.received_ns = self._body.received_ns
        message._request = self._response.request
        message.status_code = self._response.status_code
        message.headers = dict(self._response.headers)
        return message

    def _finish(self) -> None:
        # EOF cannot replace the blank line that commits an SSE event.
        # Report unfinished data even if the HTTP body ended cleanly.
        if self._events.data or self._events.lines.pending.startswith(b"data:"):
            raise StreamError("Truncated SSE event.")

    def __iter__(self) -> Iterator[HttpResponse]:
        with closing(self._body.chunks()) as chunks:
            if self._json:
                data = bytearray()
                for chunk in chunks:
                    data.extend(chunk)
                yield self._message(HttpResponse(body=data.decode("utf-8-sig")))
                return
            for chunk in chunks:
                for event in self._events.feed(chunk):
                    yield self._message(event)
            self._finish()

    async def __aiter__(self) -> AsyncGenerator[HttpResponse, None]:
        async with aclosing(self._body.async_chunks()) as chunks:
            if self._json:
                data = bytearray()
                async for chunk in chunks:
                    data.extend(chunk)
                yield self._message(HttpResponse(body=data.decode("utf-8-sig")))
                return
            count = 0
            async for chunk in chunks:
                for event in self._events.feed(chunk):
                    yield self._message(event)
                    count += 1
                    # A buffered read can supply hundreds of events without
                    # suspending. Give writers and cancellation a turn every
                    # 16 events without delaying delivery of the first one.
                    if count % 16 == 0:
                        await asyncio.sleep(0)
            self._finish()
