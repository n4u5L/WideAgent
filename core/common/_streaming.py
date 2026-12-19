"""Decode server-sent events without splitting UTF-8 or JSON across chunks."""

from collections.abc import AsyncIterator, Iterator

import httpx2

from .types import HttpResponse


class _SseLines:
    """Split on CR, LF and CRLF without splitting Unicode separators in JSON."""

    def __init__(self) -> None:
        self.pending = bytearray()
        self.after_cr = False

    def feed(self, chunk: bytes) -> Iterator[str]:
        if not chunk:
            return
        if self.after_cr:
            # The previous chunk's CR already ended the line.
            chunk = chunk.removeprefix(b"\n")
        self.after_cr = chunk.endswith(b"\r")
        for part in chunk.splitlines(keepends=True):
            self.pending.extend(part.rstrip(b"\r\n"))
            if part.endswith((b"\r", b"\n")):
                yield self.pending.decode("utf-8", errors="replace")
                self.pending.clear()


class _SseEvents:
    """Only a blank line dispatches data. EOF discards an unfinished event."""

    def __init__(self) -> None:
        self.lines = _SseLines()
        self.first = True
        self.data: list[str] = []

    def feed(self, chunk: bytes) -> Iterator[str]:
        for line in self.lines.feed(chunk):
            if self.first:
                self.first = False
                line = line.removeprefix("\ufeff")
            if not line:
                if self.data:
                    body = "\n".join(self.data)
                    self.data.clear()
                    yield body
            elif line == "data" or line.startswith("data:"):
                self.data.append(line.partition(":")[2].removeprefix(" "))


class EventStream:
    """Expose complete event payloads, or one ordinary JSON response."""

    def __init__(self, response: httpx2.Response) -> None:
        self._response = response
        self._headers = dict(response.headers)
        content_type = response.headers.get("content-type", "")
        media_type = content_type.partition(";")[0].strip().lower()
        self._json = media_type == "application/json" or media_type.endswith("+json")

    def _message(self, body: str) -> HttpResponse:
        response = HttpResponse(headers=self._headers, body=body)
        response._stream_request = self._response.request
        return response

    def __iter__(self) -> Iterator[HttpResponse]:
        if self._json:
            yield self._message(self._response.read().decode("utf-8-sig"))
            return
        events = _SseEvents()
        for chunk in self._response.iter_bytes():
            for body in events.feed(chunk):
                yield self._message(body)

    async def __aiter__(self) -> AsyncIterator[HttpResponse]:
        if self._json:
            yield self._message((await self._response.aread()).decode("utf-8-sig"))
            return
        events = _SseEvents()
        async for chunk in self._response.aiter_bytes():
            for body in events.feed(chunk):
                yield self._message(body)
