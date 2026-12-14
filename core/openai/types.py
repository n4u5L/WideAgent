"""Request options and response models for the OpenAI API."""

from collections.abc import Iterable
from typing import Any, Literal

from pydantic import ConfigDict, Field

from ..common import types as _common
from ..common.types import ApiModel as _BaseModel

HttpOptions = _common.HttpOptions
HttpOptionsOrDict = _common.HttpOptionsOrDict
HttpResponse = _common.HttpResponse
HttpRetryOptions = _common.HttpRetryOptions


class GetModelConfig(_BaseModel):
    http_options: HttpOptions | None = None


GetModelConfigOrDict = GetModelConfig | dict[str, Any]


class ListModelsConfig(_BaseModel):
    """Set endpoint="codex" for /backend-api/codex/models.

    client_version and format are query parameters. Either route can return
    a standard list or a catalog, depending on the server.
    """

    http_options: HttpOptions | None = None
    endpoint: Literal["models", "codex"] = "models"
    client_version: str | None = Field(default=None, pattern=r"\S")
    format: Literal["codex"] | None = None


ListModelsConfigOrDict = ListModelsConfig | dict[str, Any]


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


class _CodexMetadata(_BaseModel):
    """Keep extensions when a server publishes a newer catalog schema."""

    model_config = ConfigDict(extra="allow")


class ReasoningEffortPreset(_CodexMetadata):
    effort: str
    description: str | None = None


class ModelServiceTier(_CodexMetadata):
    id: str
    name: str | None = None
    description: str | None = None


class ModelAccessPrograms(_CodexMetadata):
    cyber: list[str] | None = None
    daybreak_availability: str | None = None


class ModelAvailabilityNux(_CodexMetadata):
    message: str | None = None


class ModelInfoUpgrade(_CodexMetadata):
    model: str | None = None
    migration_markdown: str | None = None
    retirement_at: str | None = None


class TruncationPolicy(_CodexMetadata):
    mode: str | None = None
    limit: int | None = None


class GuardianModelPolicy(_CodexMetadata):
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


class ModelMessages(_CodexMetadata):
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


class CodexModel(_CodexMetadata):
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


class ResponseConversationParam(_BaseModel):
    id: str


class Reasoning(_BaseModel):
    context: Literal["auto", "current_turn", "all_turns"] | None = None
    effort: str | None = None
    experimental: dict[str, Any] | None = None
    generate_summary: Literal["auto", "concise", "detailed"] | None = None
    mode: str | None = None
    summary: Literal["auto", "concise", "detailed"] | None = None


class ResponseTextConfig(_BaseModel):
    format: dict[str, Any] | None = None
    verbosity: Literal["low", "medium", "high"] | None = None


ResponseContextInputItemParam = dict[str, Any]
ResponseInput = str | Iterable[ResponseContextInputItemParam]
ResponseContextToolParam = dict[str, Any]
ChatCompletionMessageParam = dict[str, Any]
ChatMessages = Iterable[ChatCompletionMessageParam]
ToolChoice = Literal["none", "auto", "required"] | dict[str, Any]


class _RequestConfig(_BaseModel):
    http_options: HttpOptions | None = None
    parallel_tool_calls: bool | None = None
    tool_choice: ToolChoice | None = None
    tools: list[ResponseContextToolParam] | None = None


class _ResponseContextConfig(_RequestConfig):
    conversation: str | ResponseConversationParam | None = None
    instructions: str | None = None
    previous_response_id: str | None = None
    reasoning: Reasoning | None = None
    text: ResponseTextConfig | None = None
    truncation: Literal["auto", "disabled"] | None = None


class CountTokensConfig(_ResponseContextConfig):
    """Context and tool settings used when counting Responses API input tokens."""

    personality: str | None = Field(default=None, max_length=64)


CountTokensConfigOrDict = CountTokensConfig | dict[str, Any]


class _CountTokensParameters(_BaseModel):
    model: str
    input: str | list[ResponseContextInputItemParam]
    config: CountTokensConfig | None = None


class CountTokensResponse(_APIResponse):
    """Input token count reported by the Responses API."""

    object: Literal["response.input_tokens"]
    input_tokens: int = Field(ge=0)


class _GenerationConfig(_RequestConfig):
    metadata: dict[str, str] | None = None
    moderation: dict[str, Any] | None = None
    prompt_cache_key: str | None = None
    prompt_cache_options: dict[str, Any] | None = None
    prompt_cache_retention: Literal["in_memory", "24h"] | None = None
    safety_identifier: str | None = None
    service_tier: str | None = None
    store: bool | None = None
    stream_options: dict[str, Any] | None = None
    temperature: float | None = None
    top_logprobs: int | None = None
    top_p: float | None = None
    user: str | None = None


class CreateResponseConfig(_GenerationConfig, _ResponseContextConfig):
    """Options for POST /responses, including context shared with count_tokens."""

    access_programs: dict[str, Any] | None = None
    background: bool | None = None
    background_options: dict[str, Any] | None = None
    context_management: list[dict[str, Any]] | None = None
    image: dict[str, Any] | None = None
    include: list[str] | None = None
    max_output_tokens: int | None = None
    max_tool_calls: int | None = None
    prompt: dict[str, Any] | None = None
    storage_routing: dict[str, Any] | None = None


CreateResponseConfigOrDict = CreateResponseConfig | dict[str, Any]


class _CreateResponseParameters(_BaseModel):
    model: str
    input: str | list[ResponseContextInputItemParam] | None = None
    config: CreateResponseConfig | None = None


class CreateChatCompletionConfig(_GenerationConfig):
    """Options for POST /chat/completions."""

    audio: dict[str, Any] | None = None
    frequency_penalty: float | None = None
    function_call: str | dict[str, Any] | None = None
    functions: list[dict[str, Any]] | None = None
    logit_bias: dict[str, int] | None = None
    logprobs: bool | None = None
    max_completion_tokens: int | None = None
    max_tokens: int | None = None
    modalities: list[Literal["text", "audio"]] | None = None
    n: int | None = None
    prediction: dict[str, Any] | None = None
    presence_penalty: float | None = None
    reasoning_effort: str | None = None
    response_format: dict[str, Any] | None = None
    seed: int | None = None
    stop: str | list[str] | None = None
    verbosity: Literal["low", "medium", "high"] | None = None
    web_search_options: dict[str, Any] | None = None


CreateChatCompletionConfigOrDict = CreateChatCompletionConfig | dict[str, Any]


class _CreateChatCompletionParameters(_BaseModel):
    model: str
    messages: list[ChatCompletionMessageParam]
    config: CreateChatCompletionConfig | None = None


class _Output(_BaseModel):
    """Preserve provider-specific fields on generated content and events."""

    model_config = ConfigDict(extra="allow")


class ResponseContentPart(_Output):
    type: str
    text: str | None = None
    refusal: str | None = None
    annotations: list[dict[str, Any]] | None = None
    logprobs: list[dict[str, Any]] | None = None


class ResponseOutputItem(_Output):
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


class ResponseUsage(_Output):
    input_tokens: int
    output_tokens: int
    total_tokens: int
    input_tokens_details: dict[str, Any] | None = None
    output_tokens_details: dict[str, Any] | None = None


class ResponseError(_Output):
    code: str | None = None
    message: str


class Response(_APIResponse, _Output):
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
        return "".join(
            part.text
            for item in self.output
            if item.type == "message"
            for part in item.content or []
            if part.type == "output_text" and part.text is not None
        )


class ResponseStreamEvent(_APIResponse, _Output):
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


class ChatCompletionFunction(_Output):
    name: str | None = None
    arguments: str | None = None


class ChatCompletionToolCall(_Output):
    index: int | None = None
    id: str | None = None
    type: str | None = None
    function: ChatCompletionFunction | None = None
    custom: dict[str, Any] | None = None


class _ChatContent(_Output):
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


class _ChatChoice(_Output):
    index: int
    finish_reason: str | None = None
    logprobs: dict[str, Any] | None = None


class ChatCompletionChoice(_ChatChoice):
    message: ChatCompletionMessage


class ChatCompletionChunkChoice(_ChatChoice):
    delta: ChatCompletionDelta


class CompletionUsage(_Output):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    prompt_tokens_details: dict[str, Any] | None = None
    completion_tokens_details: dict[str, Any] | None = None


class _ChatResult(_APIResponse, _Output):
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
