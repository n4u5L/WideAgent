"""Request dictionaries and response models for the OpenAI API."""

from collections.abc import Iterable, Sequence
from typing import Any, Literal, Required, TypedDict

from pydantic import Field

from ..common import types as _common
from ..common.types import ApiModel as _BaseModel

HttpOptions = _common.HttpOptions
HttpOptionsInput = _common.HttpOptionsInput
HttpOptionsParam = _common.HttpOptionsParam
HttpRetryOptionsParam = _common.HttpRetryOptionsParam
HttpResponse = _common.HttpResponse
HttpRetryOptions = _common.HttpRetryOptions


class GetModelParams(TypedDict, total=False):
    http_options: HttpOptionsInput | None


class ListModelsParams(GetModelParams, total=False):
    """Set endpoint="codex" for /backend-api/codex/models.

    client_version and format are query parameters. Either route can return
    a standard list or a catalog, depending on the server.
    """

    endpoint: Literal["models", "codex"]
    client_version: str | None
    format: Literal["codex"] | None


class Model(_BaseModel):
    """Model metadata as reported by the API."""

    id: str
    object: Literal["model"]
    created: int
    owned_by: str
    shutdown_date: str | None = None
    supported_endpoint_types: list[str] | None = None
    type: str | None = None
    display_name: str | None = None


class _APIResponse(_BaseModel):
    http_response: HttpResponse | None = None


class OpenAIModelsResponse(_APIResponse):
    object: Literal["list"]
    data: list[Model]
    success: bool | None = None


class ReasoningEffortPreset(_BaseModel):
    effort: str
    description: str | None = None


class ModelServiceTier(_BaseModel):
    id: str
    name: str | None = None
    description: str | None = None


class ModelAccessPrograms(_BaseModel):
    cyber: list[str] | None = None
    daybreak_availability: str | None = None


class ModelAvailabilityNux(_BaseModel):
    message: str | None = None


class ModelInfoUpgrade(_BaseModel):
    model: str | None = None
    migration_markdown: str | None = None
    retirement_at: str | None = None


class TruncationPolicy(_BaseModel):
    mode: str | None = None
    limit: int | None = None


class GuardianModelPolicy(_BaseModel):
    computer_use: str | None = None
    shell: str | None = None
    file_changes: str | None = None
    mcp: str | None = None
    network: str | None = None
    permissions: str | None = None
    other_tools: str | None = None
    unscored_action: str | None = None
    initial_cua_call: bool | None = None
    sandboxed_exec_commands: bool | None = None


class ModelMessages(_BaseModel):
    """Catalog templates and the associated client-specific message settings."""

    instructions_template: str | None = None
    instructions_variables: dict[str, Any] | None = None
    persistent_instructions: str | None = None
    persistent_turn_budget: dict[str, Any] | None = None
    content_filter_guidance: str | None = None
    apps: dict[str, Any] | None = None
    plugins: dict[str, Any] | None = None
    tools: dict[str, Any] | None = None
    approvals: dict[str, Any] | None = None
    collaboration_modes: dict[str, Any] | None = None
    auto_review: dict[str, Any] | None = None
    permissions: dict[str, Any] | None = None
    multi_agent: dict[str, Any] | None = None
    token_budget: dict[str, Any] | None = None
    guardian_v2: dict[str, Any] | None = None
    confirmation_policies: dict[str, Any] | None = None


class CodexModel(_BaseModel):
    """A catalog entry. Missing capabilities stay unset across client versions."""

    # Identity and availability.
    slug: str = Field(pattern=r"\S")
    display_name: str | None = None
    description: str | None = None
    visibility: str | None = None
    priority: int | None = None
    supported_in_api: bool | None = None
    minimal_client_version: str | list[int] | None = None
    model_specialty: str | None = None
    available_in_plans: list[str] | None = None
    available_access_programs: ModelAccessPrograms | None = None
    availability_nux: ModelAvailabilityNux | None = None
    upgrade: ModelInfoUpgrade | None = None
    additional_speed_tiers: list[str] | None = None
    service_tiers: list[ModelServiceTier] | None = None
    default_service_tier: str | None = None

    # Reasoning and output controls.
    default_reasoning_level: str | None = None
    supported_reasoning_levels: list[ReasoningEffortPreset] | None = None
    supports_reasoning_effort_updates: bool | None = None
    supports_reasoning_summaries: bool | None = None
    supports_reasoning_summary_parameter: bool | None = None
    default_reasoning_summary: str | None = None
    support_verbosity: bool | None = None
    default_verbosity: str | None = None

    # Context, compaction and inputs.
    context_window: int | None = None
    max_context_window: int | None = None
    effective_context_window_percent: int | None = None
    auto_compact_token_limit: int | None = None
    comp_hash: str | None = None
    truncation_policy: TruncationPolicy | None = None
    supports_experimental_context: bool | None = None
    input_modalities: list[str] | None = None
    supports_image_detail_original: bool | None = None

    # Transport, tools and multi-agent capabilities.
    prefer_websockets: bool | None = None
    use_responses_lite: bool | None = None
    shell_type: str | None = None
    apply_patch_tool_type: str | None = None
    web_search_tool_type: str | None = None
    supports_search_tool: bool | None = None
    supports_parallel_tool_calls: bool | None = None
    experimental_supported_tools: list[str] | None = None
    deferred_message_user_tools: bool | None = None
    tool_mode: str | None = None
    code_mode_all_tools_schema: bool | None = None
    multi_agent_version: str | None = None
    multi_agent_reasoning_effort: str | None = None
    multi_agent_tools_in_code_mode: bool | None = None

    # Instructions and skill presentation.
    base_instructions: str | None = Field(default=None, repr=False)
    model_messages: ModelMessages | None = Field(default=None, repr=False)
    skill_catalog_layout: str | None = None
    include_skills_usage_instructions: bool | None = None
    include_plugin_usage_instructions: bool | None = None
    include_apps_usage_instructions: bool | None = None
    compress_skill_paths: bool | None = None
    pathless_host_skills: bool | None = None

    # Execution and review metadata.
    guardian: GuardianModelPolicy | None = None
    requires_sandboxed_review: bool | None = None
    allow_only_codex_cloud_agent_orchestrator: bool | None = None
    allow_only_chatgpt_workspace_executor: bool | None = None
    node_repl_auto_review_required: bool | None = None
    node_repl_disabled: bool | None = None
    auto_review_model_override: str | None = None

    @property
    def id(self) -> str:
        """Use the catalog slug as the model identifier."""
        return self.slug


class CodexModelsResponse(_APIResponse):
    models: list[CodexModel]

    @property
    def data(self) -> list[CodexModel]:
        """Expose the same iteration interface as a standard model list."""
        return self.models


ListModelsResponse = OpenAIModelsResponse | CodexModelsResponse


class ResponseConversationParam(TypedDict):
    id: str


class ReasoningParam(TypedDict, total=False):
    context: Literal["auto", "current_turn", "all_turns"] | None
    effort: str | None
    experimental: dict[str, Any] | None
    generate_summary: Literal["auto", "concise", "detailed"] | None
    mode: str | None
    summary: Literal["auto", "concise", "detailed"] | None


class ResponseTextFormatParam(TypedDict, total=False):
    type: Required[str]
    name: str
    description: str
    schema: dict[str, Any]
    strict: bool | None


class ResponseTextParam(TypedDict, total=False):
    format: ResponseTextFormatParam | None
    verbosity: Literal["low", "medium", "high"] | None


class ResponseToolParam(TypedDict, total=False):
    """Responses declares function properties directly on the tool."""

    type: Required[str]
    name: str
    description: str | None
    parameters: dict[str, Any] | None
    strict: bool | None
    defer_loading: bool
    allowed_callers: list[Literal["direct", "programmatic"]] | None
    output_schema: dict[str, Any] | None


class ChatCompletionFunctionDefinitionParam(TypedDict, total=False):
    name: Required[str]
    description: str
    parameters: dict[str, Any]
    strict: bool | None


class ChatCompletionToolParam(TypedDict, total=False):
    """Chat Completions nests the definition under function or custom."""

    type: Required[str]
    function: ChatCompletionFunctionDefinitionParam
    custom: dict[str, Any]


ToolChoiceParam = Literal["none", "auto", "required"] | dict[str, Any]


class _RequestParams(TypedDict, total=False):
    http_options: HttpOptionsInput | None
    parallel_tool_calls: bool | None
    tool_choice: ToolChoiceParam | None


class _ResponseContextParams(_RequestParams, total=False):
    conversation: str | ResponseConversationParam | None
    instructions: str | None
    previous_response_id: str | None
    reasoning: ReasoningParam | None
    text: ResponseTextParam | None
    tools: list[ResponseToolParam] | None
    truncation: Literal["auto", "disabled"] | None


class CountTokensParams(_ResponseContextParams, total=False):
    """Context and tool settings used when counting Responses API input tokens."""

    personality: str | None


class CountTokensResponse(_APIResponse):
    """Input token count reported by the Responses API."""

    object: Literal["response.input_tokens"]
    input_tokens: int = Field(ge=0)


class ResponseContextManagementParam(TypedDict, total=False):
    type: Required[str]
    compact_threshold: int | None


class PromptCacheOptionsParam(TypedDict, total=False):
    mode: Literal["implicit", "explicit"]
    ttl: str


class ResponsePromptCacheOptionsParam(PromptCacheOptionsParam, total=False):
    comparison_response_id: str | None
    prewarm: bool


class _GenerationParams(TypedDict, total=False):
    metadata: dict[str, str] | None
    moderation: dict[str, Any] | None
    prompt_cache_key: str | None
    prompt_cache_retention: Literal["in_memory", "24h"] | None
    safety_identifier: str | None
    service_tier: str | None
    store: bool | None
    stream_options: dict[str, Any] | None
    temperature: float | None
    top_logprobs: int | None
    top_p: float | None
    user: str | None


class ResponseCreateParams(_GenerationParams, _ResponseContextParams, total=False):
    """Options for POST /responses, including context shared with count_tokens."""

    access_programs: dict[str, Any] | None
    background: bool | None
    background_options: dict[str, Any] | None
    context_management: list[ResponseContextManagementParam] | None
    image: dict[str, Any] | None
    include: list[str] | None
    max_output_tokens: int | None
    max_tool_calls: int | None
    prompt: dict[str, Any] | None
    prompt_cache_options: ResponsePromptCacheOptionsParam | None
    storage_routing: dict[str, Any] | None


class ChatCompletionCreateParams(_GenerationParams, _RequestParams, total=False):
    """Options for POST /chat/completions."""

    audio: dict[str, Any] | None
    frequency_penalty: float | None
    function_call: str | dict[str, Any] | None
    functions: list[ChatCompletionFunctionDefinitionParam] | None
    logit_bias: dict[str, int] | None
    logprobs: bool | None
    max_completion_tokens: int | None
    max_tokens: int | None
    modalities: list[Literal["text", "audio"]] | None
    n: int | None
    prediction: dict[str, Any] | None
    presence_penalty: float | None
    prompt_cache_options: PromptCacheOptionsParam | None
    reasoning_effort: str | None
    response_format: dict[str, Any] | None
    seed: int | None
    stop: str | list[str] | None
    tools: list[ChatCompletionToolParam] | None
    verbosity: Literal["low", "medium", "high"] | None
    web_search_options: dict[str, Any] | None


class ResponseContentPart(_BaseModel):
    type: str
    text: str | None = None
    refusal: str | None = None
    annotations: list[dict[str, Any]] | None = None
    logprobs: list[dict[str, Any]] | None = None


class ResponseOutputItem(_BaseModel):
    type: str
    id: str | None = None
    status: str | None = None
    role: str | None = None
    content: list[ResponseContentPart] | None = None
    phase: str | None = None
    call_id: str | None = None
    name: str | None = None
    arguments: str | dict[str, Any] | None = None
    summary: list[ResponseContentPart] | None = None
    encrypted_content: str | None = None


class ResponseInputContentParam(TypedDict, total=False):
    """Handwritten content blocks, including text, image and file inputs."""

    type: Required[str]
    text: str
    image_url: str | None
    detail: Literal["auto", "low", "high", "original"]
    file_id: str | None
    file_url: str
    file_data: str
    filename: str
    audio_url: str
    input_audio: dict[str, Any]
    video_id: str
    execution: Literal["client", "server"]
    prompt_cache_breakpoint: dict[str, Any]
    refusal: str
    annotations: list[dict[str, Any]]
    logprobs: list[dict[str, Any]] | None


class ResponseInputItemParam(TypedDict, total=False):
    """A message, tool interaction or reference supplied to the Responses API."""

    type: str
    id: str
    role: Literal["developer", "system", "user", "assistant"]
    content: str | Sequence[ResponseInputContentParam | ResponseContentPart]
    status: str
    phase: str | None
    call_id: str
    name: str
    arguments: str | dict[str, Any]
    namespace: str
    caller: dict[str, Any]
    output: str | Sequence[ResponseInputContentParam]
    summary: Sequence[ResponseInputContentParam | ResponseContentPart]
    encrypted_content: str | None


# Keep generated items intact when appending response.output to a history.
ResponseInputItem = ResponseInputItemParam | ResponseOutputItem
ResponseInput = str | ResponseInputItem | Iterable[ResponseInputItem]


class ResponseUsage(_BaseModel):
    input_tokens: int
    output_tokens: int
    total_tokens: int
    input_tokens_details: dict[str, Any] | None = None
    output_tokens_details: dict[str, Any] | None = None


class ResponseError(_BaseModel):
    code: str | None = None
    message: str


class Response(_APIResponse):
    """Responses API result, also carried by lifecycle events in a stream."""

    object: Literal["response"]
    id: str
    model: str
    output: list[ResponseOutputItem]
    created_at: float | None = None
    completed_at: float | None = None
    status: str | None = None
    error: ResponseError | None = None
    incomplete_details: dict[str, Any] | None = None
    previous_response_id: str | None = None
    usage: ResponseUsage | None = None

    @property
    def output_text(self) -> str:
        """Concatenate the text parts of all output messages in order."""
        if not isinstance(self.output, list):
            return ""
        return "".join(
            part.text
            for item in self.output
            if isinstance(item, ResponseOutputItem)
            and item.type == "message"
            and isinstance(item.content, list)
            for part in item.content
            if isinstance(part, ResponseContentPart)
            and part.type == "output_text"
            and isinstance(part.text, str)
        )


class ResponseStreamEvent(_APIResponse):
    """A named Responses event, including text, tool calls and final results."""

    type: str
    sequence_number: int | None = None
    response: Response | None = None
    item: ResponseOutputItem | None = None
    item_id: str | None = None
    output_index: int | None = None
    content_index: int | None = None
    summary_index: int | None = None
    part: ResponseContentPart | None = None
    delta: str | dict[str, Any] | None = None
    text: str | None = None
    arguments: str | None = None
    refusal: str | None = None
    code: str | None = None
    message: str | None = None


class ChatCompletionFunction(_BaseModel):
    name: str | None = None
    arguments: str | None = None


class ChatCompletionToolCall(_BaseModel):
    index: int | None = None
    id: str | None = None
    type: str | None = None
    function: ChatCompletionFunction | None = None
    custom: dict[str, Any] | None = None


class _ChatContent(_BaseModel):
    content: str | None = None
    refusal: str | None = None
    audio: dict[str, Any] | None = None
    function_call: ChatCompletionFunction | None = None
    tool_calls: list[ChatCompletionToolCall] | None = None


class ChatCompletionDelta(_ChatContent):
    role: str | None = None


class ChatCompletionMessage(_ChatContent):
    role: str
    annotations: list[dict[str, Any]] | None = None


class ChatCompletionMessageParam(TypedDict, total=False):
    role: Required[
        Literal["developer", "system", "user", "assistant", "tool", "function"]
    ]
    content: str | list[dict[str, Any]] | None
    name: str
    refusal: str | None
    audio: dict[str, Any] | None
    function_call: ChatCompletionFunction | dict[str, Any] | None
    tool_calls: Sequence[ChatCompletionToolCall | dict[str, Any]] | None
    tool_call_id: str


ChatMessage = ChatCompletionMessageParam | ChatCompletionMessage
ChatMessages = ChatMessage | Iterable[ChatMessage]


class _ChatChoice(_BaseModel):
    index: int
    finish_reason: str | None = None
    logprobs: dict[str, Any] | None = None


class ChatCompletionChoice(_ChatChoice):
    message: ChatCompletionMessage


class ChatCompletionChunkChoice(_ChatChoice):
    delta: ChatCompletionDelta


class CompletionUsage(_BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    prompt_tokens_details: dict[str, Any] | None = None
    completion_tokens_details: dict[str, Any] | None = None


class _ChatResult(_APIResponse):
    id: str
    model: str
    created: int
    service_tier: str | None = None
    system_fingerprint: str | None = None
    usage: CompletionUsage | None = None


class ChatCompletion(_ChatResult):
    object: Literal["chat.completion"]
    choices: list[ChatCompletionChoice]


class ChatCompletionChunk(_ChatResult):
    object: Literal["chat.completion.chunk"]
    choices: list[ChatCompletionChunkChoice]
