"""Follow Gemini continuation tokens and combine usage across requests."""

from dataclasses import dataclass
from typing import Any, TypeVar

import httpx2

from . import types

_Model = TypeVar("_Model", bound=types._BaseModel)
MAX_STREAM_RECONNECTS_WITHOUT_PROGRESS = 3


def next_token(response: types.GenerateContentResponse) -> bytes | None:
    """Only the first candidate determines whether generation can resume."""
    first = response._first_candidate
    if first is None or first.finish_reason not in (None, "CONTINUATION"):
        return None
    token = first.continuation_token
    return token if isinstance(token, bytes) and token else None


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
    previous: dict[str, Any], current: dict[str, Any]
) -> dict[str, Any]:
    """Merge the API dictionaries used for URL context and logprobs."""
    result = previous.copy()
    for key, value in current.items():
        old = previous.get(key)
        if isinstance(old, list) and isinstance(value, list):
            result[key] = old + value
        elif isinstance(old, dict) and isinstance(value, dict):
            result[key] = _merge_metadata(old, value)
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
    paired = [_merge_model(a, b) for a, b in zip(previous, current)]
    return paired + previous[len(current) :] + current[len(previous) :]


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
        if name == "parsed":
            # Recomputed once from the combined text, never merged field by field.
            continue
        old = getattr(previous, name)
        new = getattr(current, name)
        if isinstance(previous, types.Candidate):
            # Missing terminal fields clear the previous continuation state.
            if name in ("finish_reason", "finish_message", "continuation_token"):
                continue
            if name == "grounding_metadata" and new is not None:
                new = _shift_grounding(previous, new)
                updates[name] = new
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
        elif name in ("url_context_metadata", "logprobs_result"):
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


@dataclass
class _StreamHop:
    """Observations from one HTTP request within a stream."""

    token: bytes | None = None
    finish_reason: str | None = None
    has_prompt_feedback: bool = False
    has_yielded_content: bool = False
    received_any_chunk: bool = False
    usage: types.GenerateContentResponseUsageMetadata | None = None


class StreamContinuation:
    """Track checkpoints and usage without buffering streamed content."""

    def __init__(self, params: types.GenerateContentParams | None) -> None:
        self._params = params
        self._enabled = (
            params is None or params.get("automatic_continuation") is not False
        )
        self._resume_token: bytes | None = None
        self._previous_usage: types.GenerateContentResponseUsageMetadata | None = None
        self._reconnects = 0
        self._last_error: Exception | None = None

    def start_hop(self) -> types.GenerateContentParams | None:
        self._hop = _StreamHop()
        if self._resume_token is None:
            return self._params
        return {**(self._params or {}), "continuation_token": self._resume_token}

    def observe(
        self, chunk: types.GenerateContentResponse
    ) -> types.GenerateContentResponse:
        """Return a chunk with cumulative usage and intermediate endings hidden."""
        hop = self._hop
        hop.received_any_chunk = True
        if chunk.prompt_feedback is not None:
            hop.has_prompt_feedback = True

        updates: dict[str, Any] = {}
        first = chunk._first_candidate
        if first is not None:
            if chunk.parts:
                hop.has_yielded_content = True
            if first.finish_reason:
                hop.finish_reason = first.finish_reason
            if token := next_token(chunk):
                hop.token = token
            elif first.finish_reason not in (None, "CONTINUATION"):
                hop.token = None
            if self._enabled and hop.token and first.finish_reason == "CONTINUATION":
                updates["candidates"] = [
                    first.model_copy(update={"finish_reason": None}),
                    *(chunk.candidates or [])[1:],
                ]

        # Each event reports a running total for this request. Only completed
        # requests are added to it, so earlier events are never counted twice.
        if isinstance(chunk.usage_metadata, types.GenerateContentResponseUsageMetadata):
            hop.usage = chunk.usage_metadata
            if self._previous_usage is not None:
                hop.usage = _merge_model(self._previous_usage, hop.usage)
                updates["usage_metadata"] = hop.usage
        return chunk.model_copy(update=updates) if updates else chunk

    def end_hop(self, error: Exception | None = None) -> bool:
        """Resume at a checkpoint, retry an empty hop, or finish the stream."""
        hop = self._hop
        if hop.usage is not None:
            self._previous_usage = hop.usage

        # Rejected requests and first-event API errors belong to HTTP retry
        # handling. A transport failure can still resume from a checkpoint.
        if (
            not hop.received_any_chunk
            and isinstance(error, httpx2.HTTPError)
            and not isinstance(error, httpx2.TransportError)
        ):
            raise error

        new_token = hop.token if hop.token != self._resume_token else None
        if error is not None:
            self._last_error = error
        elif new_token or hop.has_yielded_content:
            self._last_error = None

        if self._enabled and not hop.has_prompt_feedback:
            if new_token and hop.finish_reason in (None, "CONTINUATION"):
                self._resume_token = new_token
                self._reconnects = 0
                return True
            # Replaying the starting token after yielding parts would duplicate them.
            if (
                self._resume_token
                and hop.finish_reason is None
                and not hop.has_yielded_content
                and self._reconnects < MAX_STREAM_RECONNECTS_WITHOUT_PROGRESS
            ):
                self._reconnects += 1
                return True

        if error is not None:
            raise error
        if (
            hop.finish_reason is None
            and not hop.has_prompt_feedback
            and self._last_error is not None
        ):
            # An empty, clean EOF on a retry must not hide an earlier failure.
            raise self._last_error
        return False
