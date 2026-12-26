"""Accumulate Chat Completions deltas by choice and tool-call index."""

from base64 import b64decode, b64encode
from copy import deepcopy
from typing import Any

from ..common._json import JsonBudget
from . import types
from ..common.types import StreamInterruptedError
from .types import StreamError

MAX_CHOICES = 1024
_Fields = dict[str, Any]


def _constant(target: _Fields, name: str, value: Any) -> None:
    if value is not None:
        if name in target and target[name] != value:
            raise StreamError(f"Conflicting Chat {name}.")
        target[name] = value


def _append_call(target: _Fields, delta: _Fields, field: str) -> None:
    # Name and ID can be repeated by a relay. Only the payload is incremental.
    if (name := delta.get("name")) not in (None, ""):
        if not isinstance(name, str):
            raise StreamError("Invalid Chat tool name.")
        _constant(target, "name", name)
    if (piece := delta.get(field)) is not None:
        if not isinstance(piece, str):
            raise StreamError(f"Invalid Chat tool {field}.")
        target.setdefault(field, []).append(piece)


def _finish_call(call: _Fields, field: str, complete: bool) -> None:
    if field in call:
        call[field] = "".join(call[field])
    if complete and (not call.get("name") or field not in call):
        raise StreamError("Chat tool call ended without a name or payload.")


class _Choice:
    def __init__(self) -> None:
        self.reason: str | None = None
        self.message: _Fields = {}
        self.calls: dict[int, _Fields] = {}
        self.logprobs: _Fields = {}

    def add(self, choice: _Fields) -> None:
        delta = choice["delta"]
        reason = choice.get("finish_reason")
        # The last audio chunk carries only the expiry, even after finish.
        if self.reason is not None and not (
                reason is None and set(delta) == {"audio"}
                and isinstance(delta["audio"], dict) and set(delta["audio"]) == {"expires_at"}
                and "audio" in self.message and "expires_at" not in self.message["audio"]
                and not choice.get("logprobs")
        ):
            raise StreamError("Received a delta for a finished Chat choice.")
        if reason is not None:
            if not reason.strip():
                raise StreamError("Empty Chat finish_reason.")
            self.reason = reason

        message = self.message
        _constant(message, "role", delta.get("role"))
        for field in ("content", "refusal", "reasoning_content", "reasoning"):
            if field in delta:
                parts = message.setdefault(field, [])
                if delta[field] is not None:
                    parts.append(delta[field])
        if delta.get("annotations") is not None:
            message.setdefault("annotations", []).extend(deepcopy(delta["annotations"]))
        for key, values in (choice.get("logprobs") or {}).items():
            if key in ("content", "refusal") and values is not None:
                if not isinstance(values, list):
                    raise StreamError("Expected Chat token logprobs.")
                self.logprobs.setdefault(key, []).extend(deepcopy(values))

        if (audio := delta.get("audio")) is not None:
            dest = message.setdefault("audio", {})
            if audio.get("id") is not None and not isinstance(audio["id"], str):
                raise StreamError("Invalid Chat audio ID.")
            if audio.get("expires_at") is not None and type(audio["expires_at"]) is not int:
                raise StreamError("Invalid Chat audio expiry.")
            _constant(dest, "id", audio.get("id"))
            _constant(dest, "expires_at", audio.get("expires_at"))
            if (text := audio.get("transcript")) is not None:
                if not isinstance(text, str):
                    raise StreamError("Invalid Chat audio transcript.")
                dest.setdefault("transcript", []).append(text)
            if (data := audio.get("data")) is not None:
                if not isinstance(data, str):
                    raise StreamError("Invalid Chat audio data.")
                dest.setdefault("data", bytearray()).extend(b64decode(data, validate=True))

        if (legacy := delta.get("function_call")) is not None:
            _append_call(message.setdefault("function_call", {}), legacy, "arguments")
        seen = set()
        for part in delta.get("tool_calls") or ():
            index = part.get("index")
            if index is None or index < 0 or index in seen:
                raise StreamError("Missing, invalid or duplicate Chat tool index.")
            seen.add(index)
            call = self.calls.setdefault(index, {})
            _constant(call, "id", part.get("id"))
            _constant(call, "type", part.get("type"))
            for kind, field in (("function", "arguments"), ("custom", "input")):
                if (fragment := part.get(kind)) is not None:
                    _append_call(call.setdefault(kind, {}), fragment, field)
            if "function" in call and "custom" in call:
                raise StreamError("Chat tool kind changed.")

    def finish(self, index: int) -> _Fields:
        if not self.reason:
            raise StreamInterruptedError(f"Chat choice {index} has no finish_reason.")
        message = self.message
        if not message.get("role"):
            raise StreamError("Missing Chat message role.")
        for key in ("content", "refusal", "reasoning_content", "reasoning"):
            if key in message:
                message[key] = "".join(message[key]) if message[key] else None
        if (audio := message.get("audio")) is not None:
            if "transcript" in audio:
                audio["transcript"] = "".join(audio["transcript"])
            if "data" in audio:
                audio["data"] = b64encode(audio["data"]).decode("ascii")

        complete = self.reason not in ("length", "content_filter")
        if "function_call" in message:
            _finish_call(message["function_call"], "arguments", complete)
        if self.reason == "function_call" and "function_call" not in message:
            raise StreamError("Missing Chat function_call.")
        if self.reason == "tool_calls" and not self.calls:
            raise StreamError("Missing Chat tool_calls.")
        if self.calls:
            calls = []
            ids = set()
            for i, key in enumerate(sorted(self.calls)):
                call = self.calls[key]
                if i != key or (call.get("id") and call["id"] in ids):
                    raise StreamError("Missing Chat tool index or duplicate tool ID.")
                ids.add(call.get("id"))
                kind = call.get("type")
                if complete and (not call.get("id") or kind not in ("function", "custom")):
                    raise StreamError("Missing or unsupported Chat tool identity.")
                for name, field in (("function", "arguments"), ("custom", "input")):
                    if name in call:
                        if kind is not None and kind != name:
                            raise StreamError("Conflicting Chat tool kind.")
                        _finish_call(call[name], field, complete)
                    elif complete and kind == name:
                        raise StreamError("Missing Chat tool payload.")
                calls.append(call)
            message["tool_calls"] = calls
        result = {"index": index, "message": message, "finish_reason": self.reason}
        if self.logprobs:
            result["logprobs"] = self.logprobs
        return result


class ChatState:
    def __init__(self, body: _Fields, *, gateway: bool = False) -> None:
        self.gateway = gateway
        self.budget = JsonBudget()
        self.n = body.get("n")
        if self.n is not None and (type(self.n) is not int or self.n <= 0):
            raise ValueError("Chat n must be a positive integer.")
        options = body.get("stream_options")
        self.include_usage = isinstance(options, dict) and options.get("include_usage") is True
        self.choices: dict[int, _Choice] = {}
        self.fields: _Fields = {}

    def add(self, data: _Fields) -> types.ChatCompletionChunk:
        if isinstance(data.get("choices"), list) and len(data["choices"]) > MAX_CHOICES:
            raise types.ResponseLimitError("Too many Chat choices.")
        if self.gateway:
            data["object"] = "chat.completion.chunk"
            for field in ("id", "model"):
                if not data.get(field):
                    data.pop(field, None)
            created = data.get("created")
            if isinstance(created, str) and created.isascii() and created.isdigit():
                data["created"] = int(created)
            elif isinstance(created, float) and created.is_integer():
                data["created"] = int(created)
            elif type(created) is not int:
                data.pop("created", None)
            if data.get("usage") is not None:
                data.setdefault("choices", [])
            for choice in data.get("choices") or ():
                if not isinstance(choice, dict):
                    raise StreamError("Invalid Chat choice.")
                choice.setdefault("index", 0)
                if choice.get("finish_reason") and choice.get("delta") is None:
                    choice["delta"] = {}
                delta = choice.get("delta")
                if isinstance(delta, dict):
                    for call in delta.get("tool_calls") or ():
                        if isinstance(call, dict):
                            call.setdefault("index", 0)
                            if call.get("function") is not None and not call.get("type"):
                                call["type"] = "function"
        chunk = types.ChatCompletionChunk.model_validate(data, strict=True)
        if not self.gateway and (not chunk.id or not chunk.model or chunk.created is None):
            raise StreamError("Missing Chat completion identity.")
        for key in ("id", "created", "model", "system_fingerprint", "service_tier"):
            if self.gateway and key in ("created", "system_fingerprint", "service_tier"):
                if data.get(key) is not None:
                    self.fields.setdefault(key, data[key])
            else:
                _constant(self.fields, key, data.get(key))
        for key in ("usage", "moderation"):
            if data.get(key) is not None:
                self.fields[key] = deepcopy(data[key])

        seen = set()
        for choice in data["choices"]:
            index = choice["index"]
            if index < 0 or index in seen or (self.n is not None and index >= self.n):
                raise StreamError("Invalid or duplicate Chat choice index.")
            seen.add(index)
            if index not in self.choices:
                if len(self.choices) >= MAX_CHOICES:
                    raise types.ResponseLimitError("Too many Chat choices.")
                self.choices[index] = _Choice()
            self.choices[index].add(choice)
        return chunk

    def finish(self, done: bool) -> types.ChatCompletion:
        if not done:
            raise StreamInterruptedError("Chat stream ended before [DONE].")
        choices = self.choices
        if not choices or max(choices) != len(choices) - 1 or (
            self.n is not None and len(choices) != self.n
        ):
            raise StreamError("Missing Chat choices.")
        if self.gateway:
            for choice in choices.values():
                choice.message.setdefault("role", "assistant")
        elif self.include_usage and "usage" not in self.fields:
            raise StreamError("Missing requested Chat usage.")
        return types.ChatCompletion.model_validate({
            **self.fields,
            "object": "chat.completion",
            "choices": [choices[i].finish(i) for i in range(len(choices))],
        }, strict=True)
