"""Pydantic models and input types for the Gemini client."""

import sys
import warnings
from collections.abc import Callable
from datetime import datetime
from enum import Enum
from typing import Annotated, Any

from pydantic import (
    Field,
    PlainSerializer,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

from ..common.types import (
    CamelCaseModel as _BaseModel,
    HttpOptions as HttpOptions,
    HttpOptionsOrDict as HttpOptionsOrDict,
    HttpResponse as HttpResponse,
    HttpRetryOptions as HttpRetryOptions,
)


def _api_fields(value: Any) -> Any:
    """Convert nested API field names while leaving user payloads untouched."""
    if isinstance(value, list):
        return [_api_fields(item) for item in value]
    if isinstance(value, dict):
        return {
            to_camel(key): _api_fields(item)
            for key, item in value.items()
            if item is not None
        }
    return value


# Only use this for API-defined fields. Argument, result and schema keys are opaque.
_ApiFields = Annotated[
    dict[str, Any], PlainSerializer(_api_fields, when_used="json")
]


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


PartUnion = str | Part | FileData
ContentUnion = Content | PartUnion | list[PartUnion]
ContentListUnion = Content | PartUnion | list[ContentUnion]
PartUnionDict = PartUnion | dict[str, Any]
ContentUnionDict = Content | PartUnionDict | list[PartUnionDict]
ContentListUnionDict = ContentUnionDict | list[ContentUnionDict]


class ThinkingConfig(_BaseModel):
    include_thoughts: bool | None = None
    thinking_budget: int | None = None
    thinking_level: str | None = None


class SafetySetting(_BaseModel):
    category: str | None = None
    threshold: str | None = None


class FunctionDeclaration(_BaseModel):
    name: str | None = None
    description: str | None = None
    parameters: dict[str, Any] | None = None
    parameters_json_schema: dict[str, Any] | None = None
    response: dict[str, Any] | None = None
    response_json_schema: dict[str, Any] | None = None
    behavior: str | None = None


class Tool(_BaseModel):
    function_declarations: list[FunctionDeclaration] | None = None
    code_execution: _ApiFields | None = None
    google_search: _ApiFields | None = None
    google_search_retrieval: _ApiFields | None = None
    google_maps: _ApiFields | None = None
    url_context: _ApiFields | None = None
    computer_use: _ApiFields | None = None
    file_search: _ApiFields | None = None
    mcp_servers: list[dict[str, Any]] | None = None


class FunctionCallingConfig(_BaseModel):
    mode: str | None = None
    allowed_function_names: list[str] | None = None


DEFAULT_MAX_REMOTE_CALLS = 10


class AutomaticFunctionCallingConfig(_BaseModel):
    """Client-side limits for running Python tools during generation."""

    disable: bool | None = None
    maximum_remote_calls: int | None = DEFAULT_MAX_REMOTE_CALLS
    ignore_call_history: bool | None = None


class ToolConfig(_BaseModel):
    function_calling_config: FunctionCallingConfig | None = None
    retrieval_config: _ApiFields | None = None
    include_server_side_tool_invocations: bool | None = None


class ImageConfig(_BaseModel):
    aspect_ratio: str | None = None
    image_size: str | None = None
    background: str | None = None
    task: str | None = None


class GenerateContentConfig(_BaseModel):
    """Generation settings, request-level fields and local client options."""

    http_options: HttpOptions | None = None
    should_return_http_response: bool | None = None
    automatic_function_calling: AutomaticFunctionCallingConfig | None = None
    automatic_continuation: bool | None = None

    system_instruction: ContentUnion | None = None
    safety_settings: list[SafetySetting] | None = None
    tools: list[Tool | Callable[..., Any]] | None = None
    tool_config: ToolConfig | None = None
    labels: dict[str, str] | None = None
    cached_content: str | None = None
    service_tier: str | None = None
    continuation_token: bytes | None = None
    store: bool | None = None
    cache_control: _ApiFields | None = None

    temperature: float | None = None
    top_p: float | None = None
    top_k: float | None = None
    candidate_count: int | None = None
    max_output_tokens: int | None = None
    stop_sequences: list[str] | None = None
    response_logprobs: bool | None = None
    logprobs: int | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    seed: int | None = None
    response_mime_type: str | None = None
    response_schema: Any = None
    response_json_schema: dict[str, Any] | None = None
    response_modalities: list[str] | None = None
    media_resolution: str | None = None
    speech_config: str | _ApiFields | None = None
    thinking_config: ThinkingConfig | None = None
    image_config: ImageConfig | None = None
    enable_enhanced_civic_answers: bool | None = None
    audio_transcription_config: _ApiFields | None = None

    @field_validator("tools", mode="before")
    @classmethod
    def _normalize_mcp_tools(cls, tools: Any) -> Any:
        # MCP is optional. Its objects can only be present if it is already loaded.
        if "mcp" not in sys.modules or not isinstance(tools, (list, tuple)):
            return tools
        session = getattr(sys.modules["mcp"], "ClientSession", ())
        spec = getattr(sys.modules.get("mcp.types"), "Tool", ())
        result = []
        for tool in tools:
            if isinstance(tool, session):
                raise ValueError(
                    "MCP sessions are not supported in synchronous methods."
                )
            if isinstance(tool, spec):
                schema = getattr(tool, "input_schema", None)
                declaration = FunctionDeclaration(
                    name=tool.name,
                    description=tool.description,
                    parameters_json_schema=tool.inputSchema if schema is None else schema,
                )
                tool = Tool(function_declarations=[declaration])
            result.append(tool)
        return result


GenerateContentConfigOrDict = GenerateContentConfig | dict[str, Any]


class _GenerateContentParameters(_BaseModel):
    """Arguments shared by generateContent and streamGenerateContent."""

    model: str | None = None
    contents: ContentListUnion | None = None
    config: GenerateContentConfig | None = None


class GetModelConfig(_BaseModel):
    http_options: HttpOptions | None = None


GetModelConfigOrDict = GetModelConfig | dict[str, Any]


class _GetModelParameters(_BaseModel):
    model: str
    config: GetModelConfig | None = None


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

    @model_validator(mode="before")
    @classmethod
    def _collect_tuning_info(cls, value: Any, info: ValidationInfo) -> Any:
        if info.context != "api_response" or not isinstance(value, dict):
            return value
        # The tunedModels endpoints put these fields directly on each model.
        keys = ("baseModel", "createTime", "updateTime")
        tuning = {key: value[key] for key in keys if key in value}
        if tuning and "tunedModelInfo" not in value and "tuned_model_info" not in value:
            return {**value, "tunedModelInfo": tuning}
        return value


class ListModelsConfig(_BaseModel):
    """Select base models by default, or tuned models with query_base=False."""

    http_options: HttpOptions | None = None
    page_size: int | None = None
    page_token: str | None = None
    filter: str | None = None
    query_base: bool | None = None


ListModelsConfigOrDict = ListModelsConfig | dict[str, Any]


class _ListModelsParameters(_BaseModel):
    config: ListModelsConfig | None = None


class ListModelsResponse(_BaseModel):
    http_response: HttpResponse | None = None
    next_page_token: str | None = None
    models: list[Model] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _extract_models(cls, value: Any, info: ValidationInfo) -> Any:
        if info.context != "api_response" or not isinstance(value, dict):
            return value
        for key in ("models", "tunedModels", "publisherModels"):
            if value.get(key) is not None:
                return {**value, "models": value[key]}
        return {**value, "models": []}


class CountTokensConfig(_BaseModel):
    """Token counting options. The Gemini Developer API supports HTTP overrides only."""

    http_options: HttpOptions | None = None
    system_instruction: ContentUnion | None = None
    tools: list[Tool] | None = None
    generation_config: dict[str, Any] | None = None


CountTokensConfigOrDict = CountTokensConfig | dict[str, Any]


class _CountTokensParameters(_BaseModel):
    model: str
    contents: ContentListUnion
    config: CountTokensConfig | None = None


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
    author_attribution: (
        GroundingChunkMapsPlaceAnswerSourcesAuthorAttribution | None
    ) = None
    flag_content_uri: str | None = None
    google_maps_uri: str | None = None
    relative_publish_time_description: str | None = None
    review: str | None = None
    review_id: str | None = None
    title: str | None = None


class GroundingChunkMapsPlaceAnswerSources(_BaseModel):
    review_snippet: (
        list[GroundingChunkMapsPlaceAnswerSourcesReviewSnippet] | None
    ) = None
    flag_content_uri: str | None = None
    review_snippets: (
        list[GroundingChunkMapsPlaceAnswerSourcesReviewSnippet] | None
    ) = None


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
        if self.usage_metadata is None:
            return None
        return self.usage_metadata.initial_prompt_token_count

    @property
    def parts(self) -> list[Part] | None:
        if not self.candidates or self.candidates[0].content is None:
            return None
        return self.candidates[0].content.parts

    @property
    def text(self) -> str | None:
        texts = [
            part.text
            for part in self.parts or ()
            if part.text is not None and not part.thought
        ]
        return "".join(texts) if texts else None

    @property
    def function_calls(self) -> list[FunctionCall] | None:
        calls = [
            part.function_call
            for part in self.parts or ()
            if part.function_call is not None
        ]
        return calls or None

    @property
    def executable_code(self) -> str | None:
        for part in self.parts or ():
            if part.executable_code is not None:
                return part.executable_code.get("code")
        return None

    @property
    def code_execution_result(self) -> str | None:
        for part in self.parts or ():
            if part.code_execution_result is not None:
                return part.code_execution_result.get("output")
        return None
