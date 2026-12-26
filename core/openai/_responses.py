"""Correlate Responses API events without treating a delta as a finished item."""

from base64 import b64decode
from unicodedata import normalize
from typing import Any

from ..common._json import JsonBudget
from ..common._models import construct_model
from . import types
from ..common.types import StreamInterruptedError
from .types import StreamError

MAX_OUTPUT_ITEMS = 4096
_Data = dict[str, Any]
_TERMINAL = {"completed", "incomplete", "failed", "cancelled"}
_LIFECYCLE = _TERMINAL | {"created", "queued", "in_progress", "done"}
_TEXT = {
    "output_text": ("content", "output_text", "text"),
    "refusal": ("content", "refusal", "refusal"),
    "reasoning_text": ("content", "reasoning_text", "text"),
    "reasoning_summary_text": ("summary", "summary_text", "text"),
}
_PAYLOAD = {
    "function_call_arguments": ("function_call", "arguments"),
    "custom_tool_call_input": ("custom_tool_call", "input"),
    "mcp_call_arguments": ("mcp_call", "arguments"),
    "code_interpreter_call_code": ("code_interpreter_call", "code"),
}
_IDENTITY = ("type", "id", "call_id", "name", "namespace", "role", "phase", "caller")
_HOSTED = {
    "web_search_call", "file_search_call", "mcp_call", "mcp_list_tools",
    "image_generation_call", "code_interpreter_call", "compaction",
}


def _index(data: _Data, field: str) -> int:
    # sub2api's apicompat.ResponsesStreamEvent uses Go omitempty on these
    # integer fields but always sends sequence_number. Null is not omission.
    if field not in data and "sequence_number" in data and field in (
        "output_index", "content_index", "summary_index", "annotation_index"
    ):
        return 0
    index = data.get(field)
    if type(index) is not int or index < 0:
        raise StreamError(f"Missing or invalid Responses {field}.")
    return index


def _string(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise StreamError(f"Expected a string for Responses {field}.")
    return value


class _Text:
    """An initial value and deltas are incremental. A done value is a snapshot."""

    def __init__(self, initial: str = "", *, normalize_text: bool = False) -> None:
        self.normalize_text = normalize_text
        self.pieces = [initial] if initial else []
        self.done = False

    def add(self, value: Any) -> None:
        if self.done:
            raise StreamError("Received a delta after the field was done.")
        self.pieces.append(_string(value, "delta"))

    def check(self, value: Any) -> None:
        value = _string(value, "snapshot")
        if self.pieces and value != (streamed := "".join(self.pieces)):
            if not self.normalize_text or (
                normalize("NFC", value.replace("\r\n", "\n").rstrip("\n"))
                != normalize("NFC", streamed.replace("\r\n", "\n").rstrip("\n"))
            ):
                raise StreamError("Responses snapshot disagrees with streamed text.")
        self.pieces = [value]

    def close(self, data: _Data, key: str, *, optional: bool = False) -> None:
        if self.done:
            raise StreamError("Duplicate Responses field completion.")
        # new-api's legacy Chat bridge omits text/arguments on .done. It
        # supplies the actual payload in the subsequent output_item.done.
        if key in data:
            self.check(data[key])
        elif not optional:
            raise StreamError(f"Missing Responses {key}.")
        self.done = True


class _Part:
    def __init__(self, part: _Data, *, gateway: bool = False) -> None:
        self.data = part
        self.key = "refusal" if part["type"] == "refusal" else "text"
        self.text = _Text(part.get(self.key) or "", normalize_text=gateway)
        self.annotations = dict(enumerate(part.get("annotations") or ()))
        self.logprobs = list(part.get("logprobs") or ())
        self.done = False

    def check(self, part: _Data) -> None:
        if self.data["type"] != part["type"]:
            raise StreamError("Responses content part type changed.")
        if self.key in part or self.text.pieces:
            self.text.check(part.get(self.key))
        for index, annotation in enumerate(part.get("annotations") or ()):
            if self.annotations.setdefault(index, annotation) != annotation:
                raise StreamError("Responses annotation changed.")
        self.check_logprobs(part)
        self.data = self.data | part

    def check_logprobs(self, data: _Data) -> None:
        if values := data.get("logprobs"):
            if self.logprobs and self.logprobs != values:
                raise StreamError("Responses logprobs disagree with the stream.")
            self.logprobs = values

    def snapshot(self) -> _Data:
        result = self.data.copy()
        if self.text.pieces:
            result[self.key] = "".join(self.text.pieces)
        if self.logprobs:
            result["logprobs"] = self.logprobs
        if self.annotations:
            if max(self.annotations) != len(self.annotations) - 1:
                raise StreamError("Missing Responses annotation.")
            result["annotations"] = [self.annotations[i] for i in range(len(self.annotations))]
        return result


class _Item:
    def __init__(self, item: _Data, *, gateway: bool = False) -> None:
        self.gateway = gateway
        self.data = item
        self.done = False
        self.parts: dict[tuple[str, int], _Part] = {}
        self.payloads: dict[str, _Text] = {}
        self.commands: dict[int, _Text] = {}
        self.shell_output: dict[int, dict[str, _Text]] = {}
        self.hosted_status: str | None = None
        for field in ("content", "summary"):
            for index, part in enumerate(item.get(field) or ()):
                self.parts[field, index] = _Part(part, gateway=self.gateway)

    def identify(self, fields: _Data) -> None:
        for key in _IDENTITY:
            if (value := fields.get(key)) is not None:
                if self.data.get(key) is not None and self.data[key] != value:
                    raise StreamError(f"Responses item {key} changed.")
                self.data[key] = value

    def expect(self, kind: str) -> None:
        if self.data["type"] != kind:
            raise StreamError(f"Expected a Responses {kind} item.")

    def part_event(self, field: str, action: str, data: _Data) -> None:
        part = data.get("part")
        if not isinstance(part, dict) or not part.get("type"):
            raise StreamError("Missing Responses content part.")
        key = (field, _index(data, field + "_index"))
        self.expect("reasoning" if field == "summary" or part["type"] == "reasoning_text" else "message")
        if action == "added":
            if key in self.parts:
                raise StreamError("Duplicate Responses content part.")
            self.parts[key] = _Part(part, gateway=self.gateway)
        else:
            current = self.parts.get(key)
            if current is None and self.gateway:
                self.parts[key] = current = _Part(part, gateway=True)
            if current is None or current.done:
                raise StreamError("Unexpected Responses content part completion.")
            current.check(part)
            current.done = True

    def text_event(self, kind: str, action: str, data: _Data) -> None:
        field, part_type, name = _TEXT[kind]
        self.expect("message" if part_type in ("output_text", "refusal") else "reasoning")
        key = (field, _index(data, field + "_index"))
        part = self.parts.get(key)
        if action == "annotation" and data.get("annotation") is None:
            # The API permits an absent annotation. Keep the event and its
            # index, but only an actual object can populate the output.
            _index(data, "annotation_index")
            return
        if part is None:
            # new-api sends output_text straight after the message was added.
            # sub2api likewise streams summaries without a part-added event.
            if not self.gateway and kind not in ("output_text", "reasoning_summary_text"):
                raise StreamError("Missing Responses content part.")
            self.parts[key] = part = _Part({"type": part_type}, gateway=self.gateway)
        if part.data["type"] != part_type:
            raise StreamError("Responses delta targets a different part type.")
        if action == "annotation":
            # sub2api can deliver search citations after the text/item is done.
            index = _index(data, "annotation_index")
            if index in part.annotations or not isinstance(data.get("annotation"), dict):
                raise StreamError("Duplicate or invalid Responses annotation.")
            part.annotations[index] = data["annotation"]
        elif part.done:
            raise StreamError("Received text after the content part was done.")
        elif action == "delta":
            part.text.add(data.get("delta"))
            part.logprobs.extend(data.get("logprobs") or ())
        else:
            if kind == "reasoning_summary_text" and data.get("part") is not None:
                # new-api's unnumbered bridge uses part.text on this event.
                part.check(data["part"])
            part.text.close(data, name, optional=kind in ("output_text", "reasoning_summary_text"))
            part.check_logprobs(data)

    def payload_event(self, kind: str, action: str, data: _Data) -> None:
        item_type, key = _PAYLOAD[kind]
        self.expect(item_type)
        if key not in self.payloads:
            initial = self.data.get(key)
            self.payloads[key] = _Text("" if initial is None else _string(initial, key))
        text = self.payloads[key]
        if action == "delta":
            text.add(data.get("delta"))
        else:
            text.close(data, key, optional=kind == "function_call_arguments")

    def shell_event(self, kind: str, action: str, data: _Data) -> None:
        index = _index(data, "command_index")
        if kind == "shell_call_command":
            self.expect("shell_call")
            if action == "added":
                if index in self.commands:
                    raise StreamError("Duplicate Responses shell command.")
                self.commands[index] = _Text(_string(data.get("command"), "command"))
            elif index not in self.commands:
                raise StreamError("Missing Responses shell command.")
            elif action == "delta":
                self.commands[index].add(data.get("delta"))
            else:
                self.commands[index].close(data, "command")
            return
        self.expect("shell_call_output")
        streams = self.shell_output.setdefault(index, {"stdout": _Text(), "stderr": _Text()})
        if action == "delta":
            delta = data.get("delta")
            if not isinstance(delta, dict):
                raise StreamError("Expected a shell output delta.")
            for name, stream in streams.items():
                if delta.get(name) is not None:
                    stream.add(delta[name])
        else:
            output = data.get("output")
            if not isinstance(output, list) or not all(isinstance(row, dict) for row in output):
                raise StreamError("Expected a shell output array.")
            for name, stream in streams.items():
                value = "".join(_string(row.get(name), name) for row in output)
                stream.close({name: value}, name)

    def _check_shell(self, item: _Data) -> None:
        if self.commands:
            action = item.get("action")
            commands = action.get("commands") if isinstance(action, dict) else None
            for index, command in self.commands.items():
                if not isinstance(commands, list) or index >= len(commands):
                    raise StreamError("Missing shell command in item snapshot.")
                command.check(commands[index])
        if self.shell_output:
            rows = item.get("output")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise StreamError("Missing shell output in item snapshot.")
            for name in ("stdout", "stderr"):
                streamed = "".join(
                    "".join(streams[name].pieces) for _, streams in sorted(self.shell_output.items())
                )
                if streamed != "".join(_string(row.get(name), name) for row in rows):
                    raise StreamError("Shell output snapshot disagrees with the stream.")

    def snapshot(self, item: _Data | None = None) -> _Data:
        """Check an authoritative item, or expose partial content on interruption."""
        if item is not None:
            self.identify(item)
            # Only stable identity survives an added snapshot. In particular
            # encrypted_content on a reasoning item can still be partial.
            if self.done:
                for key in ("arguments", "input", "code", "encrypted_content"):
                    if key in item and self.data.get(key) is not None and item[key] != self.data[key]:
                        raise StreamError(f"Completed Responses {key} changed.")
                item = self.data | item
            else:
                item = {k: self.data[k] for k in _IDENTITY if k in self.data} | item
            self._check_shell(item)
            if self.hosted_status and item.get("status", self.hosted_status) != self.hosted_status:
                raise StreamError("Responses hosted tool status changed.")
            # Some items first expose their content in output_item.done.
            # Keep these parts for later citations and the terminal comparison.
            for field in ("content", "summary"):
                for index, part in enumerate(item.get(field) or ()):
                    if (field, index) not in self.parts:
                        self.parts[field, index] = _Part(part, gateway=self.gateway)
            for field, text in self.payloads.items():
                text.check(item.get(field))
            self.data = item
        result = self.data.copy()
        for key, text in self.payloads.items():
            if text.pieces:
                result[key] = "".join(text.pieces)
        for field in ("content", "summary"):
            if result.get(field) is not None:
                result[field] = list(result[field])
        for (field, index), part in sorted(self.parts.items()):
            parts = result.get(field)
            if not parts and field == "summary" and part.text.done and not part.text.pieces:
                # sub2api emits summary_text.done even for encrypted-only
                # reasoning. It emits no summary part in that case.
                continue
            if parts is None:
                result[field] = parts = []
            if index < len(parts):
                if item is not None:
                    part.check(parts[index])
                parts[index] = part.snapshot()
            elif index == len(parts) and item is None:
                parts.append(part.snapshot())
            else:
                raise StreamError("Missing Responses part in item snapshot.")
        return result


class ResponseState:
    def __init__(self, strict: bool, *, gateway: bool = False) -> None:
        self.gateway = gateway
        self.budget = JsonBudget()
        self.strict = strict
        self.sequence: int | None = None
        self.response_id: str | None = None
        self.phase: str | None = None
        self.identity: _Data = {}
        self.items: dict[int, _Item] = {}
        self.ids: dict[str, int] = {}
        self.calls: dict[str, int] = {}
        self.audio = bytearray()
        self.transcript = _Text()
        self.audio_done = False
        self.final: types.Response | None = None

    def _bind(self, index: int, item: _Item) -> None:
        if len(self.items) > MAX_OUTPUT_ITEMS:
            raise types.ResponseLimitError("Too many Responses output items.")
        for field, positions in (("id", self.ids), ("call_id", self.calls)):
            if field == "call_id" and item.data["type"] not in types._TOOL_CALLS:
                continue  # A shell call and its output can share a call_id.
            value = item.data.get(field)
            if value is not None and (
                not isinstance(value, str) or not value or positions.setdefault(value, index) != index
            ):
                raise StreamError(f"Invalid or reused Responses {field}.")

    def _item_event(self, kind: str, action: str, data: _Data) -> None:
        index = _index(data, "output_index")
        current = self.items.get(index)
        if kind == "output_item":
            item = data.get("item")
            if action == "added":
                if item is None:
                    return  # openai-python supports empty placeholders and sparse indices.
                if current is not None:
                    raise StreamError("Duplicate Responses output index.")
                self.items[index] = current = _Item(item, gateway=self.gateway)
            else:
                if item is None or current is not None and current.done:
                    raise StreamError("Invalid Responses output_item.done.")
                if current is None:
                    self.items[index] = current = _Item(item, gateway=self.gateway)
                current.data = current.snapshot(item)
                current.done = True
        if current is None and self.gateway:
            if kind in _TEXT or kind in ("content_part", "reasoning_summary_part"):
                inferred = {"type": "reasoning"} if kind.startswith("reasoning") else {"type": "message", "role": "assistant"}
            elif kind in _PAYLOAD:
                inferred = {"type": _PAYLOAD[kind][0]}
            else:
                raise StreamError(f"Unknown Responses output index {index}.")
            self.items[index] = current = _Item(inferred, gateway=True)
        if current is None:
            raise StreamError(f"Unknown Responses output index {index}.")
        current.identify({"id": data.get("item_id"), "call_id": data.get("call_id"),
                          "name": data.get("name")})
        self._bind(index, current)
        if kind == "output_item":
            return
        if (current.done or current.hosted_status) and action != "annotation":
            raise StreamError("Received an event for a finished Responses item.")
        if kind in _TEXT:
            current.text_event(kind, action, data)
        elif kind in _PAYLOAD:
            current.payload_event(kind, action, data)
        elif kind in ("content_part", "reasoning_summary_part"):
            current.part_event("content" if kind == "content_part" else "summary", action, data)
        elif kind in ("shell_call_command", "shell_call_output_content"):
            current.shell_event(kind, action, data)
        elif kind in _HOSTED:
            current.expect(kind)
            if action in ("completed", "failed"):
                current.hosted_status = action

    def _audio(self, kind: str, action: str, data: _Data) -> None:
        if kind == "audio":
            if self.audio_done:
                raise StreamError("Responses audio already ended.")
            if action == "delta":
                self.audio.extend(b64decode(_string(data.get("delta"), "audio"), validate=True))
            else:
                self.audio_done = True
        elif action == "delta":
            self.transcript.add(data.get("delta"))
        elif self.transcript.done:
            raise StreamError("Duplicate Responses transcript completion.")
        else:
            self.transcript.done = True

    def _output(self, response: _Data, status: str) -> None:
        output = response.get("output")
        terminal = status in _TERMINAL
        if output is None or self.gateway and terminal and output == [] and self.items:
            if terminal:
                # A missing array can fall back to item snapshots. Only
                # output_item.done certifies an item in a successful response.
                if status == "completed" and any(not it.done for it in self.items.values()):
                    raise StreamError("Unfinished Responses output item.")
                response["output"] = [it.snapshot() for _, it in sorted(self.items.items())]
            return
        if not isinstance(output, list):
            raise StreamError("Expected a Responses output array.")
        if len(output) > MAX_OUTPUT_ITEMS:
            raise types.ResponseLimitError("Too many Responses output items.")

        # A lifecycle array can be dense even if placeholders left gaps.
        # An explicit terminal array is authoritative. Never append a second
        # copy of a tool call or silently forget an unfinished real item.
        indices = sorted(self.items) if terminal and len(output) == len(self.items) else range(len(output))
        pending = {i for i, item in self.items.items() if not item.done} if status == "completed" else set()
        last = -1
        assembled = []
        for position, item in zip(indices, output):
            types.ResponseOutputItem.model_validate(item, strict=True)
            index = self.ids.get(item.get("id"), position)
            if index <= last:
                raise StreamError("Reordered or duplicate Responses output item.")
            last = index
            pending.discard(index)
            current = self.items.get(index)
            if current is None:
                self.items[index] = current = _Item(item, gateway=self.gateway)
            else:
                current.identify(item)
            self._bind(index, current)
            if terminal:
                assembled.append(current.snapshot(item))
        if pending:
            raise StreamError("Final response omitted an unfinished output item.")
        if terminal:
            response["output"] = assembled

    @staticmethod
    def _check_completed(item: _Data) -> None:
        if item.get("status") in ("queued", "in_progress", "searching", "generating", "calling", "interpreting"):
            raise StreamError("Completed response contains an unfinished item.")
        if item["type"] in types._TOOL_CALLS:
            key = "arguments" if item["type"] == "function_call" else "input"
            if not item.get("name") or not item.get("call_id") or item.get(key) is None:
                raise StreamError("Incomplete Responses tool identity or payload.")

    def _lifecycle(self, name: str, data: _Data) -> None:
        raw = data.get("response")
        if not isinstance(raw, dict):
            raise StreamError("Missing Responses lifecycle response.")
        identity = raw.get("id")
        if identity or not self.gateway:
            if not isinstance(identity, str) or not identity:
                raise StreamError("Missing Responses lifecycle ID.")
            if self.response_id is not None and self.response_id != identity:
                raise StreamError("Responses lifecycle ID changed.")
            self.response_id = identity
        if raw.get("object", "response") != "response":
            raise StreamError("Unexpected Responses object.")
        status = raw.get("status")
        if name == "done":  # new-api also relays response.done. Require its status.
            if not isinstance(status, str) or status not in _TERMINAL:
                raise StreamError("response.done requires a terminal status.")
            name = status
        if name == "created":
            if self.phase is not None or self.items or status not in (None, "queued", "in_progress"):
                raise StreamError("Unexpected response.created.")
        elif status is not None and status != name:
            raise StreamError("Responses event and response status disagree.")
        if name == "queued" and (self.phase == "in_progress" or self.items):
            raise StreamError("Response returned to queued after starting.")
        if raw.get("error") is not None and name != "failed":
            raise StreamError("Unexpected error in a non-failed response.")
        self.phase = status or name
        for key in ("object", "model", "created_at"):
            if raw.get(key) is not None and self.identity.setdefault(key, raw[key]) != raw[key]:
                raise StreamError(f"Responses {key} changed.")
        normalized = self.identity | raw
        self._output(normalized, name)
        if name in _TERMINAL:
            normalized["status"] = name
            if data.get("usage") is not None and normalized.get("usage") is None:
                normalized["usage"] = data["usage"]
            if name == "completed":
                for item in normalized["output"]:
                    self._check_completed(item)
                if self.audio and not self.audio_done or self.transcript.pieces and not self.transcript.done:
                    raise StreamError("Unfinished Responses audio or transcript.")
            self.final = (types.Response.model_validate(normalized, strict=True)
                          if self.strict else construct_model(types.Response, normalized))
            if name != "completed":
                for item in self.final.output:
                    item._partial = True
            if self.audio or self.audio_done:
                self.final._audio_bytes = bytes(self.audio)
            if self.transcript.pieces or self.transcript.done:
                self.final._audio_transcript = "".join(self.transcript.pieces)
        if not self.strict:
            # Keep the raw lifecycle event separate from the final result,
            # including missing versus explicitly null output.
            data["response"] = construct_model(types.Response, raw)

    def add(self, data: _Data) -> types.ResponseStreamEvent:
        if self.final is not None:
            raise StreamError("Received an event after the terminal response.")
        name = _string(data.get("type"), "event type")
        if not name:
            raise StreamError("Missing Responses event type.")
        if self.gateway:
            if name.startswith("response.output_item.") and isinstance(data.get("item"), dict):
                item = data["item"]
                if item.get("type") == "message":
                    item.setdefault("role", "assistant")
            if name in ("response.done", "response.completed") and isinstance(data.get("response"), dict):
                status = data["response"].get("status")
                if status in ("incomplete", "failed", "cancelled") or name == "response.done" and not status:
                    data["type"] = name = "response." + (status or "completed")
            if name == "response.canceled":
                data["type"] = name = "response.cancelled"
            if name in ("response.failed", "response.incomplete") and data.get("response") is None:
                data["response"] = {key: value for key, value in data.items() if key != "type"}
            if name.startswith("response.") and name[9:] not in _LIFECYCLE:
                data.setdefault("output_index", self.ids.get(data.get("item_id"), 0))
                if name.startswith(("response.output_text.", "response.refusal.", "response.content_part.", "response.reasoning_text.")):
                    data.setdefault("content_index", 0)
                if name.startswith("response.reasoning_summary"):
                    data.setdefault("summary_index", 0)
        if data.get("sequence_number") is not None:
            sequence = _index(data, "sequence_number")
            if not self.gateway and self.sequence is not None and sequence <= self.sequence:
                raise StreamError("Responses sequence_number did not advance.")
            self.sequence = sequence
        if "response_id" in data:
            identity = _string(data["response_id"], "response_id")
            if not identity or self.response_id not in (None, identity):
                raise StreamError("Responses event ID changed.")
            self.response_id = identity

        key = name.removeprefix("response.")
        if name.startswith("response.") and key in _LIFECYCLE:
            self._lifecycle(key, data)
        event = types.ResponseStreamEvent.model_validate(data, strict=True)
        if key == "output_item.added" and event.item is not None:
            event.item._partial = True
        if event.response is not None and self.phase != "completed":
            for item in event.response.output or ():
                item._partial = True
        if name.startswith("response.") and key not in _LIFECYCLE:
            kind, _, action = key.rpartition(".")
            if kind in ("audio", "audio.transcript") and action in ("delta", "done"):
                self._audio(kind, action, data)
            elif key == "output_text.annotation.added":
                self._item_event("output_text", "annotation", data)
            elif (
                kind in ("output_item", "content_part", "reasoning_summary_part") and action in ("added", "done")
                or (kind in _TEXT or kind in _PAYLOAD) and action in ("delta", "done")
                or kind == "shell_call_command" and action in ("added", "delta", "done")
                or kind == "shell_call_output_content" and action in ("delta", "done")
                or kind in _HOSTED
            ):
                self._item_event(kind, action, data)
        # Pydantic preserves nested references in extension dictionaries.
        # Do not let edits to an emitted event change a later snapshot.
        if event.response or event.item or event.part or event.annotation or event.logprobs:
            return event.model_copy(deep=True)
        return event

    def finish(self, done: bool) -> types.Response:
        if self.final is None:
            boundary = "[DONE]" if done else "EOF"
            raise StreamInterruptedError(f"Received {boundary} before a terminal Responses event.")
        return self.final
