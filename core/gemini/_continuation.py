"""Follow Gemini continuation tokens and combine usage across requests."""

from typing import Any, TypeVar

import httpx2

from ..common._json import JsonBudget
from ..common.types import StreamInterruptedError
from . import types
from ._requests import snake_keys

_Model = TypeVar("_Model", bound=types._BaseModel)
MAX_CANDIDATES = 128
MAX_STREAM_RECONNECTS_WITHOUT_PROGRESS = 3
MAX_HOPS = 64
MAX_GENERATION_BYTES = 128 << 20
MAX_PARTS = 65536


def _index(candidate: types.Candidate) -> int:
    # Protobuf JSON may omit a zero scalar. Never use the position in a chunk.
    index = candidate.index if candidate.index is not None else 0
    if type(index) is not int or index < 0:
        raise types.StreamError("Invalid Gemini candidate index.")
    return index


def _shift_grounding(
    previous: types.Candidate, metadata: types.GroundingMetadata
) -> types.GroundingMetadata:
    """Map the new response's local source and part indices to the combined lists."""
    if not metadata.grounding_supports:
        return metadata

    prior = previous.grounding_metadata
    chunk_offset = len(prior.grounding_chunks or ()) if prior else 0
    part_offset = len(previous.content.parts or ()) if previous.content else 0
    if not chunk_offset and not part_offset:
        return metadata

    shifted: list[types.GroundingSupport] = []
    for support in metadata.grounding_supports:
        updates: dict[str, Any] = {}
        if chunk_offset and support.grounding_chunk_indices:
            updates["grounding_chunk_indices"] = [
                i + chunk_offset for i in support.grounding_chunk_indices
            ]
        if part_offset and support.segment is not None:
            # An omitted index refers to the first part of this response.
            index = (support.segment.part_index or 0) + part_offset
            updates["segment"] = support.segment.model_copy(
                update={"part_index": index}
            )
        shifted.append(support.model_copy(update=updates) if updates else support)
    return metadata.model_copy(update={"grounding_supports": shifted})


def _merge_metadata(
    previous: dict[str, Any], current: dict[str, Any], *, inplace: bool = False
) -> dict[str, Any]:
    """Merge the API dictionaries used for URL context and logprobs."""
    result = previous if inplace else previous.copy()
    for key, value in current.items():
        old = previous.get(key)
        if isinstance(old, list) and isinstance(value, list):
            if inplace:
                old.extend(value)
            else:
                result[key] = old + value
        elif isinstance(old, dict) and isinstance(value, dict):
            result[key] = _merge_metadata(old, value, inplace=inplace)
        elif key.endswith(("Sum", "_sum", "Count", "_count")) and (
            type(old) in (int, float) and type(value) in (int, float)
        ):
            result[key] = old + value
        elif value is not None or key not in previous:
            result[key] = value
    return result


def _merge_candidates(
    previous: list[types.Candidate], current: list[types.Candidate] | None
) -> list[types.Candidate]:
    if not current:
        # A blocked continuation can have prompt feedback but no final candidate.
        return [_merge_model(candidate, types.Candidate()) for candidate in previous]
    candidates = {_index(c): c for c in previous}
    for candidate in current:
        index = _index(candidate)
        if index in candidates:
            candidate = _merge_model(candidates[index], candidate)
        candidates[index] = candidate
    return [candidates[i] for i in sorted(candidates)]


def _modality_totals(
    items: list[types.ModalityTokenCount],
) -> list[types.ModalityTokenCount]:
    counts: dict[str | None, int] = {}
    for item in items:
        counts[item.modality] = counts.get(item.modality, 0) + (item.token_count or 0)
    return [
        types.ModalityTokenCount(modality=modality, token_count=count)
        for modality, count in counts.items()
    ]


def _merge_model(previous: _Model, current: _Model) -> _Model:
    """Keep the latest values, accumulating counts and ordered content across calls."""
    updates = {
        name: value
        for name, value in (previous.model_extra or {}).items()
        if name not in (current.model_extra or {})
        and name not in type(current).model_fields
    }
    for name in type(current).model_fields:
        if name in ("parsed", "http_response"):
            # Recomputed once from the combined text, never merged field by field.
            continue
        old = getattr(previous, name)
        new = getattr(current, name)
        if isinstance(previous, types.Candidate):
            # Missing terminal fields clear the previous continuation state.
            if name in ("finish_reason", "finish_message", "continuation_token"):
                continue
            if name == "grounding_metadata" and new is not None:
                shifted = _shift_grounding(previous, new)
                updates[name] = (
                    _merge_model(old, shifted) if old is not None else shifted
                )
                continue
        if old is None:
            continue
        if name == "candidates":
            updates[name] = _merge_candidates(old, new)
        elif new is None:
            updates[name] = old
        elif isinstance(old, types._BaseModel) and isinstance(new, types._BaseModel):
            updates[name] = _merge_model(old, new)
        elif name.endswith("_count"):
            updates[name] = old + new
        elif name.endswith("_tokens_details"):
            updates[name] = _modality_totals(old + new)
        elif name == "safety_ratings":
            updates[name] = list({r.category: r for r in old + new}.values())
        elif isinstance(old, list) and isinstance(new, list):
            updates[name] = old + new
        elif isinstance(old, dict) and isinstance(new, dict) and name in ("url_context_metadata", "logprobs_result"):
            updates[name] = _merge_metadata(old, new)
    merged = current.model_copy(update=updates)
    if isinstance(previous, types.GenerateContentResponseUsageMetadata) and isinstance(
        merged, types.GenerateContentResponseUsageMetadata
    ):
        initial = previous.initial_prompt_token_count
        if initial is not None:
            merged._initial_prompt_token_count = initial
    return merged


def merge_responses(
    previous: types.GenerateContentResponse, current: types.GenerateContentResponse
) -> types.GenerateContentResponse:
    return _merge_model(previous, current)


def _accumulate(target: types._BaseModel, chunk: types._BaseModel) -> None:
    """Within one HTTP response, parts are deltas and usage is a running total."""
    for name in chunk.model_fields_set:
        if name not in type(chunk).model_fields:
            if target.model_extra is not None and chunk.model_extra is not None:
                target.model_extra[name] = chunk.model_extra[name]
            continue
        if name in ("candidates", "parsed", "automatic_function_calling_history"):
            continue
        new, old = getattr(chunk, name), getattr(target, name)
        if old is None:
            setattr(target, name, new)
        elif new is None:
            continue
        elif name == "http_response" or isinstance(target, types.GenerateContentResponseUsageMetadata):
            setattr(target, name, new)
        elif isinstance(new, types._BaseModel):
            _accumulate(old, new)
        elif name == "safety_ratings":
            setattr(target, name, list({r.category: r for r in old + new}.values()))
        elif isinstance(new, list):
            old.extend(new)
        elif name in ("url_context_metadata", "logprobs_result"):
            _merge_metadata(old, new, inplace=True)
        elif name in ("role", "response_id") and old != new:
            raise types.StreamError(f"Gemini {name} changed during generation.")
        else:
            setattr(target, name, new)


class Generation:
    """One model turn, possibly spanning several HTTP requests."""

    def __init__(self, enabled: bool, body: dict[str, Any]) -> None:
        self.budget = JsonBudget()
        config = snake_keys(body.get("generationConfig") or body.get("generation_config") or {})
        self._count = config.get("candidate_count")
        if self._count is not None and (type(self._count) is not int or self._count <= 0):
            raise ValueError("Gemini candidateCount must be a positive integer.")
        # maxOutputTokens is cumulative. Continuing would require increasing
        # or removing the caller's explicit limit. Return that boundary as-is.
        self._enabled = enabled and config.get("max_output_tokens") is None
        self._token = body.get("continuationToken")
        if self._token is not None and not isinstance(self._token, (str, bytes)):
            raise ValueError("Invalid Gemini continuation token.")
        self._seen = {self._token} if self._token else set()
        self._hops = self._reconnects = self._size = self._parts = 0
        self._last_error: httpx2.TransportError | None = None
        self._previous: types.GenerateContentResponse | None = None

    def start_hop(self) -> str | bytes | None:
        self._hops += 1
        if self._hops > MAX_HOPS:
            raise types.ResponseLimitError("Too many Gemini continuation requests.")
        self._current = types.GenerateContentResponse()
        self._candidates: dict[int, types.Candidate] = {}
        self._checkpoint: str | bytes | None = None
        self._has_parts = False
        return self._token

    @property
    def _blocked(self) -> bool:
        return self._current._prompt_blocked

    def check_size(self, data: dict[str, Any], size: int) -> None:
        self._size += size
        if self._size > MAX_GENERATION_BYTES:
            raise types.ResponseLimitError("Gemini generation is too large.")
        candidates = data.get("candidates")
        if not isinstance(candidates, list):
            return  # The model validator reports malformed fields.
        if len(candidates) > MAX_CANDIDATES:
            raise types.ResponseLimitError("Too many Gemini candidates.")
        for candidate in candidates:
            content = candidate.get("content") if isinstance(candidate, dict) else None
            if isinstance(content, dict) and isinstance(content.get("parts"), list):
                self._parts += len(content["parts"])
                if self._parts > MAX_PARTS:
                    raise types.ResponseLimitError("Too many Gemini content parts.")

    def observe(
        self, chunk: types.GenerateContentResponse, *, allow_id_change: bool = False,
    ) -> types.GenerateContentResponse:
        # No model or mutable subobject subsequently exposed to the caller
        # can change a checkpoint, a function invocation or the final result.
        part = chunk.model_copy(deep=True)
        if allow_id_change and self._current.response_id:
            part.model_fields_set.discard("response_id")
        _accumulate(self._current, part)
        seen = set()
        for candidate in part.candidates or ():
            index = _index(candidate)
            if index in seen or self._count is not None and index >= self._count:
                raise types.StreamError("Invalid or duplicate Gemini candidate index.")
            seen.add(index)
            if index not in self._candidates:
                if len(self._candidates) >= MAX_CANDIDATES:
                    raise types.ResponseLimitError("Too many Gemini candidates.")
                self._candidates[index] = types.Candidate()
            target = self._candidates[index]
            has_parts = bool(candidate.content and candidate.content.parts)
            reason = candidate.finish_reason
            if reason in ("", "FINISH_REASON_UNSPECIFIED"):
                candidate.finish_reason = reason = None
            if target.finish_reason and (has_parts or reason or candidate.continuation_token):
                raise types.StreamError("Received data for a finished Gemini candidate.")
            if has_parts:
                self._has_parts = True
                # A checkpoint predating already delivered parts cannot be
                # replayed without duplicating them (including tool calls).
                self._checkpoint = None
            if index == 0 and candidate.continuation_token:
                token = candidate.continuation_token
                if token != self._checkpoint:
                    if token in self._seen:
                        raise types.StreamError("Gemini continuation token repeated.")
                    self._seen.add(token)
                self._checkpoint = token
            if target.continuation_token and (has_parts or reason not in (None, "CONTINUATION")):
                target.continuation_token = None
                target.model_fields_set.discard("continuation_token")
            _accumulate(target, candidate)

        if (
            self._enabled and self._checkpoint and not self._blocked
            and len(self._candidates) == 1 and self._count in (None, 1)
            and chunk._first_candidate is not None
            and chunk._first_candidate.finish_reason == "CONTINUATION"
        ):
            chunk = chunk.model_copy(update={"candidates": [
                chunk._first_candidate.model_copy(update={"finish_reason": None})
            ]})
        if chunk.usage_metadata is not None and self._previous and self._previous.usage_metadata:
            usage = _merge_model(self._previous.usage_metadata, chunk.usage_metadata)
            chunk = chunk.model_copy(update={"usage_metadata": usage.model_copy(deep=True)})
        return chunk

    def finish_text(self) -> None:
        for candidate in self._candidates.values():
            if candidate.finish_reason or candidate.continuation_token or not candidate.content:
                continue
            parts = candidate.content.parts or ()
            if any(part.text and not part.thought for part in parts) and all(
                not part.model_fields_set.difference({"text", "thought", "thought_signature"}) for part in parts
            ):
                candidate.finish_reason = "STOP"

    def _commit(self) -> None:
        if self._candidates:
            self._current.candidates = [self._candidates[i] for i in sorted(self._candidates)]
        if self._previous is not None:
            self._current = merge_responses(self._previous, self._current)
        self._previous = self._current

    def end_hop(self, error: httpx2.TransportError | None = None) -> bool:
        """Return True only for a safe continuation or an empty-hop reconnect."""
        first = self._candidates.get(0)
        reason = first.finish_reason if first else None
        if self._enabled and not self._blocked and reason in (None, "CONTINUATION"):
            token = self._checkpoint
            if token and len(self._candidates) == 1 and self._count in (None, 1):
                self._token = token
                self._reconnects = 0
                self._last_error = error
                self._commit()
                return True
            if (self._token and reason is None and not self._has_parts
                and self._reconnects < MAX_STREAM_RECONNECTS_WITHOUT_PROGRESS):
                self._last_error = error or self._last_error
                self._reconnects += 1
                return True

        if error is not None:
            raise error
        if self._blocked:
            for candidate in self._candidates.values():
                candidate.continuation_token = None
        else:
            candidates = self._candidates
            if not candidates or any(not c.finish_reason for c in candidates.values()):
                if self._last_error and not self._has_parts:
                    raise self._last_error
                raise StreamInterruptedError("Gemini generation ended without a finish reason.")
            if max(candidates) != len(candidates) - 1 or (
                self._count is not None and len(candidates) != self._count
            ):
                raise types.StreamError("Missing Gemini candidates.")
            for candidate in candidates.values():
                if candidate.finish_reason == "CONTINUATION" and not candidate.continuation_token:
                    raise types.StreamError("Gemini continuation has no token.")
        self._commit()
        return False

    @property
    def result(self) -> types.GenerateContentResponse:
        return self._current
