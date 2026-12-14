"""Decode server-sent events without splitting UTF-8 or JSON across chunks."""

import json
from collections.abc import AsyncGenerator, AsyncIterable, Iterable, Iterator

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

    def finish(self) -> Iterator[str]:
        if self.pending:
            yield self.pending.decode("utf-8", errors="replace")
            self.pending.clear()


def _iter_sse_lines(chunks: Iterable[bytes]) -> Iterator[str]:
    lines = _SseLines()
    for chunk in chunks:
        yield from lines.feed(chunk)
    yield from lines.finish()


async def _aiter_sse_lines(chunks: AsyncIterable[bytes]) -> AsyncGenerator[str, None]:
    lines = _SseLines()
    async for chunk in chunks:
        for line in lines.feed(chunk):
            yield line
    for line in lines.finish():
        yield line


class _RawJsonLineBuffer:
    """Collect multiline JSON errors that arrive without SSE framing."""

    def __init__(self) -> None:
        self._lines: list[str] = []
        self._depth = 0
        self._quoted = False
        self._escaped = False

    def add_line(self, line: str) -> str | None:
        if not self._lines and not line.lstrip().startswith(("{", "[")):
            return None
        self._lines.append(line)
        for char in line:
            if self._escaped:
                self._escaped = False
            elif self._quoted and char == "\\":
                self._escaped = True
            elif char == '"':
                self._quoted = not self._quoted
            elif not self._quoted:
                if char in "{[":
                    self._depth += 1
                elif char in "}]":
                    self._depth -= 1
        return self.flush() if self._depth == 0 else None

    def flush(self) -> str:
        text = "".join(self._lines)
        self._lines.clear()
        self._depth = 0
        self._quoted = self._escaped = False
        return text


class _SseEvents:
    """Decode SSE messages and unframed JSON errors."""

    def __init__(self) -> None:
        self.data: list[str] = []
        self.raw = _RawJsonLineBuffer()

    def add_line(self, line: str) -> str | None:
        if not line:
            if self.data:
                event = "\n".join(self.data)
                self.data.clear()
                return event
        elif line == "data" or line.startswith("data:"):
            self.data.append(line.partition(":")[2].removeprefix(" "))
        else:
            return self.raw.add_line(line)
        return None

    def finish(self) -> Iterator[str]:
        remaining = self.raw.flush()
        if remaining:
            yield remaining
        if self.data:
            yield "\n".join(self.data)


class EventStream:
    """Read data frames, ending on an optional [DONE] sentinel."""

    def __init__(self, response: httpx2.Response, error_prefix: str) -> None:
        self._response = response
        self._headers = dict(response.headers)
        self._error_prefix = error_prefix
        self._events = _SseEvents()

    def _decode(self, body: str) -> HttpResponse:
        # An API can report an error after sending HTTP 200.
        data = json.loads(body)
        if isinstance(data, dict) and data.get("error") is not None:
            raise httpx2.RequestError(
                f"{self._error_prefix}: {data['error']}", request=self._response.request
            )
        return HttpResponse(headers=self._headers, body=body)

    def __iter__(self) -> Iterator[HttpResponse]:
        for line in _iter_sse_lines(self._response.iter_bytes()):
            body = self._events.add_line(line)
            if body:
                if body.strip() == "[DONE]":
                    return
                yield self._decode(body)
        for body in self._events.finish():
            if body and body.strip() != "[DONE]":
                yield self._decode(body)

    async def __aiter__(self) -> AsyncGenerator[HttpResponse, None]:
        async for line in _aiter_sse_lines(self._response.aiter_bytes()):
            body = self._events.add_line(line)
            if body:
                if body.strip() == "[DONE]":
                    return
                yield self._decode(body)
        for body in self._events.finish():
            if body and body.strip() != "[DONE]":
                yield self._decode(body)
