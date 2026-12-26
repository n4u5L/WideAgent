"""Request dictionaries and response models for the OpenAI API."""

import json
from collections.abc import Callable, Iterable, Sequence
from copy import deepcopy
from typing import Any, Literal, Required, TypedDict, cast

from pydantic import BaseModel, Field, PrivateAttr

from ..common import _result, types as _common
from ..common._json import loads
from ..common.types import ApiModel as _BaseModel

Stream = _result.Stream
AsyncStream = _result.AsyncStream
HttpOptions = _common.HttpOptions
ApiError = _common.ApiError
StreamError = _common.StreamError
ResponseLimitError = _common.ResponseLimitError
HttpOptionsInput = _common.HttpOptionsInput
HttpOptionsParam = _common.HttpOptionsParam
HttpRetryOptionsParam = _common.HttpRetryOptionsParam
HttpResponse = _common.HttpResponse
HttpRetryOptions = _common.HttpRetryOptions


class ListModelsParams(TypedDict, total=False):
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
    # Codex presets can include "ultra" and "persistent". Preserve these
    # labels in the catalog but do not forward them as public API efforts.
    # See .reference/codex/codex-rs/protocol/src/openai_models/reasoning_effort.rs
    # https://developers.openai.com/api/docs/models/gpt-6.3-astra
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
    """The available effort levels and summary styles depend on the model."""

    # context selects which available reasoning items the model can reuse.
    # Even "all_turns" cannot restore items omitted from a stateless request.
    # https://developers.openai.com/api/docs/guides/reasoning#preserve-reasoning-across-calls
    context: Literal["auto", "current_turn", "all_turns"] | None
    # GPT-6.3 Astra accepts low, medium, high, xhigh and max as fixed
    # efforts. Other models support different sets of values.
    # https://developers.openai.com/api/docs/guides/reasoning#reasoning-effort
    effort: str | None
    # For persistent reasoning in Responses, omit effort, set
    # reasoning.experimental.persistent.deadline to "24h" and include
    # {"type": "clock"} in tools.
    # https://developers.openai.com/api/docs/guides/persistent-reasoning#using-persistent-reasoning
    experimental: dict[str, Any] | None
    # generate_summary is deprecated. Use summary for new requests.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    generate_summary: Literal["auto", "concise", "detailed"] | None
    mode: str | None
    summary: Literal["auto", "concise", "detailed"] | None


class ResponseTextFormatParam(TypedDict, total=False):
    # "json_object" requests valid JSON. Use "json_schema" with strict=True
    # when the completed answer must also match a specific schema.
    # https://developers.openai.com/api/docs/guides/structured-outputs#structured-outputs-vs-json-mode
    type: Required[str]
    name: str
    description: str
    schema: dict[str, Any]
    strict: bool | None


ResponseTextFormat = ResponseTextFormatParam | type[BaseModel]
_OutputFormat = str | type[BaseModel] | None


class ResponseTextParam(TypedDict, total=False):
    """Supply a wire format or a Pydantic model for strict JSON output."""

    format: ResponseTextFormat | None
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
    format: dict[str, Any]
    tools: Sequence["ResponseToolParam"]
    server_label: str
    server_url: str
    vector_store_ids: list[str]
    execution: Literal["client", "server"]


class ResponseToolReferenceParam(TypedDict, total=False):
    """A named function or custom tool, a hosted tool, or an MCP tool."""

    type: Required[str]
    name: str | None
    server_label: str


class ResponseAllowedToolsParam(TypedDict):
    """Limit this turn's choices without changing the cacheable declarations."""

    type: Literal["allowed_tools"]
    mode: Literal["auto", "required"]
    tools: Sequence[ResponseToolReferenceParam | Callable[..., Any]]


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
ResponseTools = Sequence[ResponseToolParam | Callable[..., Any]]
# "required" lets the model choose one or more tools. Name a function
# to force that call, or use "allowed_tools" to restrict the choices.
# https://developers.openai.com/api/docs/guides/function-calling#tool-choice
ResponseToolChoice = (
    ToolChoiceParam
    | ResponseToolReferenceParam
    | ResponseAllowedToolsParam
    | Callable[..., Any]
)


class _RequestParams(TypedDict, total=False):
    # False limits the model to at most one function call per turn. The
    # application still decides how to execute any calls it receives.
    # https://developers.openai.com/api/docs/guides/function-calling#parallel-function-calling
    parallel_tool_calls: bool | None


class _ResponseContextParams(_RequestParams, total=False):
    # conversation and previous_response_id are mutually exclusive. When
    # chaining by ID, resend instructions on each turn where they apply.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    conversation: str | ResponseConversationParam | None
    instructions: str | None
    previous_response_id: str | None
    reasoning: ReasoningParam | None
    # "auto" can discard the oldest items to fit the context window.
    # For an encrypted replacement, request compaction via context_management.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    truncation: Literal["auto", "disabled"] | None


class CountTokensParams(_ResponseContextParams, total=False):
    """Additional context settings for counting Responses API input tokens."""

    personality: str | None


class CountTokensResponse(_APIResponse):
    """Input token count reported by the Responses API."""

    object: Literal["response.input_tokens"]
    input_tokens: int = Field(ge=0)


class ResponseContextManagementParam(TypedDict, total=False):
    """Use type="compaction" to request automatic server-side compaction."""

    type: Required[str]
    # Crossing this rendered-token threshold triggers compaction within the
    # same response. The server emits an opaque item for subsequent turns.
    # https://developers.openai.com/api/docs/guides/compaction#server-side-compaction
    compact_threshold: int | None


class PromptCacheOptionsParam(TypedDict, total=False):
    # In explicit mode, caching requires a prompt_cache_breakpoint on a
    # supported content block. Place it at the end of the reusable prefix.
    # https://developers.openai.com/api/docs/guides/prompt-caching#how-caching-works
    mode: Literal["implicit", "explicit"]
    ttl: str


class ResponsePromptCacheOptionsParam(PromptCacheOptionsParam, total=False):
    comparison_response_id: str | None
    # A prewarm request prepares the cache without generating an answer.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    prewarm: bool


class ResponsePromptCacheBreakpointParam(TypedDict, total=False):
    mode: Required[Literal["explicit"]]
    # Omit ttl to inherit prompt_cache_options.ttl for this breakpoint.
    # https://developers.openai.com/api/docs/guides/prompt-caching#cache-lifetime
    ttl: str


class _GenerationParams(TypedDict, total=False):
    metadata: dict[str, str] | None
    moderation: dict[str, Any] | None
    # Before GPT-5.6, a stable key helps route requests sharing a prefix.
    # GPT-5.6 and later route automatically and use keys to separate cache
    # accounting. A shared key alone cannot guarantee a hit.
    # https://developers.openai.com/api/docs/guides/prompt-caching#cache-location
    prompt_cache_key: str | None
    # Legacy retention sets a maximum. prompt_cache_options.ttl sets a
    # minimum lifetime independently.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    prompt_cache_retention: Literal["in_memory", "24h"] | None
    safety_identifier: str | None
    service_tier: str | None
    # POST /responses defaults to storing the result for later retrieval.
    # Set store=False explicitly when using stateless replay.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    store: bool | None
    stream_options: dict[str, Any] | None
    temperature: float | None
    top_logprobs: int | None
    top_p: float | None
    user: str | None


class ResponseCreateParams(_GenerationParams, _ResponseContextParams, total=False):
    """Options for POST /responses, including context shared with count_tokens.

    Use store=False for client-managed history. To request encrypted reasoning
    explicitly, include "reasoning.encrypted_content" in include.
    """

    access_programs: dict[str, Any] | None
    background: bool | None
    background_options: dict[str, Any] | None
    context_management: list[ResponseContextManagementParam] | None
    image: dict[str, Any] | None
    # Stateless responses normally include encrypted reasoning by default.
    # https://developers.openai.com/api/docs/guides/reasoning#preserve-reasoning-without-stored-responses
    # For persistent reasoning over stateless HTTP, explicitly include
    # "reasoning.encrypted_content" from the first request. Resend reasoning
    # and tools (including clock) on each continuation.
    # https://developers.openai.com/api/docs/guides/persistent-reasoning#manage-a-deadline-across-requests
    include: list[str] | None
    # Reasoning consumes this budget too. A response can end as "incomplete"
    # before emitting any visible text.
    # https://developers.openai.com/api/docs/guides/reasoning#allocating-space-for-reasoning
    max_output_tokens: int | None
    # This limit counts calls across all built-in tools in one response.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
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
    tool_choice: ToolChoiceParam | None
    tools: list[ChatCompletionToolParam] | None
    verbosity: Literal["low", "medium", "high"] | None
    web_search_options: dict[str, Any] | None


class ResponseContentPart(_BaseModel):
    type: str
    text: str | None = None
    refusal: str | None = None
    annotations: list[dict[str, Any]] | None = None
    logprobs: list[dict[str, Any]] | None = None


class ResponseInputContentParam(TypedDict, total=False):
    """Content blocks for multimodal messages, tool results and history."""

    type: Required[str]
    text: str
    image_url: str | None
    detail: Literal["auto", "low", "high", "original"]
    file_id: str | None
    file_url: str
    file_data: str
    filename: str
    # input_audio belongs in user content. Supply either an audio_url data
    # URL or a file_id. Remote audio URLs are unsupported.
    # For input_video_reference, match video_read.execution and use file_id
    # for server execution or video_id for client execution.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    audio_url: str
    input_audio: dict[str, Any]
    format: dict[str, Any]
    video_id: str
    execution: Literal["client", "server"]
    prompt_cache_breakpoint: ResponsePromptCacheBreakpointParam | None
    refusal: str
    annotations: list[dict[str, Any]]
    logprobs: list[dict[str, Any]] | None


ResponseToolOutput = str | Sequence[ResponseInputContentParam]
_TOOL_CALLS = ("function_call", "custom_tool_call")


class ResponseInputItemParam(TypedDict, total=False):
    """A message, tool interaction or reference supplied to the Responses API."""

    type: str
    id: str
    role: Literal["developer", "system", "user", "assistant"]
    content: str | Sequence[ResponseInputContentParam | ResponseContentPart]
    status: str
    # Resend each assistant message's original phase. Omitting it can degrade
    # performance on gpt-5.3-codex and later models. Leave it off user messages.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    phase: str | None
    call_id: str
    name: str
    # Sent as supplied. Use a JSON string for OpenAI function_call items.
    arguments: str | dict[str, Any]
    input: str
    namespace: str
    caller: dict[str, Any] | None
    output: ResponseToolOutput
    tools: Sequence[ResponseToolParam]
    summary: Sequence[ResponseInputContentParam | ResponseContentPart]
    encrypted_content: str | None


class ResponseOutputItem(_BaseModel):
    _partial: bool = PrivateAttr(default=False)
    type: str
    id: str | None = None
    status: str | None = None
    role: str | None = None
    content: list[ResponseContentPart] | None = None
    # Preserve "commentary" and "final_answer" in saved history. Losing this
    # distinction can make a preamble before a tool call look like the answer.
    # https://developers.openai.com/api/docs/guides/reasoning#phase-parameter
    phase: str | None = None
    # id identifies the output item. Match each tool result to its call by
    # call_id, even when the same function was called more than once.
    # https://developers.openai.com/api/docs/guides/function-calling#handling-function-calls
    call_id: str | None = None
    name: str | None = None
    namespace: str | None = None
    caller: dict[str, Any] | None = None
    arguments: str | dict[str, Any] | None = None
    input: str | None = None
    output: str | list[dict[str, Any]] | dict[str, Any] | None = None
    # A summary is for display. To continue after a tool call, replay the
    # original reasoning item with the call before appending its result.
    # https://developers.openai.com/api/docs/guides/reasoning#keeping-reasoning-items-in-context
    summary: list[ResponseContentPart] | None = None
    encrypted_content: str | None = None

    @property
    def parsed_arguments(self) -> dict[str, Any] | None:
        """Decode a function call on demand, keeping the original JSON for replay."""
        if (
            self.type != "function_call"
            or self._partial
            or self.arguments is None
            or self.status not in (None, "completed")
        ):
            return None
        if isinstance(self.arguments, dict):
            return deepcopy(self.arguments)
        args = loads(self.arguments)
        if not isinstance(args, dict):
            raise TypeError("Function arguments must be a JSON object.")
        return args

    def to_tool_output(
        self, output: ResponseToolOutput | dict[str, Any]
    ) -> ResponseInputItemParam:
        """Pair a caller-provided result with this function or custom tool call.

        Dictionaries are JSON results. Pass a list for multimodal content blocks.
        """
        if self.type not in _TOOL_CALLS or not self.call_id:
            raise ValueError("Expected a function or custom tool call with a call_id.")
        if self._partial or self.status not in (None, "completed"):
            raise ValueError("Wait for the completed tool call before replying.")
        if isinstance(output, dict):
            output = json.dumps(output, ensure_ascii=False, allow_nan=False)
        reply: ResponseInputItemParam = {
            "type": f"{self.type}_output",
            "call_id": self.call_id,
            "output": output,
        }
        if self.caller is not None:
            reply["caller"] = deepcopy(self.caller)
        return reply


# Keep generated items intact when appending response.output to a history.
ResponseInputItem = ResponseInputItemParam | ResponseOutputItem
_ResponseInputValue = str | ResponseInputContentParam | ResponseInputItem
ResponseInput = _ResponseInputValue | Iterable[_ResponseInputValue]


def response_input_items(input: ResponseInput) -> list[ResponseInputItem]:
    """Materialize a reusable history, grouping adjacent bare parts as user input."""
    if isinstance(input, str):
        return [{"role": "user", "content": input}]
    items = [input] if isinstance(input, (dict, BaseModel)) else input
    result: list[ResponseInputItem] = []
    parts: list[ResponseInputContentParam] = []
    for item in items:
        if isinstance(item, str):
            item = ResponseInputContentParam(type="input_text", text=item)
        if isinstance(item, dict) and item.get("type") in (
            "input_text",
            "input_image",
            "input_file",
            "input_audio",
            "input_video_reference",
        ):
            if not parts:
                result.append({"role": "user", "content": parts})
            parts.append(cast(ResponseInputContentParam, item))
        elif isinstance(item, (dict, ResponseOutputItem)):
            parts = []
            result.append(cast(ResponseInputItem, item))
        else:
            raise TypeError(
                "Expected text, content blocks, input items or response.output items."
            )
    return result


def _is_compaction(item: ResponseInputItem) -> bool:
    if isinstance(item, ResponseOutputItem):
        kind, status, data = item.type, item.status, item.encrypted_content
    else:
        kind, status = item.get("type"), item.get("status")
        data = item.get("encrypted_content")
    return (
        kind == "compaction"
        and status in (None, "completed")
        and isinstance(data, str)
        and bool(data.strip())
    )


class ResponseUsage(_BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    input_tokens_details: dict[str, Any] | None = None
    output_tokens_details: dict[str, Any] | None = None

    @property
    def cached_tokens(self) -> int | None:
        return (self.input_tokens_details or {}).get("cached_tokens")

    @property
    def cache_write_tokens(self) -> int | None:
        return (self.input_tokens_details or {}).get("cache_write_tokens")

    @property
    def reasoning_tokens(self) -> int | None:
        return (self.output_tokens_details or {}).get("reasoning_tokens")


class ResponseError(_BaseModel):
    code: str | None = None
    message: str


class Response(_APIResponse):
    """Responses API result, also carried by lifecycle events in a stream."""

    object: Literal["response"]
    id: str
    model: str
    # After compaction a reasoning_deadline item may repeat "activated"
    # with the same UTC cutoff. Compare deadline values to detect renewal.
    # https://developers.openai.com/api/docs/guides/persistent-reasoning#manage-a-deadline-across-requests
    output: list[ResponseOutputItem]
    created_at: float | None = None
    completed_at: float | None = None
    status: str | None = None
    error: ResponseError | None = None
    incomplete_details: dict[str, Any] | None = None
    previous_response_id: str | None = None
    store: bool | None = None
    reasoning: dict[str, Any] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    parallel_tool_calls: bool | None = None
    text: dict[str, Any] | None = None
    prompt_cache_key: str | None = None
    prompt_cache_options: dict[str, Any] | None = None
    prompt_cache_diagnostics: dict[str, Any] | None = None
    usage: ResponseUsage | None = None
    _text_format: _OutputFormat = PrivateAttr(default=None)
    _audio_bytes: bytes | None = PrivateAttr(default=None)
    _audio_transcript: str | None = PrivateAttr(default=None)

    @property
    def audio_bytes(self) -> bytes | None:
        """Decoded response.audio deltas, separate from replayable output items."""
        return self._audio_bytes

    @property
    def audio_transcript(self) -> str | None:
        return self._audio_transcript

    def next_input(
        self,
        history: ResponseInput | None,
        followup: ResponseInput | None = None,
        *,
        compact: bool = False,
    ) -> list[ResponseInputItem]:
        """Build editable input without sharing nested data with the original turn.

        Use the final response for streams. With compact=True the returned list
        can start at the latest encrypted compaction. The original is untouched.
        """
        items = response_input_items(history) if history is not None else []
        # Append all items in order. Rebuilding messages from output_text
        # loses phase, reasoning and tool calls.
        # https://developers.openai.com/api/docs/guides/conversation-state#manually-manage-conversation-state
        items.extend(self.output)
        if compact:
            # Only prune a locally replayed history. Keep the latest compaction
            # and any following configuration_update together. When chaining
            # with previous_response_id, send only new input instead.
            # https://developers.openai.com/api/docs/guides/compaction#server-side-compaction
            for i in range(len(items) - 1, -1, -1):
                if _is_compaction(items[i]):
                    items = items[i:]
                    break
        if followup is not None:
            items.extend(response_input_items(followup))
        return deepcopy(items)

    @property
    def tool_calls(self) -> list[ResponseOutputItem]:
        """Detached calls in output order. Edit next_input() to change replay."""
        # The API supplies both clock_call and clock_call_output. Replay
        # the pair in history without sending another result for that call.
        # https://developers.openai.com/api/docs/guides/persistent-reasoning#read-timing-items
        return [
            item.model_copy(deep=True)
            for item in self.output or ()
            if isinstance(item, ResponseOutputItem) and item.type in _TOOL_CALLS
        ]

    @property
    def reasoning_summary(self) -> str:
        """Join the model's public summary paragraphs, separate from output_text."""
        return "\n".join(
            part.text
            for item in self.output or ()
            if isinstance(item, ResponseOutputItem) and item.type == "reasoning"
            for part in item.summary or ()
            if isinstance(part, ResponseContentPart)
            and part.type == "summary_text"
            and isinstance(part.text, str)
        )

    @property
    def output_parsed(self) -> Any:
        """Parse a completed structured answer on demand.

        Refusals and unfinished answers have no parsed result. Invalid JSON or
        a Pydantic validation error is raised on access, leaving the text intact.
        """
        if self.status not in (None, "completed") or self.error is not None:
            return None
        fmt = self._text_format
        if fmt is None and self.text and isinstance(self.text.get("format"), dict):
            fmt = self.text["format"].get("type")
        if not isinstance(fmt, type) and fmt not in ("json_schema", "json_object"):
            return None
        for item in reversed(self.output or ()):
            # Skip commentary when parsing a final answer. Since phase is
            # optional, also stop at a tool call before reaching its preamble.
            # https://developers.openai.com/api/docs/guides/reasoning#phase-parameter
            if item.type in _TOOL_CALLS:
                return None
            if item.type != "message" or item.phase not in (None, "final_answer"):
                continue
            if item.status not in (None, "completed"):
                return None
            parts = item.content or []
            # A refusal can be a completed message outside the requested schema.
            # https://developers.openai.com/api/docs/guides/structured-outputs#refusals
            if any(part.type == "refusal" for part in parts):
                return None
            text = "".join(
                part.text for part in parts if part.type == "output_text" and part.text
            )
            if not text:
                return None
            data = loads(text)
            if isinstance(fmt, type):
                return fmt.model_validate_json(text)
            return data
        return None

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
    response_id: str | None = None
    response: Response | None = None
    # response.output_item.added may carry partial encrypted_content. For
    # replay use the reasoning item from response.output_item.done or the
    # final response's output. Appending both would duplicate the item.
    # https://developers.openai.com/api/reference/resources/responses/methods/create
    item: ResponseOutputItem | None = None
    item_id: str | None = None
    output_index: int | None = None
    content_index: int | None = None
    summary_index: int | None = None
    annotation_index: int | None = None
    command_index: int | None = None
    command: str | None = None
    annotation: dict[str, Any] | None = None
    logprobs: list[dict[str, Any]] | None = None
    call_id: str | None = None
    name: str | None = None
    usage: ResponseUsage | None = None
    part: ResponseContentPart | None = None
    delta: str | dict[str, Any] | None = None
    text: str | None = None
    arguments: str | None = None
    input: str | None = None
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
    # Both spellings occur in the Chat protocol adapters used by sub2api.
    reasoning_content: str | None = None
    reasoning: str | None = None
    annotations: list[dict[str, Any]] | None = None
    audio: dict[str, Any] | None = None
    function_call: ChatCompletionFunction | None = None
    tool_calls: list[ChatCompletionToolCall] | None = None


class ChatCompletionDelta(_ChatContent):
    role: str | None = None


class ChatCompletionMessage(_ChatContent):
    role: str

    def to_input(self) -> dict[str, Any]:
        """Return an editable request message. Prior audio is referenced by ID."""
        message = self.to_dict()
        message.pop("annotations", None)
        if isinstance(self.audio, dict) and "id" in self.audio:
            message["audio"] = {"id": self.audio["id"]}
        return message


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
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    prompt_tokens_details: dict[str, Any] | None = None
    completion_tokens_details: dict[str, Any] | None = None


class _ChatResult(_APIResponse):
    id: str | None = None
    model: str | None = None
    created: int | None = None
    service_tier: str | None = None
    system_fingerprint: str | None = None
    usage: CompletionUsage | None = None
    moderation: dict[str, Any] | None = None


class ChatCompletion(_ChatResult):
    object: Literal["chat.completion"]
    choices: list[ChatCompletionChoice]


class ChatCompletionChunk(_ChatResult):
    object: Literal["chat.completion.chunk"]
    choices: list[ChatCompletionChunkChoice]
