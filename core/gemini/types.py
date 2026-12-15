"""Response models and request dictionaries for the Gemini client."""

import warnings
from base64 import urlsafe_b64encode
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, TypedDict

from pydantic import Field, PlainSerializer, PrivateAttr
from pydantic.alias_generators import to_camel

from ..common import types as _common
from ..common.types import CamelCaseModel as _BaseModel

HttpOptions = _common.HttpOptions
HttpOptionsOrDict = _common.HttpOptionsOrDict
HttpOptionsParam = _common.HttpOptionsParam
HttpResponse = _common.HttpResponse
HttpRetryOptions = _common.HttpRetryOptions
HttpRetryOptionsParam = _common.HttpRetryOptionsParam

# These fields contain user data whose keys and explicit nulls must survive.
_OPAQUE_FIELDS = {
    "args",
    "response",
    "partMetadata",
    "parameters",
    "parametersJsonSchema",
    "responseJsonSchema",
    "mcpServers",
    "labels",
}


def _api_fields(value: Any, *, parent: str = "") -> Any:
    """Convert nested API field names while leaving user payloads untouched."""
    if isinstance(value, _BaseModel):
        return value.model_dump(mode="json", by_alias=True, exclude_none=True)
    if isinstance(value, bytes):
        return urlsafe_b64encode(value).decode("ascii")
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [_api_fields(item) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if item is None:
                continue
            name = to_camel(key)
            if name in _OPAQUE_FIELDS:
                result[name] = item
            elif name == "mediaProcessing" and isinstance(item, str):
                result[name] = MediaProcessing(item).value
            elif isinstance(item, str) and (
                name in ("thoughtSignature", "continuationToken")
                or (parent == "inlineData" and name == "data")
            ):
                # Already encoded. Match the URL-safe alphabet used for bytes.
                result[name] = item.replace("+", "-").replace("/", "_")
            else:
                result[name] = _api_fields(item, parent=name)
        return result
    return value


_ApiFields = Annotated[dict[str, Any], PlainSerializer(_api_fields, when_used="json")]


class Blob(_BaseModel):
    """Inline media stored as bytes and encoded as base64 in JSON."""

    data: bytes | None = None
    mime_type: str | None = None
    display_name: str | None = None


class FileData(_BaseModel):
    file_uri: str | None = None
    mime_type: str | None = None
    display_name: str | None = None


class MediaProcessing(str, Enum):
    """Frame selection strategy for video inputs and tool attachments."""

    MEDIA_PROCESSING_UNSPECIFIED = "MEDIA_PROCESSING_UNSPECIFIED"
    STATIC = "STATIC"
    AGENTIC = "AGENTIC"

    @classmethod
    def _missing_(cls, value: object) -> "MediaProcessing | None":
        if not isinstance(value, str):
            return None
        member = cls.__members__.get(value.upper())
        if member is not None:
            return member
        # Like the SDK, preserve an unknown value returned by a newer API.
        warnings.warn(f"{value} is not a valid {cls.__name__}", stacklevel=2)
        unknown = str.__new__(cls, value)
        unknown._name_ = value
        unknown._value_ = value
        return unknown


class FunctionCall(_BaseModel):
    id: str | None = None
    name: str | None = None
    args: dict[str, Any] | None = None


class FunctionResponseBlob(_BaseModel):
    """Inline tool output stored as bytes and encoded as base64 in JSON."""

    data: bytes | None = None
    mime_type: str | None = None
    display_name: str | None = None


class FunctionResponseFileData(_BaseModel):
    """A file URI supplied as part of a tool result."""

    file_uri: str | None = None
    mime_type: str | None = None
    display_name: str | None = None


class FunctionResponsePart(_BaseModel):
    """A media attachment in a function response."""

    inline_data: FunctionResponseBlob | None = None
    file_data: FunctionResponseFileData | None = None
    media_processing: MediaProcessing | None = None
    media_resolution: _ApiFields | None = None
    video_metadata: _ApiFields | None = None
    document_metadata: _ApiFields | None = None
    spreadsheet_metadata: _ApiFields | None = None
    audio_metadata: _ApiFields | None = None

    @classmethod
    def from_bytes(
        cls,
        *,
        data: bytes,
        mime_type: str,
        display_name: str | None = None,
    ) -> "FunctionResponsePart":
        """Attach raw bytes with a MIME type and optional display name."""
        blob = FunctionResponseBlob(
            data=data, mime_type=mime_type, display_name=display_name
        )
        return cls(inline_data=blob)


class FunctionResponse(_BaseModel):
    id: str | None = None
    name: str | None = None
    response: dict[str, Any] | None = None
    parts: list[FunctionResponsePart] | None = None
    will_continue: bool | None = None
    scheduling: str | None = None


class ToolCall(_BaseModel):
    id: str | None = None
    tool_type: str | None = None
    tool_name: str | None = None
    args: dict[str, Any] | None = None


class ToolResponse(_BaseModel):
    id: str | None = None
    tool_type: str | None = None
    response: dict[str, Any] | None = None


class Part(_BaseModel):
    """A single message part, including any signature associated with it."""

    text: str | None = None
    thought: bool | None = None
    thought_signature: bytes | None = None
    inline_data: Blob | None = None
    file_data: FileData | None = None
    function_call: FunctionCall | None = None
    function_response: FunctionResponse | None = None
    executable_code: _ApiFields | None = None
    code_execution_result: _ApiFields | None = None
    tool_call: ToolCall | None = None
    tool_response: ToolResponse | None = None
    part_metadata: dict[str, Any] | None = None
    media_resolution: _ApiFields | None = None
    video_metadata: _ApiFields | None = None
    audio_transcription: _ApiFields | None = None
    media_processing: MediaProcessing | None = None
    speech_metadata: _ApiFields | None = None
    document_metadata: _ApiFields | None = None
    spreadsheet_metadata: _ApiFields | None = None
    audio_metadata: _ApiFields | None = None
    image_metadata: _ApiFields | None = None


class Content(_BaseModel):
    """An explicit message boundary in the conversation."""

    role: str | None = None
    parts: list[Part] | None = None


class BlobParam(TypedDict, total=False):
    data: bytes | str | None
    mime_type: str | None
    display_name: str | None


class FileDataParam(TypedDict, total=False):
    file_uri: str | None
    mime_type: str | None
    display_name: str | None


class FunctionCallParam(TypedDict, total=False):
    id: str | None
    name: str | None
    args: dict[str, Any] | None


class FunctionResponsePartParam(TypedDict, total=False):
    inline_data: FunctionResponseBlob | BlobParam | None
    file_data: FunctionResponseFileData | FileDataParam | None
    media_processing: MediaProcessing | str | None
    media_resolution: dict[str, Any] | None
    video_metadata: dict[str, Any] | None
    document_metadata: dict[str, Any] | None
    spreadsheet_metadata: dict[str, Any] | None
    audio_metadata: dict[str, Any] | None


class FunctionResponseParam(TypedDict, total=False):
    id: str | None
    name: str | None
    response: dict[str, Any] | None
    parts: Sequence[FunctionResponsePartParam | FunctionResponsePart] | None
    will_continue: bool | None
    scheduling: str | None


class ToolCallParam(TypedDict, total=False):
    id: str | None
    tool_type: str | None
    tool_name: str | None
    args: dict[str, Any] | None


class ToolResponseParam(TypedDict, total=False):
    id: str | None
    tool_type: str | None
    response: dict[str, Any] | None


class PartParam(TypedDict, total=False):
    text: str | None
    thought: bool | None
    thought_signature: bytes | str | None
    inline_data: BlobParam | Blob | None
    file_data: FileDataParam | FileData | None
    function_call: FunctionCallParam | FunctionCall | None
    function_response: FunctionResponseParam | FunctionResponse | None
    executable_code: dict[str, Any] | None
    code_execution_result: dict[str, Any] | None
    tool_call: ToolCallParam | ToolCall | None
    tool_response: ToolResponseParam | ToolResponse | None
    part_metadata: dict[str, Any] | None
    media_resolution: dict[str, Any] | None
    video_metadata: dict[str, Any] | None
    audio_transcription: dict[str, Any] | None
    media_processing: MediaProcessing | str | None
    speech_metadata: dict[str, Any] | None
    document_metadata: dict[str, Any] | None
    spreadsheet_metadata: dict[str, Any] | None
    audio_metadata: dict[str, Any] | None
    image_metadata: dict[str, Any] | None


class ContentParam(TypedDict, total=False):
    role: str | None
    parts: Sequence[PartParam | Part] | None


PartUnion = str | Part | FileData | PartParam | FileDataParam
ContentUnion = Content | ContentParam | PartUnion | Sequence[PartUnion]
ContentListUnion = ContentUnion | Sequence[ContentUnion]
PartUnionDict = PartUnion
ContentUnionDict = ContentUnion
ContentListUnionDict = ContentListUnion


class ThinkingConfig(TypedDict, total=False):
    include_thoughts: bool | None
    thinking_budget: int | None
    thinking_level: str | None


class SafetySetting(TypedDict, total=False):
    category: str | None
    threshold: str | None


class FunctionDeclaration(TypedDict, total=False):
    name: str | None
    description: str | None
    parameters: dict[str, Any] | None
    parameters_json_schema: dict[str, Any] | None
    response: dict[str, Any] | None
    response_json_schema: dict[str, Any] | None
    behavior: str | None


class Tool(TypedDict, total=False):
    function_declarations: list[FunctionDeclaration] | None
    code_execution: dict[str, Any] | None
    google_search: dict[str, Any] | None
    google_search_retrieval: dict[str, Any] | None
    google_maps: dict[str, Any] | None
    url_context: dict[str, Any] | None
    computer_use: dict[str, Any] | None
    file_search: dict[str, Any] | None
    mcp_servers: list[dict[str, Any]] | None


class FunctionCallingConfig(TypedDict, total=False):
    mode: str | None
    allowed_function_names: list[str] | None


DEFAULT_MAX_REMOTE_CALLS = 10


class AutomaticFunctionCallingConfig(TypedDict, total=False):
    """Client-side limits for running Python tools during generation."""

    disable: bool | None
    maximum_remote_calls: int | None
    ignore_call_history: bool | None


class ToolConfig(TypedDict, total=False):
    function_calling_config: FunctionCallingConfig | None
    retrieval_config: dict[str, Any] | None
    include_server_side_tool_invocations: bool | None


class ImageConfig(TypedDict, total=False):
    aspect_ratio: str | None
    image_size: str | None
    background: str | None
    task: str | None


class GenerateContentConfig(TypedDict, total=False):
    """Generation settings, request-level fields and local client options."""

    http_options: HttpOptionsOrDict | None
    should_return_http_response: bool | None
    automatic_function_calling: AutomaticFunctionCallingConfig | None
    automatic_continuation: bool | None

    system_instruction: ContentUnion | None
    safety_settings: list[SafetySetting] | None
    tools: list[Tool | Callable[..., Any]] | None
    tool_config: ToolConfig | None
    labels: dict[str, str] | None
    cached_content: str | None
    service_tier: str | None
    continuation_token: bytes | str | None
    store: bool | None
    cache_control: dict[str, Any] | None

    temperature: float | None
    top_p: float | None
    top_k: float | None
    candidate_count: int | None
    max_output_tokens: int | None
    stop_sequences: list[str] | None
    response_logprobs: bool | None
    logprobs: int | None
    presence_penalty: float | None
    frequency_penalty: float | None
    seed: int | None
    response_mime_type: str | None
    response_schema: Any
    response_json_schema: dict[str, Any] | None
    response_modalities: list[str] | None
    media_resolution: str | None
    speech_config: str | dict[str, Any] | None
    thinking_config: ThinkingConfig | None
    image_config: ImageConfig | None
    enable_enhanced_civic_answers: bool | None
    audio_transcription_config: dict[str, Any] | None


GenerateContentConfigOrDict = GenerateContentConfig


class GetModelConfig(TypedDict, total=False):
    http_options: HttpOptionsOrDict | None


GetModelConfigOrDict = GetModelConfig


class TunedModelInfo(_BaseModel):
    base_model: str | None = None
    create_time: datetime | None = None
    update_time: datetime | None = None


class Model(_BaseModel):
    """Model metadata returned by the Gemini Developer API."""

    name: str | None = None
    display_name: str | None = None
    description: str | None = None
    version: str | None = None
    tuned_model_info: TunedModelInfo | None = None
    input_token_limit: int | None = None
    output_token_limit: int | None = None
    supported_actions: list[str] | None = Field(
        default=None, alias="supportedGenerationMethods"
    )
    temperature: float | None = None
    max_temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    thinking: bool | None = None


class ListModelsConfig(TypedDict, total=False):
    """Select base models by default, or tuned models with query_base=False."""

    http_options: HttpOptionsOrDict | None
    page_size: int | None
    page_token: str | None
    filter: str | None
    query_base: bool | None


ListModelsConfigOrDict = ListModelsConfig


class ListModelsResponse(_BaseModel):
    http_response: HttpResponse | None = None
    next_page_token: str | None = None
    models: list[Model] = Field(default_factory=list)


class CountTokensConfig(TypedDict, total=False):
    """Token counting options. The Gemini Developer API supports HTTP overrides only."""

    http_options: HttpOptionsOrDict | None
    system_instruction: ContentUnion | None
    tools: list[Tool] | None
    generation_config: dict[str, Any] | None


CountTokensConfigOrDict = CountTokensConfig


class CountTokensResponse(_BaseModel):
    """Token counts reported by the model for the supplied input."""

    http_response: HttpResponse | None = None
    total_tokens: int | None = None
    cached_content_token_count: int | None = None


class Citation(_BaseModel):
    start_index: int | None = None
    end_index: int | None = None
    uri: str | None = None
    title: str | None = None
    license: str | None = None
    publication_date: dict[str, int] | None = None


class CitationMetadata(_BaseModel):
    citations: list[Citation] | None = Field(default=None, alias="citationSources")


class SafetyRating(_BaseModel):
    category: str | None = None
    probability: str | None = None
    probability_score: float | None = None
    severity: str | None = None
    severity_score: float | None = None
    blocked: bool | None = None
    overwritten_threshold: str | None = None


class GroundingChunkMapsPlaceAnswerSourcesAuthorAttribution(_BaseModel):
    display_name: str | None = None
    photo_uri: str | None = None
    uri: str | None = None


class GroundingChunkMapsPlaceAnswerSourcesReviewSnippet(_BaseModel):
    author_attribution: GroundingChunkMapsPlaceAnswerSourcesAuthorAttribution | None = (
        None
    )
    flag_content_uri: str | None = None
    google_maps_uri: str | None = None
    relative_publish_time_description: str | None = None
    review: str | None = None
    review_id: str | None = None
    title: str | None = None


class GroundingChunkMapsPlaceAnswerSources(_BaseModel):
    review_snippet: list[GroundingChunkMapsPlaceAnswerSourcesReviewSnippet] | None = (
        None
    )
    flag_content_uri: str | None = None
    review_snippets: list[GroundingChunkMapsPlaceAnswerSourcesReviewSnippet] | None = (
        None
    )


class GroundingChunkMapsRoute(_BaseModel):
    distance_meters: int | None = None
    duration: str | None = None
    encoded_polyline: str | None = None


class GroundingChunkMaps(_BaseModel):
    place_answer_sources: GroundingChunkMapsPlaceAnswerSources | None = None
    place_id: str | None = None
    text: str | None = None
    title: str | None = None
    uri: str | None = None
    route: GroundingChunkMapsRoute | None = None


class GroundingChunkImage(_BaseModel):
    source_uri: str | None = None
    image_uri: str | None = None
    title: str | None = None
    domain: str | None = None


class RagChunkPageSpan(_BaseModel):
    first_page: int | None = None
    last_page: int | None = None


class RagChunk(_BaseModel):
    page_span: RagChunkPageSpan | None = None
    text: str | None = None
    chunk_id: str | None = None
    file_id: str | None = None


class GroundingChunkStringList(_BaseModel):
    values: list[str] | None = None


class GroundingChunkCustomMetadata(_BaseModel):
    key: str | None = None
    numeric_value: float | None = None
    string_list_value: GroundingChunkStringList | None = None
    string_value: str | None = None


class GroundingChunkRetrievedContext(_BaseModel):
    document_name: str | None = None
    rag_chunk: RagChunk | None = None
    text: str | None = None
    title: str | None = None
    uri: str | None = None
    custom_metadata: list[GroundingChunkCustomMetadata] | None = None
    file_search_store: str | None = None
    page_number: int | None = None
    media_id: str | None = None


class GroundingChunkWeb(_BaseModel):
    domain: str | None = None
    title: str | None = None
    uri: str | None = None


class GroundingChunk(_BaseModel):
    """A source referenced by one or more supports in a candidate."""

    image: GroundingChunkImage | None = None
    maps: GroundingChunkMaps | None = None
    retrieved_context: GroundingChunkRetrievedContext | None = None
    web: GroundingChunkWeb | None = None


class Segment(_BaseModel):
    """A range within a single content part."""

    start_index: int | None = None
    end_index: int | None = None
    part_index: int | None = None
    text: str | None = None


class GroundingSupport(_BaseModel):
    confidence_scores: list[float] | None = None
    grounding_chunk_indices: list[int] | None = None
    segment: Segment | None = None
    rendered_parts: list[int] | None = None


class RetrievalMetadata(_BaseModel):
    google_search_dynamic_retrieval_score: float | None = None


class SearchEntryPoint(_BaseModel):
    rendered_content: str | None = None
    sdk_blob: bytes | None = None


class GroundingMetadataSourceFlaggingUri(_BaseModel):
    flag_content_uri: str | None = None
    source_id: str | None = None


class GroundingMetadata(_BaseModel):
    """Sources and their links to the generated content."""

    image_search_queries: list[str] | None = None
    grounding_chunks: list[GroundingChunk] | None = None
    grounding_supports: list[GroundingSupport] | None = None
    retrieval_metadata: RetrievalMetadata | None = None
    search_entry_point: SearchEntryPoint | None = None
    web_search_queries: list[str] | None = None
    google_maps_widget_context_token: str | None = None
    retrieval_queries: list[str] | None = None
    source_flagging_uris: list[GroundingMetadataSourceFlaggingUri] | None = None


class Candidate(_BaseModel):
    index: int | None = None
    content: Content | None = None
    finish_reason: str | None = None
    finish_message: str | None = None
    continuation_token: bytes | None = None
    token_count: int | None = None
    safety_ratings: list[SafetyRating] | None = None
    citation_metadata: CitationMetadata | None = None
    grounding_metadata: GroundingMetadata | None = None
    url_context_metadata: dict[str, Any] | None = None
    avg_logprobs: float | None = None
    logprobs_result: dict[str, Any] | None = None


class ModalityTokenCount(_BaseModel):
    modality: str | None = None
    token_count: int | None = None


class GenerateContentResponseUsageMetadata(_BaseModel):
    prompt_token_count: int | None = None
    cached_content_token_count: int | None = None
    candidates_token_count: int | None = None
    thoughts_token_count: int | None = None
    tool_use_prompt_token_count: int | None = None
    total_token_count: int | None = None
    prompt_tokens_details: list[ModalityTokenCount] | None = None
    cache_tokens_details: list[ModalityTokenCount] | None = None
    candidates_tokens_details: list[ModalityTokenCount] | None = None
    tool_use_prompt_tokens_details: list[ModalityTokenCount] | None = None
    traffic_type: str | None = None
    service_tier: str | None = None
    _initial_prompt_token_count: int | None = PrivateAttr(default=None)

    @property
    def initial_prompt_token_count(self) -> int | None:
        """Prompt tokens before any automatic continuation requests."""
        if self._initial_prompt_token_count is not None:
            return self._initial_prompt_token_count
        return self.prompt_token_count


class GenerateContentResponsePromptFeedback(_BaseModel):
    block_reason: str | None = None
    block_reason_message: str | None = None
    safety_ratings: list[SafetyRating] | None = None


class ModelStatus(_BaseModel):
    message: str | None = None
    model_stage: str | None = None
    retirement_time: datetime | None = None


class GenerateContentResponse(_BaseModel):
    """A generateContent result. Convenience properties use the first candidate."""

    http_response: HttpResponse | None = None
    candidates: list[Candidate] | None = None
    model_version: str | None = None
    prompt_feedback: GenerateContentResponsePromptFeedback | None = None
    response_id: str | None = None
    usage_metadata: GenerateContentResponseUsageMetadata | None = None
    model_status: ModelStatus | None = None
    automatic_function_calling_history: list[Content] | None = None
    parsed: Any = None

    @property
    def initial_prompt_token_count(self) -> int | None:
        if not isinstance(self.usage_metadata, GenerateContentResponseUsageMetadata):
            return None
        return self.usage_metadata.initial_prompt_token_count

    @property
    def _first_candidate(self) -> Candidate | None:
        if not isinstance(self.candidates, list) or not self.candidates:
            return None
        first = self.candidates[0]
        return first if isinstance(first, Candidate) else None

    @property
    def _first_content(self) -> Content | None:
        first = self._first_candidate
        if first is None or not isinstance(first.content, Content):
            return None
        return first.content

    @property
    def parts(self) -> list[Part] | None:
        content = self._first_content
        if content is None or not isinstance(content.parts, list):
            return None
        return content.parts

    def _valid_parts(self) -> Iterator[Part]:
        return (part for part in self.parts or () if isinstance(part, Part))

    @property
    def text(self) -> str | None:
        texts = [
            part.text
            for part in self._valid_parts()
            if isinstance(part.text, str) and not part.thought
        ]
        return "".join(texts) if texts else None

    @property
    def function_calls(self) -> list[FunctionCall] | None:
        calls = [
            part.function_call
            for part in self._valid_parts()
            if isinstance(part.function_call, FunctionCall)
        ]
        return calls or None

    @property
    def executable_code(self) -> str | None:
        for part in self._valid_parts():
            if isinstance(part.executable_code, dict):
                return part.executable_code.get("code")
        return None

    @property
    def code_execution_result(self) -> str | None:
        for part in self._valid_parts():
            if isinstance(part.code_execution_result, dict):
                return part.code_execution_result.get("output")
        return None
