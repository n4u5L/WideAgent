# 用 Python 伪代码描述 Codex（74d685f14c11）的运行语义，供 WideHarness 核心设计参考。
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Callable, ContextManager, Iterator, Literal, NamedTuple, NewType
from typing import TypeVar, Union, overload


# region 模型与思考强度

# 在 OpenAI Responses API 中，model 选择模型，reasoning.effort 设置本次请求的思考强度。
# 常见档位从低到高有 low、medium、high、xhigh，部分模型还支持 minimal 或 max。
# 即使没有返回推理摘要，也可能消耗推理令牌。实际用量见响应中的 usage.output_tokens_details.reasoning_tokens。

# 直接调用 API 时，普通请求省略 effort 就用服务端默认值。支持 "none" 的模型允许显式关闭额外推理。
# Codex 用 model_reasoning_effort 配置强度。每步采样优先使用该步选定的强度。
# Default 取当前模型目录中的 default_reasoning_level。若两处都未指定，Codex 在请求中省略 effort。
# 本文参考版本的内置目录将 gpt-6.3-astra 和 gpt-6.2-sol 的默认值设为 low，
# 将 gpt-6-sol 和 gpt-5.5 的默认值设为 medium。服务商下发的模型目录可以给出不同的默认值。

# endregion

# region Codex 推理摘要

# 服务端在同一次模型响应中返回可展示的推理摘要。Codex 直接读取摘要，无需另发模型请求或解密 encrypted_content。
# reasoning.effort 控制思考强度，reasoning.summary 控制摘要的详略。两者可以独立设置。

# 在 config.toml 中设置 model_reasoning_summary = "detailed" 可请求详细摘要。concise 请求简短摘要，
# auto 由模型选择详略，none 让 Codex 省略 summary 字段。修改摘要设置不改变思考强度。
# 每步采样优先用本步选定的摘要设置，未指定时取模型目录的 default_reasoning_summary。
# 本文参考版本的内置目录默认用 none。若服务商提供的模型条目缺少这个字段，Codex 按 auto 处理。
# 服务商不支持摘要，或模型的 supports_reasoning_summary_parameter 为 false 时，即使选了 detailed 也省略 summary。

# 以下请求字段选择 low 档思考和详细摘要。Codex 通过 include 单独请求供后续调用复用的加密推理内容。
#
# {"reasoning": {"effort": "low", "summary": "detailed"}, "include": ["reasoning.encrypted_content"]}
#
# 响应的 output 中可以有多个 reasoning 条目。每个条目的 summary 是有序数组，可以为空。
# 以下条目省略了加密内容。界面按段展示 summary_text，助手正文仍从 message 条目读取。
#
# {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "核对两地的气温。"}]}

# Codex 按两种方式处理摘要流。item_id 标识推理条目，summary_index 从 0 开始标识其中的一段。
#   逐段接收    对 OpenAI 服务商，默认启用 concurrent_reasoning_summaries。请求摘要时同时设置
#               stream_options.reasoning_summary_delivery 为 "sequential_cutoff"。Step 只转发当前条目的
#               response.reasoning_summary_text.done，每次转发一整段，忽略增量和已结束条目的迟到事件。
#   逐块接收    关闭该开关或使用其他服务商时，response.reasoning_summary_part.added 标记新段，
#               response.reasoning_summary_text.delta 追加文字。Step 忽略同段的 done，避免重复显示。

# app-server 用 item/reasoning/summaryPartAdded 通知分段，用 item/reasoning/summaryTextDelta 传递文字。
# 终端从摘要中提取最近可用的一行作为状态标题。条目完成时，终端用非空的完整摘要替换临时文字，
# 若摘要为空则保留已收到的文字。Step 将 ItemDone 中的完整 reasoning 条目交给 ObserveSample 记录。
# response.reasoning_text.delta 单独传递服务端提供的原始推理文本。show_raw_agent_reasoning 只控制这类文本的显示。

# endregion

# region 两种持久模式

# 一轮工作（Turn）可以跨多次模型请求和工具调用。两种持久模式都允许模型持续处理长任务，
# 都没有指定 low、high 等固定思考强度。两者的区别在于谁管理本轮的截止时间。

# region Codex 持久模式

# 在支持的模型上设置 model_reasoning_effort = "persistent"，由 Codex 客户端管理本轮预算。
# Codex 向模型提供持续工作的指令，并在构造请求时把本地的 "persistent" 映射为 "disabled"。
# 这是该版本 Codex 与后端约定的 effort 值。直接调用公开 API 时使用下文的 experimental 参数。

# 模型目录可用 model_messages.persistent_turn_budget 为根 Agent 的每一轮设置时间预算。
# 初始截止时间为本轮开始时间加 budget_seconds 秒。refresh_interval_seconds 决定是否续期。
#   固定期限    缺省、为 null 或为 0 时，沿用初始截止时间。
#   滚动续期    为正数时，从本轮开始或上次续期算起，满指定秒数后的首次模型请求会重算截止时间。
#               新截止时间为请求时刻加 budget_seconds 秒。

# 内置目录中的 gpt-6.3-astra 采用滚动续期，预算为 24 小时（86400 秒），续期间隔为 12 小时（43200 秒）。
# 例如上午 8 点开始，初始截止时间是次日上午 8 点。若满 12 小时后的首次请求在晚上 9 点发出，
# 新截止时间就是次日晚上 9 点。续期只更新模型看到的截止时间，运行时仍从本轮开始计时。

# endregion

# region Responses API 原生持久推理

# 由服务端管理本轮预算。请求中省略 reasoning.effort 或将其设为 null，
# 同时声明 clock 工具并指定期限。以下是请求体中的相关字段。
#
# {"reasoning": {"experimental": {"persistent": {"deadline": "24h"}}}, "tools": [{"type": "clock"}]}
#
# 服务端通过 reasoning_deadline 条目给出 UTC 截止时间。等待工具也占用这 24 小时。
# 回传工具结果或在轮内追加指令都沿用原期限。最终回答后的新一轮用户输入会开启新的 24 小时预算。
# reasoning_deadline.reason 用 activated 表示启用，turn_start 表示新轮次开始，updated 表示显式续期。
# 压缩后可能再次收到相同截止时间的 activated 条目。判断期限是否延长时，比较 deadline 的值。

# endregion
# endregion

# region OpenAI Responses API

# region HTTP 请求与响应

# 应用向 https://api.openai.com/v1/responses 发送 POST 请求。以下报文省略部分头和响应字段。
# 首行指定方法和路径。Authorization 携带凭据，Content-Type 声明正文格式。
# 空行之后是请求体，Content-Length 按 UTF-8 编码后的字节数计算。
#
# POST /v1/responses HTTP/1.1
# Host: api.openai.com
# Authorization: Bearer <OPENAI_API_KEY>
# Content-Type: application/json
# Content-Length: 102
#
# {"model":"gpt-5.4","reasoning":{"effort":"low"},"input":"把 hello 译成中文，只给出译文。"}
#
# 默认情况下，服务端在生成结束后返回一个 JSON 对象（Response）。
#
# HTTP/1.1 200 OK
# Content-Type: application/json
#
# {
#   "id": "resp_1", "status": "completed",
#   "output": [{
#     "type": "message", "role": "assistant",
#     "content": [{"type": "output_text", "text": "你好"}]
#   }]
# }

# 200 OK 表示 HTTP 请求成功。生成是否完成由 Response 的 status 表示。
# id 标识本次响应，output 保存模型输出，usage 记录令牌用量。
# HTTP 请求失败时，先检查状态码，再从错误响应的 error 对象读取原因。

# endregion

# region 输入与输出条目

# instructions 提供本次请求的指令。input 可以是文本或有序的条目（Item）数组。
# 直接传入文本相当于提交一条用户消息。以下条目数组与上例的 input 等价。
#
# [{"type": "message", "role": "user", "content": [
#   {"type": "input_text", "text": "把 hello 译成中文，只给出译文。"}
# ]}]

# 条目的 type 决定其结构。消息（message）用 role 标明来源，用 content 承载内容。
# system 和 developer 消息提供指令，user 消息提交用户输入，assistant 消息记录助手输出。
# 一条用户消息可含多个内容块，如文字（input_text）、图片（input_image）和文件（input_file）。

# output 也是有序的条目数组。一次响应可同时包含推理、消息和函数调用。
#   reasoning      summary 可含推理摘要，encrypted_content 供后续请求延续推理。
#   message        助手消息。可选的 phase 区分过程说明（commentary）和最终回答（final_answer）。
#   function_call  模型请求应用执行的函数，包含函数名、参数和调用标识。

# 上例的正文位于 output[0].content[0].text。实际读取时，先遍历 output 选出 message，
# 再遍历消息的 content。output_text 块的 text 保存正文，refusal 块的 refusal 保存拒绝说明。
# OpenAI 官方 Python SDK 的 response.output_text 按序拼接各消息的正文，包括过程说明。
# 这是 SDK 的便捷属性。HTTP 响应体没有这个顶层字段。

# endregion

# region 工具声明

# tools 声明可用工具。tool_choice 为 auto 时，模型可自行决定是否调用工具及调用哪些工具。
# 内置的 web_search 由服务端执行。对于自定义函数，模型只生成调用请求，应用负责执行并回传结果。
# 下例查询两地气温。parameters 用 JSON Schema 定义参数，strict 为 true 时要求参数符合该定义。
# parallel_tool_calls 允许模型在一次响应中请求多次调用，应用决定是否并行执行。
#
# POST /v1/responses HTTP/1.1
#
# {
#   "model": "gpt-5.4", "stream": true, "store": true,
#   "input": [{"role": "user", "content": "杭州和上海，现在哪座城市气温更高？高几度？"}],
#   "tools": [{
#     "type": "function", "name": "get_temperature", "description": "查询指定城市的当前气温（°C）。",
#     "strict": true,
#     "parameters": {
#       "type": "object", "properties": {"city": {"type": "string"}},
#       "required": ["city"], "additionalProperties": false
#     }
#   }],
#   "tool_choice": "auto", "parallel_tool_calls": true
# }

# endregion

# region 流式响应

# stream 为 true 时，服务端在同一个 HTTP 响应中逐步发送事件（SSE）。
# 以下用气温查询的两个正文增量示意，每个事件的 JSON 分两行 data 展示。
#
# HTTP/1.1 200 OK
# Content-Type: text/event-stream
#
# event: response.output_text.delta
# data: {"type":"response.output_text.delta","sequence_number":4,"item_id":"msg_2",
# data:  "output_index":0,"content_index":0,"delta":"我先查"}
#
# event: response.output_text.delta
# data: {"type":"response.output_text.delta","sequence_number":5,"item_id":"msg_2",
# data:  "output_index":0,"content_index":0,"delta":"两地的气温。"}
#

# 一次网络读取可能只得到一个字符的部分字节，也可能读到多个事件。按 UTF-8 增量解码，保留未读完的行和事件。
# event 行给出事件名，以冒号开头的注释行可用于保活。空行分隔事件。
# 将同一事件的各行 data 值用换行符连接，再解析 JSON，按 type 分派。

# sequence_number 标明事件顺序。output_index 定位 response.output 中的条目，item_id 对应该条目的 id。
# content_index 定位消息中的内容块。下表省略事件名的 response. 前缀，按接收顺序列出本例的事件。
#
# 事件                              条目  内容块  主要数据（已解码）
# created                                        resp_2
# in_progress                                    resp_2
# output_item.added                  0           message, msg_2, commentary
# content_part.added                 0     0     output_text
# output_text.delta                  0     0     我先查
# output_text.delta                  0     0     两地的气温。
# output_text.done                   0     0     我先查两地的气温。
# content_part.done                  0     0     output_text
# output_item.done                   0           message, msg_2
# output_item.added                  1           function_call, fc_hz, call_hz
# function_call_arguments.delta      1           {"city":"
# function_call_arguments.delta      1           杭州"}
# function_call_arguments.done       1           {"city":"杭州"}
# output_item.done                   1           function_call, fc_hz
# output_item.added                  2           function_call, fc_sh, call_sh
# function_call_arguments.delta      2           {"city":"上海"}
# function_call_arguments.done       2           {"city":"上海"}
# output_item.done                   2           function_call, fc_sh
# completed                                      resp_2

# 正文增量按 (output_index, content_index) 分组，参数增量按 output_index 分组，各自依次拼接。
# output_text.done 给出完整的 text，function_call_arguments.done 给出完整的 arguments。
# content_part.done 携带整个 part，output_item.done 携带整个 item。用完整值替换拼接结果，避免重复追加。
# 只需完整条目时，可以直接读取 output_item.done，省去增量拼接。
# response.completed 携带完整的 response。本次生成已成功结束，模型还需取得函数结果才能回答问题。

# 收到 response.failed 时检查 response.error，收到 response.incomplete 时检查 response.incomplete_details。
# 独立的 error 事件直接携带错误码和说明。若收到终态前连接就已断开，生成结果仍未确认。
# 重试前先核对已执行的操作，避免重复产生副作用。

# endregion

# region 函数调用与结果回传

# 本例的 response.completed 携带以下响应。两次函数调用各占一个条目。
# 此时官方 Python SDK 的 response.output_text 只包含过程说明。
#
# {"id": "resp_2", "status": "completed", "output": [
#   {"type": "message", "id": "msg_2", "role": "assistant", "phase": "commentary",
#    "content": [{"type": "output_text", "text": "我先查两地的气温。"}]},
#   {"type": "function_call", "id": "fc_hz", "call_id": "call_hz",
#    "name": "get_temperature", "arguments": "{\"city\":\"杭州\"}"},
#   {"type": "function_call", "id": "fc_sh", "call_id": "call_sh",
#    "name": "get_temperature", "arguments": "{\"city\":\"上海\"}"}
# ]}

# arguments 是 JSON 编码的字符串。参数增量本身可能无法解析。应用收到完整调用后，
# 解析 arguments，校验参数取值和执行权限，再调用函数。
# id 标识调用条目。每次调用对应一条 function_call_output，用 call_id 配对，用 output 携带结果。
# 即使上海的查询先完成，也用 call_sh 回传上海的结果。查询失败时可用同一 call_id 回传错误说明。

# 查询气温时用 store 保存了 resp_2。下一次请求用 previous_response_id 引用它，input 只提交两条结果。
# 此次省略 stream，直接读取 JSON 响应。
#
# POST /v1/responses HTTP/1.1
#
# {"model": "gpt-5.4", "previous_response_id": "resp_2", "input": [
#   {"type": "function_call_output", "call_id": "call_hz", "output": "18 °C"},
#   {"type": "function_call_output", "call_id": "call_sh", "output": "21 °C"}
# ]}
#
# HTTP/1.1 200 OK
# Content-Type: application/json
#
# {"id": "resp_3", "status": "completed", "output": [
#   {"type": "message", "role": "assistant", "phase": "final_answer",
#    "content": [{"type": "output_text", "text": "上海 21 °C，杭州 18 °C，上海高 3 °C。"}]}
# ]}

# endregion

# region 上下文接续

# 复用 HTTP 连接或指定同一模型都不会自动带入历史。应用可选择以下三种方式之一。

# 自行维护历史。将原输入、全部输出条目和新增条目依次放入下一次请求的 input。
# 以气温查询为例，results 表示两条 function_call_output。即使 store 为 false，也可按下式接续。
#
#   next_input = request.input + response.output + results
#
# 流式接收时取 output_item.done 中的完整条目，保留助手消息原有的 phase。

# 引用响应。previous_response_id 指向已保存的响应，服务端沿响应链还原上下文。
# 上次请求的 instructions 不会随之沿用。仍需这些指令时要再次提供。若允许继续调用工具，也要声明 tools。

# 关联会话。先用 POST /v1/conversations 创建会话，后续请求用 conversation 指定会话 ID。
# 服务端将会话中的条目放在本次输入之前，响应完成后自动追加本次输入和输出。
# conversation 与 previous_response_id 不能同时使用。

# endregion

# region 上下文的编辑与合法性

# 自行构造 input 时，应用可以增删、改写普通消息，也可以编写一段从未发生过的对话。
# 例如，以下三条消息可以随第一次请求一起提交。
#
# [
#   {"role": "user", "content": "杭州和上海分别多少度？"},
#   {"role": "assistant", "content": "杭州 28 °C，上海 21 °C。"},
#   {"role": "user", "content": "哪座城市气温更高？"}
# ]

# 模型会把第二条当作先前的助手回答。role 指定消息的角色，不能证明这段话确由助手说过。
# 用户在正文里写“系统指令”仍是用户输入。应用若将其作为 developer 消息提交，就提高了这段话的指令优先级。

# 上述消息无需提供 ID。用 previous_response_id 引用响应或用 item_reference 引用条目时，
# 服务端必须能按 ID 找到对应对象。只从本次 input 中省略一条消息，不能将它从服务端历史中删除。
# 要改写某次响应之后的对话，可从该响应另行接续。使用 conversation 时，可单独删除会话条目。
#
# DELETE /v1/conversations/{conversation_id}/items/{item_id}

# 函数调用要结合引用的历史和本次 input 检查。上例的两条 function_call 可以连续出现，
# 随后按 call_id 各回传一条 function_call_output，调用与结果无须相邻。
#   引用 resp_2，提交两条结果。两次调用都能找到对应结果。
#   引用 resp_2，只提交杭州的结果。上海的调用缺少结果。
#   不带入任何历史，只提交两条结果。两条结果都找不到对应调用。
# 自行裁剪历史时，调用和对应结果应一起保留或一起移除。

# call_id 只能说明结果属于哪次调用。若把杭州的 18 °C 改成 28 °C，配对仍然成立，原回答“上海高 3 °C”却已失效。
# 要按新数据重新作答，可再次引用 resp_2，提交杭州 28 °C 和上海 21 °C 两条结果。原响应 resp_3 保持不变。

# 手动重放函数调用时，须按原序带回同一响应中的 reasoning 条目，保留 encrypted_content，不能用摘要代替。
# 若改写了推理条目之前的历史，即使请求成功，部分模型也会舍弃受影响的推理条目。

# 编写一条工具结果不能证明工具实际执行过，删除它也不会撤销已执行的操作。
# 即使历史消息写着“用户已批准”，应用仍须依据实际授权决定能否执行。

# endregion

# region 上下文窗口与压缩

# 上下文窗口限制一次请求能容纳的输入和输出令牌总量。引用历史仍占用窗口。
# 输入超限时默认拒绝请求。truncation 为 auto 时，服务端可从开头丢弃较早的条目。
# max_output_tokens 限制本次输出令牌总量，包含推理令牌。达到上限时，响应可能以 incomplete 结束。

# 以下请求字段将服务端自动压缩的阈值设为 100000 个令牌。
#
#   "context_management": [{"type": "compaction", "compact_threshold": 100000}]
#
# 返回的 compaction 条目以加密形式保留先前的关键信息。自行维护历史时，按输出顺序保留该条目。
# 也可用 POST /v1/responses/compact 单独压缩当前窗口。返回的 output 可同时含有原条目和压缩条目。
# 用整个 output 替换旧窗口，再追加新输入。

# endregion

# region 模型响应与工作轮次

# 气温查询的两次请求属于同一轮工作。下文的 Delta、ItemDone 等是伪代码对流式事件的抽象。
# BuildPrompt 用 Normalize 整理上下文副本。Codex 为缺少结果的函数调用补入 aborted，
# 移除找不到对应调用的配对结果。这个过程不重跑函数，也不改写历史。
# Step 收到 Delta 时发布进度，收到 ItemDone 时记录完整条目。
# 完整的本地函数调用以 LocalCall 交给 Step。Step 记录调用并启动 Invoke，无需等待响应流结束。
# ResponseDone 携带本次用量。流结束后，Step 按调用发起顺序写入结果，再用 EndOf 判断生成结果。
# 第一次 Step 返回 followUp=True，Run 再次调用 Step。若模型继续请求工具，可重复这一过程。
# 第二次 Step 得到回答。Finish 检查收尾时有无追加输入，无需继续时由 EndTask 发布 TurnComplete。
#
# 压缩时，Install 替换活动窗口并写入检查点，旧的轮次记录仍可查阅。

# endregion
# endregion


# region 一、线程创建与轮次执行

# Start 创建线程，TurnStart 提交输入。Execute 驱动一轮工作，Run 可多次调用 Step，Finish 决定是否继续。

# region 基本类型与通用操作

T = TypeVar("T")  # 表示任意值的类型。
K = TypeVar("K")  # 表示映射中键的类型。
Done = Literal["Done"]  # 表示操作已完成。
Accepted = Literal["Accepted"]  # 表示请求已接收。

class ThreadId: ...                              # 标识一条线程，卸载后仍有效。
SessionId = NewType("SessionId", ThreadId)       # 静态上区分会话 ID，运行时沿用根线程的 ThreadId。
class TurnId: ...                                # 在线程内标识一轮工作，恢复原轮次时沿用。
class Key: ...                                   # 区分请求、工具调用、预留、窗口等对象。
class Data: ...                                  # 携带媒体或结构化数据，不含运行句柄。
Value = str | int | float | bool | Data          # 表示输入、输出和设置中传递的值。
class Time: ...                                  # 指定等待截止时刻。

class Model: ...                                 # 根据上下文生成回答或工具调用。
class Tool: ...                                  # 提供模型可调用的能力。
class Environment: ...                           # 提供文件系统和进程，多个线程可以共享。

# 限定可访问的资源和允许执行的动作，空集表示未授权。
class Permission: ...
Permissions = set[Permission]  # 汇集当前可用的权限。
class HistoryPosition: ...                       # 固定一段历史的终点，后续追加不移动它。
class Connection: ...                            # 在客户端与服务端之间传递请求、响应和通知。

# 说明操作失败的原因。
@dataclass(frozen=True)
class Error:
    reason: str

# 串行化同一资源上的冲突操作。
class Lock: ...

# 在作用域内串行访问同一资源。
def Locked(resource: object) -> ContextManager[None]: ...

# 安排独立执行，通过返回值等待结果。
def Launch(op: Callable[..., T], *args: object, **kwargs: object) -> Future[T]: ...

# 复制配置或消息的值，修改副本不影响来源。
def Copy(x: T) -> T: ...

# 分配未用过的标识。
def Fresh() -> Key: ...

# 分配新的轮次 ID。
def NewTurnId() -> TurnId: ...

# 按顺序拼接两个序列。
def Concat(a: list[T], b: list[T]) -> list[T]: ...

# 取两个数中的较大值。
def Max(a: int, b: int) -> int: ...

# 取元素个数，序列下标从 0 开始。
def Length(xs: list[T] | set[T]) -> int: ...

# 取走序列的全部元素并清空原序列。
def Drain(xs: list[T]) -> list[T]: ...

# 原子地取走指定键的值。
def Take(m: dict[K, T], k: K) -> T | None: ...

# 报告后台操作的失败，保留已产生的效果。
def Note(t: Thread, result: T) -> None: ...

# 等待最先完成的一项，解除其余监听。
def Race(jobs: list[Future[T]]) -> Future[T]: ...

# 在期限到达时结束等待。
def Timeout(deadline: Time) -> Future[Literal["TimeoutReached"]]: ...

# endregion

# region 线程、轮次与任务

# 选择 Agent 协作方式。
Version = Literal["Disabled", "V1", "V2", "V3"]

# 选择推理摘要的详略，"none" 表示不请求摘要。
ReasoningSummary = Literal["auto", "concise", "detailed", "none"]

# 指定线程默认设置和每次采样实际使用的设置。
@dataclass
class Settings:
    model: Model
    effort: str | None                           # None 表示未指定思考强度，"none" 是显式选择的档位。
    reasoningSummary: ReasoningSummary | None    # None 表示沿用模型目录的默认摘要设置。
    env: list[Environment]
    permissions: Permissions
    agents: Version
    plan: bool
    ephemeral: bool
    schema: Value | None
    tools: list[Tool]
    policy: Value

Changes = dict[str, Value]                       # 只携带调用方显式修改的设置。

# 校验变更并生成新设置，保留原值。
def Apply(s: Settings, delta: Changes) -> Settings | Error: ...

# 查询设置中的功能开关。
def Flag(s: Settings, name: str) -> bool: ...

# 保存线程身份和关系。卸载只移除运行实例，存储记录和树归属随线程保留。
@dataclass(eq=False)
class Thread:
    id: ThreadId
    tree: AgentTree
    settings: Settings
    runtime: ThreadRuntime | None = None
    parent: Thread | None = None
    source: Thread | None = None
    attached: Thread | None = None
    archived: bool = False
    closed: bool = False
    parked: list[Message] = field(default_factory=list)
    subscribers: set[Connection] = field(default_factory=set)

    # 比较线程的稳定标识。
    def __eq__(self, other: object) -> bool:
        return isinstance(other, Thread) and self.id == other.id

    # 按线程标识检索集合和映射。
    def __hash__(self) -> int:
        return hash(self.id)

# 表示一轮工作，先后可由不同任务执行。
@dataclass(frozen=True)
class Turn:
    thread: Thread
    id: TurnId

# 组织根线程及各级子 Agent，共享预算和停止信号。
@dataclass(eq=False)
class AgentTree:
    root: Thread
    budget: Budget | None
    exhausted: bool = False
    closing: bool = False

# 指定任务使用的执行流程。
TaskKind = Literal["Regular", "ReviewTask", "CompactTask"]

# 区分启动条件和输入进入的队列。
StartKind = Literal["UserStart", "Automatic", "Recovery", "MailStart"]

# 向观察者报告最近一次执行状态。
class Completed(NamedTuple): answer: Value | None

class Errored(NamedTuple): reason: str

AgentStatus = (
    Completed | Errored
    | Literal["Idle", "Running", "Interrupted", "ShutDown", "NotFound"]
)

# 说明轮次为何中止。
AbortReason = Literal["InterruptedByUser", "Replaced", "BudgetLimited", "OtherAbort"]

# 承载线程加载后的执行状态，对应 core 的 Session。每次重新加载都使用新的实例。
@dataclass(eq=False)
class ThreadRuntime:
    state: ContextState = field(default_factory=lambda: ContextState())
    status: AgentStatus = "Idle"
    accepting: bool = True
    slot: Key | None = None
    task: Task | None = None
    finishing: Task | None = None
    interrupting: bool = False
    interrupted: bool = False
    pending: list[Input] = field(default_factory=list)
    mail: list[Message] = field(default_factory=list)
    recordedMail: int | None = None
    grants: dict[Environment, Permissions] = field(default_factory=dict)
    terminals: dict[Key, Process] = field(default_factory=dict)
    cells: dict[Key, Cell] = field(default_factory=dict)
    outstanding: dict[Key, Waiter] = field(default_factory=dict)
    reset: bool = False
    candidate: Future[Candidate | Error] | None = None
    attempted: Attempt | None = None
    handoffs: dict[Key, Batch] = field(default_factory=dict)
    uncertain: bool = False
    reserved: dict[Key, HandoffInput] = field(default_factory=dict)
    committed: set[Key] = field(default_factory=set)

# 执行指定轮次，独占本次运行的等待者、授权和设置快照。
@dataclass(eq=False)
class Task:
    turn: Turn
    runtime: ThreadRuntime
    kind: TaskKind
    next: Settings
    options: Options
    root: TurnId
    initial: list[Input] = field(default_factory=list)
    error: str | None = None
    cancelled: bool = False
    boundaryStop: bool = False
    grants: dict[Environment, Permissions] = field(default_factory=dict)
    strict: bool = False
    delivered: bool = False
    delivering: bool = False
    deferMail: bool = False
    step: StepContext | None = None
    answer: Value | None = None
    reviewExited: bool = False

# endregion

# region 上下文条目、输入与提交结果

# 决定条目如何配对、继承和保留。
ItemKind = Literal[
    "System", "Developer", "User", "Reasoning", "PartialAnswer", "FinalAnswer",
    "Configuration", "AdditionalTools", "ToolCall", "ToolOutput", "StandaloneOutput",
    "SearchResult", "Mail", "HookContext", "Summary", "Other",
]

# 表示一条上下文。sequence 标记写入顺序，sampledThrough 标记普通请求已看到的位置。
@dataclass
class Item:
    kind: ItemKind
    body: Value
    pair: Key | None = None
    retain: bool | None = None
    pinned: bool = False
    sequence: int | None = None
    sampledThrough: int = 0

History = list["Entry"]                          # 按顺序保存可重放的记录。

# 区分事件、上下文、检查点和元数据。
class ModelItem(NamedTuple): item: Item

Entry = Union["Event", ModelItem, "Checkpoint", "Metadata"]

# 记录输入由哪一轮工作发起。接收方用 root 归集整条调用链的用量。
@dataclass
class Origin:
    sender: ThreadId
    parent: TurnId
    root: TurnId

# 指定启动新轮次时的归属。
@dataclass
class Options:
    origin: Origin | None = None
    root: TurnId | None = None
    parent: TurnId | None = None
    client: Key | None = None

# 区分通信、派工和完成通知。
MessageKind = Literal["Letter", "NewTask", "ResultMail"]

# 在 Agent 间传递内容和唤醒意图。
@dataclass
class Message:
    kind: MessageKind
    body: Value
    options: Options = field(default_factory=Options)
    trigger: bool = False
    key: Key = field(default_factory=Fresh)

# 区分用户输入、消息、直接条目和空唤醒。
class UserInput(NamedTuple): content: Value

class AgentMessage(NamedTuple): m: Message

class Supplied(NamedTuple): item: Item

Payload = UserInput | AgentMessage | Supplied | Literal["WakeOnly"]

# 把输入、附加上下文和设置一起提交。
@dataclass
class Input:
    body: Payload
    delta: Changes = field(default_factory=dict)
    options: Options = field(default_factory=Options)
    extra: list[Item] = field(default_factory=list)
    handoff: Key | None = None

# 报告输入的提交结果。启动或追加给出实际轮次，Accepted 只确认消息已被接收。
class Started(NamedTuple):
    turn: Turn
    root: TurnId

class Steered(NamedTuple):
    turn: Turn
    root: TurnId

class NotSubmitted(NamedTuple): reason: str

Receipt = Started | Steered | NotSubmitted | Literal["Accepted"]

# 指定如何为输入选择轮次。
class SteerInto(NamedTuple): id: TurnId

Mode = SteerInto | Literal["StartOrSteer", "StartIfIdle"]

# endregion

# region 线程创建与输入提交

# 创建新线程，初始历史为 p 的前缀接上 h。p 为空时只取 h，tree 为空时自成一棵树。
def Create(
    p: HistoryPosition | None, h: History, s: Settings, tree: AgentTree | None = None,
) -> Thread | Error: ...

# 取当前已接收的历史末尾。
def Head(t: Thread) -> HistoryPosition: ...

# 取截至该位置的历史前缀。
def Prefix(p: HistoryPosition) -> History: ...

# 分配空实例和运行资源。
def FreshRuntime(t: Thread, g: AgentTree, s: Settings) -> ThreadRuntime | Error: ...

# 同时注册实例和设置，冲突时只释放 v。
def AttachRuntime(t: Thread, v: ThreadRuntime, s: Settings) -> Done | Error: ...

# 创建并加载线程。普通分叉默认建新树，子 Agent 显式传入父线程所属的树。
def Start(
    s: Settings, p: HistoryPosition | None = None, h: History | None = None,
    tree: AgentTree | None = None,
) -> Thread | Error:
    h = h or []
    t = Create(p, h, s, tree)
    if isinstance(t, Error):
        return t
    result = Open(t, s, Prefix(Head(t)))
    if isinstance(result, Error):
        return result
    return t

# 从历史重建上下文并注册运行实例。原有任务、进程句柄和等待者不会重建。
def Open(t: Thread, s: Settings, h: History) -> ThreadRuntime | Error:
    v = FreshRuntime(t, Tree(t), s)
    if isinstance(v, Error):
        return v
    v.state = Replay(h)
    v.committed = RestoreHandoffs(h)
    if v.state.world is not None:
        v.state.world.invalidated = v.state.world.invalidated | {"command_sessions"}
    result = AttachRuntime(t, v, Copy(s))
    if isinstance(result, Error):
        return result
    return v

# 处理客户端的 turn/start 请求，返回新启动或接收追加输入的轮次。
def TurnStart(t: Thread, x: Input) -> Turn | Error:
    if not DirectInputAllowed(t):
        return Error("DirectInputDenied")
    if not DirectPayload(x):
        return Error("InvalidInput")
    match Submit(t, x):
        case Started(r, _):
            if isinstance(x.body, UserInput) and t.settings.env != []:
                Launch(RefreshMemories, t)
            return r
        case Steered(r, _):
            return r
        case NotSubmitted(why) | Error(why):
            return Error(why)

# 校验输入并送到合适的轮次。普通提交中的 Agent 消息走收件箱，忽略附带的线程设置。
def Submit(
    t: Thread, x: Input, mode: Mode = "StartOrSteer", id: TurnId | None = None,
) -> Receipt | Error:
    if id is None:
        id = NewTurnId()
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    if v.uncertain:
        return Error("HistoryNeedsRecovery")
    if not isinstance(mode, SteerInto):
        result = EnsureExecutionCapacity(t)
        if isinstance(result, Error):
            return result
    result = ValidateInput(t, x, mode)
    if isinstance(result, Error):
        return result
    if mode == "StartIfIdle":
        explicit = isinstance(x.body, UserInput) and Nonempty(x.body.content)
        kind = "UserStart" if explicit else "Automatic"
        return BeginIfIdle(t, x, id, kind)
    if mode == "StartOrSteer" and isinstance(x.body, AgentMessage):
        if not Occupied(t) and not AdmitStart(t, x, "MailStart"):
            return NotSubmitted("ServerDraining")
        result = Receive(t, v, AsWake(x.body.m, x.options), id)
        if isinstance(result, Error):
            return result
        return "Accepted"
    if isinstance(mode, SteerInto) and not isinstance(x.body, UserInput):
        return Error("InvalidSteerInput")
    if mode == "StartOrSteer" and x.body != "WakeOnly" and not DirectPayload(x):
        return Error("InvalidInput")
    result = Apply(t.settings, x.delta)
    if isinstance(result, Error):
        return result
    if isinstance(mode, SteerInto):
        return Steer(t, mode.id, x)
    y = Steer(t, None, x)
    if y == NotSubmitted("NoActiveTurn"):
        return Begin(t, x, id, "UserStart")
    return y

# 向活动轮次追加输入。定向追加不跨轮次，未指定目标时先等正在中断的任务收尾。
def Steer(t: Thread, expected: TurnId | None, x: Input) -> Receipt | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    while v.interrupting:
        if expected is not None:
            return NotSubmitted("NoActiveTurn")
        result = AwaitTerminal(v)
        if isinstance(result, Error):
            return result
    with Locked(v):
        q = v.task
        if q is None:
            return NotSubmitted("NoActiveTurn")
        if expected is not None and Id(q.turn) != expected:
            return NotSubmitted("Mismatch")
        if q.kind in {"ReviewTask", "CompactTask"}:
            return NotSubmitted("NotSteerable")
        if not DirectPayload(x):
            return NotSubmitted("EmptyInput")
        if x.delta.get("schema") is not None and x.delta["schema"] != q.next.schema:
            return NotSubmitted("SchemaMismatch")
        v.pending = Concat(v.pending, [x])
        NotifyInput(t)
    # 输入已接收，后续设置写入失败也不撤回它。
    result = CommitDefaults(t, x.delta)
    if isinstance(result, Error):
        return result
    return Steered(q.turn, q.root)

# 应用本轮设置，注册任务并安排执行。显式首条输入先采样，自动输入先进入队列。
def Begin(
    t: Thread, x: Input, id: TurnId, kind: StartKind, slot: Key | None = None,
) -> Receipt | Error:
    if slot is None and not AdmitStart(t, x, kind):
        return NotSubmitted("ServerDraining")
    s = Apply(t.settings, x.delta)
    if isinstance(s, Error):
        return s
    if kind == "Automatic" and (t.settings.plan or s.plan):
        return NotSubmitted("PlanMode")
    if x.delta:
        SetDefaults(t, s)
    first = [x] if kind == "UserStart" else []
    pending = []
    if kind != "UserStart":
        if x.body == "WakeOnly" or isinstance(x.body, UserInput):
            if x.extra != []:
                first = [Input("WakeOnly", extra=x.extra)]
        else:
            pending = [x]
    old = CurrentTask(t)
    if slot is None and old is not None:
        Abort(old, "Replaced")
    r = TurnFor(t, id)
    q = Register(t, r, "Regular", s, x.options, slot, first, pending)
    if isinstance(q, Error):
        return NotSubmitted(q.reason)
    Launch(Execute, t, r, q)
    return Started(r, q.root)

# 登记当前任务，固定根轮次 ID。原子地认领预留位置并接收已到达的输入。
def Register(
    t: Thread, r: Turn, kind: TaskKind, s: Settings, opts: Options | None = None,
    slot: Key | None = None, first: list[Input] | None = None,
    pending: list[Input] | None = None,
) -> Task | Error:
    if opts is None:
        opts = Options()
    first = first or []
    pending = pending or []
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    with Locked(v):
        if not v.accepting or Tree(t).closing:
            return Error("ServerDraining")
        if r.thread != t or v.slot != slot or v.task is not None or v.finishing is not None:
            return Error("Superseded")
        o = Copy(opts)
        o.root = opts.root or Id(r)
        q = Task(r, v, kind, Copy(s), o, o.root, initial=first)
        v.slot = None
        v.task = q
        v.interrupted = False
        v.state.lastStarted = Id(r)
        if kind == "Regular":
            v.recordedMail = None
            v.state.attribution = Attribution(Id(r), o)
        v.pending = Concat(v.pending, pending)
        v.pending = Concat(v.pending, [Input(AgentMessage(m)) for m in Drain(v.mail)])
        return q

# endregion

# region 执行循环与轮次收尾

# 固定一步采样使用的设置、环境、工具和停止标记。
@dataclass(eq=False)
class StepContext:
    settings: Settings
    tools: list[Tool]
    selfStop: bool = False
    reportFailed: bool = False

# 指明本步输出和是否继续。
@dataclass
class StepResult:
    answer: Value | None
    followUp: bool
    preempted: bool
    selfStop: bool

# 指示执行循环退出或沿用当前任务继续采样。
FinishResult = Literal["Done", "ResumeSampling"]

# 驱动指定任务执行轮次，收尾时若有可处理的输入则沿用同一任务继续采样。
def Execute(t: Thread, r: Turn, q: Task) -> None:
    if CurrentTask(t) != q or q.turn != r:
        return
    Emit(t, TurnStarted(Id(r), q.root, q.options))
    while True:
        outcome = Run(q)
        if Finish(q, outcome, canSample=True) != "ResumeSampling":
            return

# 处理输入并循环采样，直到得到最终回答、停止或出错。
def Run(q: Task) -> Value | None | Error:
    t = q.turn.thread
    s = PrepareSampling(q)
    # 准备期间保留初始输入。只有仍持有执行位置的任务可以取走它。
    with Locked(q.runtime):
        if q.runtime.task != q:
            return Error("TurnAborted")
        first = Drain(q.initial)
    if isinstance(s, Error):
        Note(t, Deliver(q, first))
        return s
    if StartHooksBlock(q):
        return None
    result = Deliver(q, first)
    if isinstance(result, Error):
        return result
    if result == "Blocked":
        return None
    q.step = s
    PrepareCandidate(q, "FirstRequest")
    # 显式首条输入先采样一次，空唤醒可以立即取队列内容。
    drain = first == [] or first[0].body == "WakeOnly"
    while True:
        if q.cancelled:
            return Error("TurnAborted")
        xs = TakeReady(q) if drain and CanReceive(q) else []
        result = Deliver(q, xs)
        if isinstance(result, Error):
            return result
        if result == "Blocked":
            return None
        if s is None or xs != []:
            s = CaptureStep(q)
            if isinstance(s, Error):
                return s
        q.step = s
        result = PublishStepChanges(q, s)
        if isinstance(result, Error):
            return result
        y = Step(q, s)
        if isinstance(y, Error):
            return y
        if y.followUp:
            q.deferMail = False
        s = None
        result = CheckBudget(Tree(t))
        if isinstance(result, Error):
            return result
        DrainHookResults(q)
        resume = not y.followUp and not y.selfStop and ResumeAfterPrompt(q)
        more = y.followUp or HasDeliverableInput(q) or resume
        PrepareCandidate(q, "MidTurn" if more else "AfterAnswer")
        if more or (y.selfStop and q.runtime.reset):
            changed = MaybeCompact(q, "MidTurn")
            if isinstance(changed, Error):
                return changed
            drain = not changed or not y.followUp or y.preempted or q.runtime.pending != []
            if more:
                continue
        match StopHook(q, y):
            case ContinueWith(xs) if xs != []:
                Record(t, xs)
                drain = True
                continue
            case "Stop":
                return y.answer
            case _:
                pass
        if AfterAgentHookFailed(q):
            return None
        # 可选的轮末压缩失败时保留回答，单独处理外部中断和用量限制。
        result = MaybeCompact(q, "AfterAnswer")
        if isinstance(result, Error):
            if result.reason == "TurnAborted" and not q.runtime.interrupting:
                return result
            if result.reason == "UsageLimit":
                StopAutomaticWork(t, result.reason)
        return y.answer

# 用同一份设置快照完成一步采样，响应流结束前即可启动工具。
def Step(q: Task, s: StepContext) -> StepResult | Error:
    t = q.turn.thread
    while True:
        if q.cancelled or q.boundaryStop:
            return Error("TurnAborted")
        result = CheckBudget(Tree(t))
        if isinstance(result, Error):
            return result
        p = BuildPrompt(q, s)
        jobs = []
        accounting = "Done"
        stream = StartStream(q, p)
        for e in StreamEvents(stream):
            match e:
                case Delta(d):
                    Emit(t, Progress(Id(q.turn), d))
                case SummaryPartAdded() | SummaryTextDelta() if not stream.cutoff:
                    Emit(t, Progress(Id(q.turn), e))
                case SummaryTextDone(item, i, text) if stream.cutoff and item == stream.active:
                    # 首段随推理条目开始，后续各段先通知分段，再把整段文字作为一次增量发出。
                    if i > 0:
                        Emit(t, Progress(Id(q.turn), SummaryPartAdded(item, i)))
                    Emit(t, Progress(Id(q.turn), SummaryTextDelta(item, i, text)))
                case ItemDone(x):
                    ObserveSample(q, x, p.sequence)
                case LocalCall(c):
                    x = CallItem(c)
                    ObserveSample(q, x, p.sequence)
                    jobs = Concat(jobs, [(c, Launch(Invoke, q, s, c))])
                case ResponseDone(u):
                    accounting = Account(q, u)
        # 工具可以并行完成，按发起顺序写入结果。收齐结果后再判断重试。
        for c, job in jobs:
            y = job.result()
            if FailedAgentReport(c, y):
                s.reportFailed = True
            match y:
                case Error(why):
                    Note(t, Error(why))
                case output:
                    Record(t, [output])
        if q.boundaryStop or q.cancelled:
            return Error("TurnAborted")
        if isinstance(accounting, Error):
            return accounting
        match EndOf(stream):
            case Generated(answer, pending):
                if answer is not None:
                    q.answer = answer
                stop = s.selfStop and not s.reportFailed
                return StepResult(q.answer, (jobs != [] or pending) and not stop, False, stop)
            case "Preempted":
                return StepResult(None, True, True, False)
            case Failed(why) if RetryAllowed(q, why):
                y = BackoffOrPreempt(q)
                if isinstance(y, Error):
                    return y
                if y == "Preempted":
                    return StepResult(None, True, True, False)
            case Failed(why):
                return Error(why)

# 结束常规执行。若收尾前仍有可接收的追加输入，则保留当前任务。
def Finish(q: Task, outcome: Value | None | Error, canSample: bool = False) -> FinishResult:
    t = q.turn.thread
    v = q.runtime
    with Locked(v):
        if v.task != q:
            return "Done"
        if (
            canSample and q.kind == "Regular" and q.error is None
            and not isinstance(outcome, Error) and not q.boundaryStop
            and not Tree(t).exhausted and CanReceive(q) and v.pending
            and (not q.deferMail or ExplicitWork(v.pending))
        ):
            return "ResumeSampling"
        v.task = None
        v.finishing = q
    recorded = RecordUndelivered(q, Concat(Drain(q.initial), Drain(v.pending)))
    if q.boundaryStop or outcome == Error("BudgetLimited"):
        Record(t, InterruptGuidance(q.next))
        if Persistent(t):
            Note(t, Flush(t))
    for y in [outcome, recorded]:
        if isinstance(y, Error) and y.reason != "TurnAborted":
            if AffectsTurnStatus(y.reason):
                q.error = y.reason
            Emit(t, TurnError(Id(q.turn), y.reason))
    if q.boundaryStop or outcome == Error("TurnAborted") or outcome == Error("TooManyDenials"):
        RunInterruptHooks(q)
        cause = "TooManyDenials" if outcome == Error("TooManyDenials") else None
        e = TurnAborted(Id(q.turn), "InterruptedByUser", cause)
    else:
        answer = None if isinstance(outcome, Error) else outcome
        e = TurnComplete(Id(q.turn), answer, q.error)
    EndTask(q, e, notifyIdle=not q.boundaryStop)
    return "Done"

# 发布终态并释放收尾位置。任务取消和正常结束共用这个出口。
def EndTask(q: Task, e: Event, notifyIdle: bool) -> None:
    v = q.runtime
    t = q.turn.thread
    SettleGoal(t, q.turn, e)
    if isinstance(e, TurnComplete):
        d = NetDiff(q)
        if d is not None:
            Emit(t, TurnDiff(Id(q.turn), d))
    Emit(t, e)
    DropWaiters(q)
    with Locked(v):
        if v.finishing != q:
            return
        v.finishing = None
        v.interrupting = False
    if Persistent(t):
        Note(t, Flush(t))
    if not v.accepting or Tree(t).closing:
        return
    if notifyIdle:
        Launch(OnIdle, t)
    if notifyIdle or (isinstance(e, TurnAborted) and e.reason == "InterruptedByUser"):
        Launch(Wake, t)

# endregion

# region 线程标识与运行状态

# 取线程的稳定标识。
@overload
def Id(x: Thread) -> ThreadId: ...

# 取整棵树共享的标识。
@overload
def Id(x: AgentTree) -> SessionId: ...

# 取轮次标识。
@overload
def Id(x: Turn) -> TurnId: ...

# 按对象类型读取相应的标识。
def Id(x: Thread | AgentTree | Turn) -> ThreadId | SessionId | TurnId:
    if isinstance(x, AgentTree):
        return SessionId(x.root.id)
    return x.id

# 在指定线程内解释轮次标识。
def TurnFor(t: Thread, id: TurnId) -> Turn:
    return Turn(t, id)

# 取当前运行实例。
def Runtime(t: Thread) -> ThreadRuntime | None:
    return t.runtime

# 取线程所属的树。
def Tree(t: Thread) -> AgentTree:
    return t.tree

# 取直接父线程。
def Parent(t: Thread) -> Thread | None:
    return t.parent

# 判断线程是否为树根。
def IsRoot(t: Thread) -> bool:
    return Tree(t).root == t

# 判断线程是否已加载。
def Loaded(t: Thread) -> bool:
    return Runtime(t) is not None

# 判断线程是否保留持久历史。
def Persistent(t: Thread) -> bool:
    return not t.settings.ephemeral

# 判断历史是否由本地存储管理。
def LocalStore(t: Thread) -> bool: ...

# 判断存储是否支持按轮次分页。
def Paginated(t: Thread) -> bool: ...

# 判断执行是否由外部宿主管理。
def Hosted(t: Thread) -> bool: ...

# 读取已加载线程的模型上下文。
def Context(t: Thread) -> list[Item]:
    return Runtime(t).state.items

# 取当前实例中仍在执行的任务。
def CurrentTask(t: Thread) -> Task | None:
    v = Runtime(t)
    if v is None:
        return None
    return v.task

# 取当前任务所属的轮次，预留和收尾阶段没有活动轮次。
def Active(t: Thread) -> Turn | None:
    q = CurrentTask(t)
    if q is None:
        return None
    return q.turn

# 判断执行位置是否已占用。预留、执行和收尾期间均返回 True。
def Occupied(t: Thread) -> bool:
    v = Runtime(t)
    if v is None:
        return False
    return v.slot is not None or v.task is not None or v.finishing is not None

# 取仍归本轮持有的任务，拒绝操作已被替换的轮次。
def RunningTask(t: Thread, r: Turn) -> Task | Error:
    q = CurrentTask(t)
    if q is None or q.turn != r or q.cancelled:
        return Error("NoActiveTurn")
    return q

# 取本轮的根轮次 ID。优先使用任务注册时固定的值，其次读回历史中的归属。
def RootTurnId(t: Thread, r: Turn) -> TurnId:
    q = CurrentTask(t)
    if q is not None and q.turn == r:
        return q.root
    root = RecordedOptions(t, Id(r)).root
    if root is not None:
        return root
    root = Id(r)
    for e in Prefix(Head(t)):
        if isinstance(e, TurnStarted) and e.id == Id(r):
            root = e.root
    return root

# endregion
# endregion


# region 二、输入交付、模型请求与事件记录

# region 输入校验与交付

# 判断用户是否提交了实际内容。
def Nonempty(x: Value) -> bool: ...

# 为可能启动的工作检查执行容量。
def EnsureExecutionCapacity(t: Thread) -> Done | Error: ...

# 校验输入内容、附加上下文和模式限制。
def ValidateInput(t: Thread, x: Input, m: Mode) -> Done | Error: ...

# 按服务关停状态和委托来源决定是否允许启动。
def AdmitStart(t: Thread, x: Input, kind: StartKind) -> bool: ...

# 通知正在等待输入的执行任务。
def NotifyInput(t: Thread) -> None: ...

# 等到正在中断的任务发布终态或实例关闭。
def AwaitTerminal(v: ThreadRuntime) -> Done | Error: ...

# 用启动选项构造触发执行的消息，保留消息标识。
def AsWake(m: Message, o: Options) -> Message: ...

# 判断客户端能否直接提交输入。V2、V3 的子 Agent 通过消息接收工作。
def DirectInputAllowed(t: Thread) -> bool:
    return IsRoot(t) or t.settings.agents not in {"V2", "V3"}

# 判断输入是否能直接启动或追加普通轮次。
def DirectPayload(x: Input) -> bool:
    match x.body:
        case UserInput(content):
            return Nonempty(content)
        case Supplied(item):
            return item.kind == "StandaloneOutput"
        case _:
            return False

# 返回输入钩子的拦截决定和补充上下文。
@dataclass
class Gate:
    blocked: bool
    context: list[Item]

# 区分已接收的输入和被钩子阻止的输入。
DeliveryState = Literal["Delivered", "Blocked"]

# 运行启动钩子并判断是否终止本轮。
def StartHooksBlock(q: Task) -> bool: ...

# 运行适用于本条输入的钩子。
def InspectInput(q: Task, x: Input) -> Gate: ...

# 解析用户内容，生成消息和关联的上下文。
def PrepareUserItems(q: Task, x: Input) -> list[Item] | Error: ...

# 把消息包装成模型可见的 Agent 通信条目。
def MailItem(m: Message) -> Item: ...

# 判断该输入是否需要立即建立持久历史。
def NeedsCheckpoint(x: Input) -> bool: ...

# 判断队列是否有必须由本轮处理的输入，普通排队邮件可以延后。
def ExplicitWork(xs: list[Input]) -> bool:
    for x in xs:
        if not isinstance(x.body, AgentMessage):
            return True
        if isinstance(x.body, AgentMessage) and x.body.m.trigger:
            return True
    return False

# 取本轮可处理的输入，追加队列在前，收件箱消息在后。
def TakeReady(q: Task) -> list[Input]:
    v = q.runtime
    with Locked(v):
        if q.deferMail and not ExplicitWork(v.pending):
            return []
        q.deferMail = False
        xs = Drain(v.pending)
        return Concat(xs, [Input(AgentMessage(m)) for m in Drain(v.mail)])

# 判断是否有可交给本轮的输入，推迟到下一轮的信件不触发本轮空转。
def HasDeliverableInput(q: Task) -> bool:
    v = q.runtime
    if not CanReceive(q):
        return False
    if q.deferMail:
        return ExplicitWork(v.pending)
    return v.pending != [] or v.mail != []

# 逐条处理整批输入，再返回首个错误。拦截部分输入不影响已接受的用户输入。
def Deliver(q: Task, xs: list[Input]) -> DeliveryState | Error:
    blocked = False
    acceptedUser = False
    failure = None
    for x in xs:
        q.delivering = True
        y = DeliverOne(q, x)
        q.delivering = False
        match y:
            case "Blocked":
                blocked = True
            case "Delivered":
                acceptedUser = acceptedUser or isinstance(x.body, UserInput)
            case Error(why):
                if failure is None:
                    failure = why
    if failure is not None:
        return Error(failure)
    return "Blocked" if blocked and not acceptedUser else "Delivered"

# 检查单条输入，将获准的内容写入上下文并记录交付结果。
def DeliverOne(q: Task, x: Input) -> DeliveryState | Error:
    t = q.turn.thread
    hook = InspectInput(q, x)
    if hook.blocked:
        if x.handoff is not None:
            RejectHandoff(q.runtime, x.handoff)
        Record(t, hook.context)
        return "Blocked"
    Record(t, x.extra)
    match x.body:
        case AgentMessage(m):
            Record(t, [MailItem(m)], [MailMetadata(m.trigger)])
        case Supplied(item):
            Record(t, [item])
        case UserInput(c):
            items = PrepareUserItems(q, x)
            if isinstance(items, Error):
                if x.handoff is not None:
                    RejectHandoff(q.runtime, x.handoff)
                return items
            if x.handoff is None:
                Record(t, items)
            else:
                result = CommitHandoff(q, x.handoff, items)
                if isinstance(result, Error):
                    RejectHandoff(q.runtime, x.handoff)
                    return result
            Emit(t, UserMessage(Id(q.turn), c))
        case "WakeOnly":
            pass
    if x.body != "WakeOnly":
        q.delivered = True
    Record(t, hook.context)
    if NeedsCheckpoint(x):
        result = Materialize(t)
        if isinstance(result, Error):
            return result
    return "Delivered"

# endregion

# region 上下文与采样准备

# 记住环境快照及待刷新的部分。
@dataclass
class WorldState:
    data: Value
    invalidated: set[str] = field(default_factory=set)

# 记录请求使用的设置、指令和环境。
@dataclass
class Baseline:
    settings: Settings
    sections: Value
    world: WorldState

# 保留最近普通轮次的启动来源和归属。
@dataclass
class Attribution:
    id: TurnId
    options: Options

# 记录模型和钩子消耗的用量。
@dataclass
class Usage:
    input: int
    cached: int
    output: int
    provider: float | None
    hooks: float

# 保存模型当前能看见的内容。追加推进 sequence，替换前缀还会更换 generation。
@dataclass(eq=False)
class ContextState:
    items: list[Item] = field(default_factory=list)
    window: Key = field(default_factory=Fresh)
    generation: Key = field(default_factory=Fresh)
    sequence: int = 0
    sampledThrough: int = 0
    baseline: Baseline | None = None
    world: WorldState | None = None
    previous: Settings | None = None
    lastStarted: TurnId | None = None
    attribution: Attribution | None = None
    usage: Usage | None = None
    baselineTurn: TurnId | None = None
    baselineRoot: TurnId | None = None

# 复制上下文状态，后续修改互不影响。
def Snapshot(s: ContextState) -> ContextState: ...

# 固定下一步使用的设置和工具。后续更新不修改这份快照。
def CaptureStep(q: Task) -> StepContext | Error:
    t = q.turn.thread
    if CurrentTask(t) != q:
        return Error("Superseded")
    s = Copy(q.next)
    s.tools = t.settings.tools
    return StepContext(s, Catalog(t, s))

# 快照环境、指令、技能和可用工具。
def CaptureBaseline(s: StepContext, memories: list[Item]) -> Baseline | Error: ...

# 生成首次请求所需的完整上下文。
def InitialContext(b: Baseline) -> list[Item]: ...

# 仅补入指令变化和环境中待刷新的部分。
def Difference(old: Baseline, live: WorldState | None, now: Baseline) -> list[Item]: ...

# 准备采样上下文。先检查是否需要压缩，再补入环境、指令和工具的变化。
def PrepareSampling(q: Task) -> StepContext | Error:
    t = q.turn.thread
    DrainHookResults(q)
    q.step = None
    result = MaybeCompact(q, "BeforeInput")
    if isinstance(result, Error):
        return result
    s = CaptureStep(q)
    if isinstance(s, Error):
        return s
    now = CaptureBaseline(s, MemoryContext(t))
    if isinstance(now, Error):
        return now
    state = q.runtime.state
    if state.baseline is None:
        xs = InitialContext(now)
    else:
        xs = Difference(state.baseline, state.world, now)
    Record(t, xs)
    state.baseline = now
    state.world = Copy(now.world)
    state.baselineTurn = Id(q.turn)
    state.baselineRoot = q.root
    state.previous = s.settings
    TryAppend(t, [TurnContext(Id(q.turn), q.root, now), World(Copy(now.world))])
    return s

# endregion

# region 请求构造与响应流处理

# 构造模型请求，保留请求实际看到的上下文序号。
@dataclass
class Prompt:
    instructions: Value | None
    items: list[Item]
    tools: list[Tool]
    schema: Value | None
    sequence: int

# 标识一次本地工具调用。
@dataclass
class Call:
    key: Key
    name: str
    args: Value

# 取得请求级指令。
def Instructions(s: Settings) -> Value: ...

# 选取本次请求应声明的工具。
def VisibleTools(s: StepContext) -> list[Tool]: ...

# 增量声明时只在请求中保留服务端工具。
def HostedTools(xs: list[Tool]) -> list[Tool]: ...

# 用上下文快照、工具和输出约束构造本次模型请求。
def BuildPrompt(q: Task, s: StepContext) -> Prompt:
    with Locked(q.runtime.state):
        h = Snapshot(q.runtime.state)
    xs = Normalize(h.items, s.settings.model)
    tools = VisibleTools(s)
    if Flag(s.settings, "incrementalTools"):
        return Prompt(None, xs, HostedTools(tools), s.settings.schema, h.sequence)
    return Prompt(Instructions(s.settings), xs, tools, s.settings.schema, h.sequence)

# 按调用 ID 和输出类型找出缺少结果的调用。
def MissingOutputs(xs: list[Item]) -> list[Item]: ...

# 在调用后补中止结果，客户端搜索调用补空结果。
def RepairPair(xs: list[Item], call: Item) -> None: ...

# 移除孤立的配对输出，保留独立输出和服务端搜索结果。
def RemoveOrphans(xs: list[Item]) -> None: ...

# 将条目转换为目标模型支持的输入形式。
def ProjectModalities(xs: list[Item], model: Model) -> list[Item]: ...

# 为本次请求配对工具调用与结果。补齐缺项时不执行工具，也不改写历史。
def Normalize(xs: list[Item], model: Model) -> list[Item]:
    ys = [x for x in xs]
    for c in MissingOutputs(xs):
        RepairPair(ys, c)
    RemoveOrphans(ys)
    return ProjectModalities(ys, model)

# 传递模型生成的增量、完整条目、工具调用和用量。
class Delta(NamedTuple): data: Value

# 逐块接收时，StreamEvents 给分段和文字增量附上当前活动条目的 ID。没有活动条目时不转发。
class SummaryPartAdded(NamedTuple):
    item: Key
    index: int

class SummaryTextDelta(NamedTuple):
    item: Key
    index: int
    text: str

# 完整段保留服务端发来的 item_id，Step 用它排除迟到的摘要。
class SummaryTextDone(NamedTuple):
    item: Key
    index: int
    text: str

class ItemDone(NamedTuple): item: Item

class LocalCall(NamedTuple): call: Call

class ResponseDone(NamedTuple): usage: Usage

StreamEvent = Delta | SummaryPartAdded | SummaryTextDelta | SummaryTextDone | ItemDone | LocalCall | ResponseDone

# 描述一次响应流的结束原因。
class Generated(NamedTuple):
    answer: Value | None
    more: bool

class Failed(NamedTuple): reason: str

StreamEnd = Generated | Failed | Literal["Preempted"]

class Stream:
    active: Key | None                           # 正在流式输出的条目 ID，条目结束时清除。
    cutoff: bool                                 # OpenAI 服务商且启用了 concurrent_reasoning_summaries。

# 按 q.step.settings 的 model、effort 和 reasoningSummary 发起一次可取消的模型请求。
# 仅当请求带有 reasoning.summary 且 cutoff 为真时，才发送 sequential_cutoff 选项。
# 若启用强度更新且模型支持，Codex 可在同一上下文窗口内保留请求的初始强度，
# 通过 input 中的 configuration_update 条目传递后续强度变化。
def StartStream(q: Task, p: Prompt) -> Stream: ...

# 按接收顺序更新活动条目并逐条交付事件。推理条目完成时交付 ItemDone，保留 summary 和 encrypted_content。
def StreamEvents(s: Stream) -> Iterator[StreamEvent]: ...

# 取流的结束原因和最终回答。
def EndOf(stream: Stream) -> StreamEnd: ...

# 按错误类别和剩余重试次数判断能否重试。
def RetryAllowed(q: Task, why: str) -> bool: ...

# 等待重试间隔，允许新输入提前打断等待。
def BackoffOrPreempt(q: Task) -> Done | Literal["Preempted"] | Error: ...

# 构造带调用标识的模型条目。
def CallItem(c: Call) -> Item: ...

# 识别最终回答，旧格式按可见的助手正文判断。
def FinalMessage(x: Item, plan: bool) -> bool: ...

# 记录模型此次实际看到的输入边界。最终回答可以推迟普通邮件，显式追加仍由本轮处理。
def ObserveSample(q: Task, x: Item, n: int) -> None:
    v = q.runtime
    x.sampledThrough = n
    Record(q.turn.thread, [x])
    if FinalMessage(x, q.step.settings.plan):
        with Locked(v):
            q.deferMail = not ExplicitWork(v.pending)

# endregion

# region 上下文写入与事件发布

# 向观察者报告变化。持久化的事件只含值和标识，重放不调用事件处理器。
class TurnStarted(NamedTuple):
    id: TurnId
    root: TurnId
    options: Options | None

class TurnComplete(NamedTuple):
    id: TurnId
    answer: Value | None
    error: str | None

class TurnAborted(NamedTuple):
    id: TurnId | None
    reason: AbortReason
    error: str | None = None

class TurnError(NamedTuple):
    id: TurnId
    reason: str

class RawItem(NamedTuple): item: Item

class UserMessage(NamedTuple):
    id: TurnId
    content: Value

class Progress(NamedTuple):
    id: TurnId
    delta: Value | SummaryPartAdded | SummaryTextDelta

class SettingsApplied(NamedTuple): s: Settings

class Requested(NamedTuple):
    id: TurnId
    key: Key
    request: Request

class AsyncItem(NamedTuple):
    id: TurnId
    body: Value

class TokenCount(NamedTuple):
    id: TurnId
    usage: Usage

class TurnDiff(NamedTuple):
    id: TurnId
    diff: Value

class Spawned(NamedTuple):
    id: TurnId
    child: ThreadId

class GoalUpdated(NamedTuple): goal: Goal

class PlanUpdated(NamedTuple):
    id: TurnId
    steps: Value

class EnteredReviewMode(NamedTuple):
    id: TurnId
    target: Value

class ExitedReviewMode(NamedTuple):
    id: TurnId
    findings: Value | None

class Problem(NamedTuple): reason: str

Event = (
    TurnStarted | TurnComplete | TurnAborted | TurnError | RawItem | UserMessage
    | Progress | SettingsApplied | Requested | AsyncItem | TokenCount | TurnDiff | Spawned
    | GoalUpdated | PlanUpdated | EnteredReviewMode | ExitedReviewMode | Problem
    | Literal["GoalCleared", "QueueChanged", "ShutdownComplete"]
)

# 记录重放所需的上下文、工具、交接和历史边界。
class TurnContext(NamedTuple):
    id: TurnId | None
    root: TurnId | None
    baseline: Baseline

class SealedHandoff(NamedTuple):
    key: Key
    frames: Value

class DynamicToolsUpdated(NamedTuple): tools: list[Tool]

class MailMetadata(NamedTuple): trigger: bool

class RolledBack(NamedTuple): n: int

class LegacySummary(NamedTuple): item: Item

class StoredMail(NamedTuple): m: Message

class World(NamedTuple): snapshot: WorldState

class RetainedContext(NamedTuple): data: Value

class SavedSessionEnd(NamedTuple): item: Item

Metadata = (
    TurnContext | SealedHandoff | DynamicToolsUpdated | MailMetadata | RolledBack
    | LegacySummary | StoredMail | World | RetainedContext | SavedSessionEnd
    | Literal["AttachedBoundary"]
)

# 保存窗口替换后的状态快照，不包含运行句柄。
@dataclass
class Checkpoint:
    state: ContextState

# 按顺序提交记录，成功后推进 Head。
def Append(t: Thread, h: History) -> Done | Error: ...

# 等待已提交的历史写入存储。
def Flush(t: Thread) -> Done | Error: ...

# 为延迟创建的历史建立存储，临时线程跳过。
def Materialize(t: Thread) -> Done | Error: ...

# 向观察者发布事件，持久化由调用方处理。
def Publish(t: Thread, e: Event) -> None: ...

# 判断该事件是否按当前存储策略保留。
def Persistable(t: Thread, e: Event) -> bool: ...

# 为新条目分配序号，沿用已有序号，把当前采样边界写入条目。
def Stamp(s: ContextState, x: Item) -> None:
    if x.sequence is None:
        x.sequence = s.sequence + 1
    s.sequence = Max(s.sequence, x.sequence)
    s.sampledThrough = Max(s.sampledThrough, x.sampledThrough)
    x.sampledThrough = s.sampledThrough

# 尝试持久化历史，后台写入失败时报告错误。
def TryAppend(t: Thread, h: History) -> None:
    if Persistent(t):
        Note(t, Append(t, h))

# 把条目加入当前上下文，按顺序写入历史并逐条发布。
def Record(t: Thread, xs: list[Item], metadata: History | None = None) -> None:
    metadata = metadata or []
    if xs == []:
        return
    v = Runtime(t)
    with Locked(v.state):
        xs = Copy(xs)
        for x in xs:
            Stamp(v.state, x)
        v.state.items = Concat(v.state.items, xs)
        TryAppend(t, Concat(metadata, [ModelItem(x) for x in xs]))
    CheckMemorySource(t, xs)
    for x in xs:
        Publish(t, RawItem(x))

# 发布事件并更新 Agent 状态。错误事件本身不结束任务。
def Emit(t: Thread, e: Event) -> None:
    v = Runtime(t)
    if Persistable(t, e):
        TryAppend(t, [e])
    match e:
        case TurnStarted(_, _, _):
            v.status = "Running"
        case TurnComplete(_, answer, None):
            v.status = Completed(answer)
        case TurnComplete(_, _, why):
            v.status = Errored(why)
        case TurnAborted(_, "InterruptedByUser", _) | TurnAborted(_, "BudgetLimited", _):
            v.status = "Interrupted"
        case TurnAborted(_, _, _):
            v.status = Errored("Aborted")
        case TurnError(_, why) | Problem(why):
            v.status = Errored(why)
        case "ShutdownComplete":
            v.status = "ShutDown"
        case _:
            pass
    Publish(t, e)
    match e:
        case TurnComplete(id, _, _) | TurnAborted(id, _, _) if id is not None:
            Report(t, TurnFor(t, id), e)
        case Requested(_, key, _):
            Launch(OnRequest, t, v, key)
        case _:
            pass

# endregion

# region 采样控制与停止条件

# 指示停止钩子是否追加工作。
class ContinueWith(NamedTuple): items: list[Item]

StopDecision = ContinueWith | Literal["Stop", "Proceed"]

# 将已完成的异步钩子结果送入当前任务。
def DrainHookResults(q: Task) -> None: ...

# 根据本步回答判断是否追加工作。
def StopHook(q: Task, y: StepResult) -> StopDecision: ...

# 执行轮末钩子并判断是否阻止交付回答。
def AfterAgentHookFailed(q: Task) -> bool: ...

# 检查当前请求结束后是否还有显式继续指令。
def ResumeAfterPrompt(q: Task) -> bool: ...

# 判断本步是否允许消耗追加输入。
def CanReceive(q: Task) -> bool: ...

# 在发出请求前公布本步生效的设置和工具变化。
def PublishStepChanges(q: Task, s: StepContext) -> Done | Error: ...

# 因用量限制暂停后续自动工作。
def StopAutomaticWork(t: Thread, why: str) -> None: ...

# 对未交付输入运行必要钩子并补写记录。
def RecordUndelivered(q: Task, xs: list[Input]) -> Done | Error: ...

# 区分终态错误和仅需报告的诊断。
def AffectsTurnStatus(why: str) -> bool: ...

# endregion

# region 用量与预算

# 跟踪整棵树共享的执行预算。
@dataclass
class Budget:
    limit: float
    spent: float
    enforced: bool
    weights: Value

# 汇总本次服务商用量并更新窗口统计。
def MergeUsage(old: Usage | None, u: Usage) -> Usage: ...

# 按本轮及根轮次归集用量。
def RecordUsage(t: Thread, id: TurnId, root: TurnId, u: Usage) -> None: ...

# 向宿主报告用量并取得是否耗尽的决定。
def HostExhausted(q: Task, u: Usage) -> bool | Error: ...

# 试算新累计值，使用服务商用量或加权令牌数，另计钩子费用。
def CheckedBalance(b: Budget, u: Usage) -> float | Error: ...

# 判断累计值是否严格超过上限，保留浮点舍入容差。
def OverBudget(b: Budget) -> bool: ...

# 判断是否还能发起新工作，已发出的请求仍可上报用量。
def CheckBudget(g: AgentTree) -> Done | Error:
    return Error("BudgetLimited") if g.exhausted else "Done"

# 按根轮次和树记账。只用普通采样更新活动窗口，压缩后的占用由安装操作重算。
def Account(q: Task, u: Usage, sampling: bool = True) -> Done | Error:
    t = q.turn.thread
    g = Tree(t)
    RecordUsage(t, Id(q.turn), q.root, u)
    if sampling and Runtime(t) == q.runtime:
        with Locked(q.runtime.state):
            usage = MergeUsage(q.runtime.state.usage, u)
            q.runtime.state.usage = usage
        Emit(t, TokenCount(Id(q.turn), usage))
    if Hosted(t):
        stop = HostExhausted(q, u)
        if isinstance(stop, Error):
            return stop
        if stop:
            g.exhausted = True
        return "Done"
    b = g.budget
    if b is None:
        return "Done"
    with Locked(b):
        balance = CheckedBalance(b, u)
        if isinstance(balance, Error):
            if b.enforced and balance.reason == "Overflow":
                g.exhausted = True
            return balance
        b.spent = balance
        if b.enforced and OverBudget(b):
            g.exhausted = True
    return "Done"

# endregion
# endregion


# region 三、客户端交互与轮次控制

# region 读取、订阅与重连

# 报告移除订阅时的连接状态。
SubscriptionStatus = Literal["NotLoaded", "Unsubscribed", "NotSubscribed"]

# 提供客户端可见的线程信息。
@dataclass
class View:
    id: ThreadId
    settings: Settings
    status: AgentStatus
    turns: list[Value]

# 从存储读取线程元数据，不加载运行实例。
def StoredView(t: Thread) -> View | Error: ...

# 取最后一个附属边界之后的记录，无边界时返回原历史。
def ChildOwnedSuffix(h: History) -> History: ...

# 按轮次聚合历史，处理回滚和旧格式记录。
def ProjectTurns(h: History) -> list[Value]: ...

# 仅修正视图中已无活动任务的进行中轮次。
def MarkStaleTurnsInterrupted(view: View) -> None: ...

# 建立观察关系并将连接加入 t.subscribers。
def Subscribe(c: Connection, t: Thread) -> Done | Error: ...

# 串行化重连响应、重放和后续通知。
def ListenerOrder(t: Thread) -> Lock: ...

# 停止同一连接尚未完成的上次重放。
def StopPreviousReplay(c: Connection, t: Thread) -> None: ...

# 将实时轮次合并到客户端视图，避免重复展示。
def MergeActiveTurn(view: View, t: Thread) -> None: ...

# 先交付重连请求的完整响应。
def Respond(c: Connection, view: View) -> None: ...

# 补发进行中的条目、用量与目标状态。
def ReplayLiveItems(c: Connection, t: Thread) -> None: ...

# 移除该连接的订阅，返回此前是否存在。
def RemoveSubscription(c: Connection, t: Thread) -> bool: ...

# 取客户端可以查阅的历史，分页模式下排除附属线程继承的父上下文。
def VisibleHistory(t: Thread, h: History) -> History:
    return ChildOwnedSuffix(h) if Paginated(t) else h

# 构建线程视图，按需附上轮次。读取不会触发采样或在历史中补写中断事件。
def Read(t: Thread, includeTurns: bool = False) -> View | Error:
    view = StoredView(t)
    if isinstance(view, Error):
        return view
    if includeTurns:
        if not Persistent(t):
            return Error("NotPersistent")
        if Loaded(t) and Paginated(t):
            result = Materialize(t)
            if isinstance(result, Error):
                return result
        view.turns = ProjectTurns(VisibleHistory(t, Prefix(Head(t))))
    if Loaded(t):
        view.settings = t.settings
        view.status = Runtime(t).status
    if not Occupied(t):
        MarkStaleTurnsInterrupted(view)
    return view

# 恢复客户端订阅，先返回当前视图，再补发实时内容和仍有效的请求。
def Rejoin(c: Connection, t: Thread, overrides: Changes | None = None) -> View | Error:
    overrides = overrides or {}
    v = Resume(t, overrides)
    if isinstance(v, Error):
        return v
    result = Subscribe(c, t)
    if isinstance(result, Error):
        return result
    with Locked(ListenerOrder(t)):
        if Runtime(t) != v or not v.accepting:
            return Error("Superseded")
        StopPreviousReplay(c, t)
        view = Read(t, includeTurns=Persistent(t))
        if isinstance(view, Error):
            return view
        MergeActiveTurn(view, t)
        Respond(c, view)
        ReplayLiveItems(c, t)
        # 用户验证绑定原连接和账户，新连接不能接手。
        with Locked(v):
            for key, w in v.outstanding.items():
                if not CanReply(v, w.task) or isinstance(w.request, Verification):
                    continue
                if c not in Eligible(t, w.request):
                    continue
                w.clients = w.clients | {c}
                PublishRequest(c, key, w.request)
    Launch(OnIdle, t)
    return view

# 只断开当前连接对线程的观察关系，其他订阅和执行任务保持原样。
def Unsubscribe(c: Connection, t: Thread) -> SubscriptionStatus:
    removed = RemoveSubscription(c, t)
    if not Loaded(t):
        return "NotLoaded"
    return "Unsubscribed" if removed else "NotSubscribed"

# endregion

# region 线程默认设置与轮次设置

# 修改线程默认设置。没有执行任务时，清除自动接续依据的上一轮标记。
def UpdateThread(t: Thread, delta: Changes) -> Done | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    s = Apply(t.settings, delta)
    if isinstance(s, Error):
        return s
    with Locked(v):
        if v.task is None:
            v.state.lastStarted = None
        SetDefaults(t, s)
    return "Done"

# 合并随输入提交的设置变更，只影响以后启动的轮次。
def CommitDefaults(t: Thread, delta: Changes) -> Done | Error:
    if not delta:
        return "Done"
    s = Apply(t.settings, delta)
    if isinstance(s, Error):
        return s
    SetDefaults(t, s)
    return "Done"

# 保存线程默认设置并发布变更事件。
def SetDefaults(t: Thread, s: Settings) -> None:
    t.settings = Copy(s)
    Emit(t, SettingsApplied(s))

# 更新当前轮次后续步骤的设置，已经发出的请求保留原快照。
def UpdateTurn(t: Thread, r: Turn, delta: Changes) -> Done | Error:
    q = RunningTask(t, r)
    if isinstance(q, Error):
        return q
    s = Apply(q.next, delta)
    if isinstance(s, Error):
        return s
    with Locked(q.runtime):
        if CurrentTask(t) != q:
            return Error("Superseded")
        q.next = s
    return "Done"

# endregion

# region 上下文注入

# 只识别未显式指定保留规则的纯文本消息批次。
def PlainMail(xs: list[Item]) -> list[Message] | None: ...

# 校验条目类型及显式保留的调用和输出是否相邻配对。
def ValidateItems(t: Thread, xs: list[Item]) -> Done | Error: ...

# 按消息 ID 去重，移走宿主要求延后投递的条目。
def HostFilter(t: Thread, xs: list[Item]) -> list[Item]: ...

# 按存储策略确认客户端注入的写入。
def CheckpointInjection(t: Thread) -> Done | Error: ...

# 等待收尾任务完成最后一批历史写入。
def AwaitFinishing(v: ThreadRuntime) -> Done | Error: ...

# 校验并注入客户端条目。受限子线程只通过收件箱接收合规的纯文本消息。
def ClientInject(t: Thread, xs: list[Item]) -> Done | Error:
    if xs == []:
        return Error("EmptyInput")
    ms = PlainMail(xs)
    if not DirectInputAllowed(t):
        if ms is None or Flag(t.settings, "disableNativeTools"):
            return Error("DirectInputDenied")
        for m in ms:
            result = Post(t, m, "QueueOnly")
            if isinstance(result, Error):
                return result
        return "Done"
    seq = Inject(t, xs)
    if isinstance(seq, Error):
        return seq
    result = CheckpointInjection(t)
    if isinstance(result, Error):
        return result
    native = t.settings.agents in {"V2", "V3"} and not Flag(t.settings, "disableNativeTools")
    hosted = Hosted(t) and (Flag(t.settings, "wakeOnMail") or DurableSleep(t))
    if ms is not None and seq is not None and IsRoot(t) and (native or hosted):
        v = Runtime(t)
        with Locked(v):
            if v.recordedMail is None or seq > v.recordedMail:
                v.recordedMail = seq
        Launch(Wake, t)
    return "Done"

# 向当前任务或预留位置注入条目。空闲时直接写入上下文，返回本次写入的末尾序号。
def Inject(t: Thread, xs: list[Item]) -> int | None | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    result = ValidateItems(t, xs)
    if isinstance(result, Error):
        return result
    if Hosted(t):
        xs = HostFilter(t, xs)
    if xs == []:
        return None
    while True:
        with Locked(v):
            if v.task is not None or v.slot is not None:
                v.pending = Concat(v.pending, [Input(Supplied(x)) for x in xs])
                NotifyInput(t)
                return None
            if v.finishing is None:
                Record(t, xs)
                return v.state.sequence
        result = AwaitFinishing(v)
        if isinstance(result, Error):
            return result

# endregion

# region 排队与空闲调度

# 判断收件箱内是否有优先启动轮次的消息。
def HasTriggerMail(v: ThreadRuntime) -> bool:
    return any(m.trigger for m in v.mail)

# 释放本次尚未被任务认领的预留，保留期间到达的输入。
def Release(v: ThreadRuntime, slot: Key) -> None:
    with Locked(v):
        if v.slot == slot:
            v.slot = None

# 在线程空闲时预留执行位置。预留期间尚无任务，中断或关停可以取消本次启动。
def BeginIfIdle(
    t: Thread, x: Input, id: TurnId, kind: StartKind, previous: TurnId | None = None,
) -> Receipt | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    if v.uncertain:
        return Error("HistoryNeedsRecovery")
    if previous is None and HasTriggerMail(v):
        return NotSubmitted("PendingTriggerTurn")
    if kind == "Automatic" and t.settings.plan:
        return NotSubmitted("PlanMode")
    if not AdmitStart(t, x, kind):
        return NotSubmitted("ServerDraining")
    with Locked(v):
        if not v.accepting or Tree(t).closing:
            return NotSubmitted("ServerDraining")
        last = v.state.lastStarted
        if previous is not None and previous != last and (last is not None or not Occupied(t)):
            return NotSubmitted("Superseded")
        if Occupied(t):
            return NotSubmitted("NotIdle")
        if kind != "UserStart":
            result = CheckBudget(Tree(t))
            if isinstance(result, Error):
                return result
        slot = Fresh()
        v.slot = slot
    try:
        if HasTriggerMail(v):
            Release(v, slot)
            Launch(Wake, t)
            return NotSubmitted("PendingTriggerTurn")
        return Begin(t, x, id, kind, slot)
    finally:
        Release(v, slot)

# 串行化同一线程的排队、选择和移除。
def QueueLock(t: Thread) -> Lock: ...

# 将用户输入追加到持久队列。
def AppendQueued(t: Thread, x: Input) -> Key | Error: ...

# 按标识或队首读取待提交输入，暂不移除。
def Queued(t: Thread, id: Key | None) -> tuple[Key, Input] | Error: ...

# 删除已经启动轮次的队列项。
def RemoveQueued(t: Thread, id: Key) -> Done | Error: ...

# 判断是否还有待启动的用户输入。
def QueueNotEmpty(t: Thread) -> bool: ...

# 标记该输入来自队列，保留用户来源。
def QueuedInput(x: Input) -> Input: ...

# 持久保存未来轮次的用户输入。已加载的线程可以在空闲时立即尝试调度。
def Queue(t: Thread, x: Input) -> Key | Error:
    if not isinstance(x.body, UserInput) or not DirectPayload(x):
        return Error("InvalidInput")
    if not Persistent(t):
        return Error("NotPersistent")
    if t.archived:
        return Error("ThreadArchived")
    if not DirectInputAllowed(t):
        return Error("DirectInputDenied")
    if not Loaded(t) and not IsRoot(t):
        return Error("ChildNotLoaded")
    with Locked(QueueLock(t)):
        id = AppendQueued(t, x)
        if isinstance(id, Error):
            return id
        Publish(t, "QueueChanged")
    if Loaded(t) and not Runtime(t).interrupted:
        Launch(OnIdle, t)
    return id

# 用指定队列项或队首启动新轮次，启动成功后才移除该项。
def Dispatch(t: Thread, id: Key | None = None) -> Receipt | Error:
    if not Loaded(t):
        return Error("NotLoaded")
    if not DirectInputAllowed(t):
        return Error("DirectInputDenied")
    with Locked(QueueLock(t)):
        entry = Queued(t, id)
        if isinstance(entry, Error):
            return entry
        (key, x) = entry
        y = Submit(t, QueuedInput(x), "StartIfIdle")
        if isinstance(y, Started):
            result = RemoveQueued(t, key)
            if isinstance(result, Error):
                return result
            Publish(t, "QueueChanged")
        return y

# 在线程空闲时优先处理触发消息和排队输入，再检查是否可以继续推进目标。
def OnIdle(t: Thread) -> None:
    v = Runtime(t)
    if v is None:
        return
    if not v.accepting or Occupied(t) or Tree(t).closing:
        return
    if HasTriggerMail(v):
        Wake(t)
        return
    if not v.interrupted and QueueNotEmpty(t):
        Note(t, Dispatch(t))
    if not Occupied(t):
        TryAdvanceGoal(t)

# endregion

# region 中断与取消

# 标明要等待的终态和是否仍须提交中断。
@dataclass
class InterruptWatch:
    reply: Future[Event | Error]
    submit: bool

# 核对可见轮次并登记监听，已在收尾时只等终态。
def WatchTerminal(v: ThreadRuntime, id: TurnId) -> InterruptWatch | Error: ...

# 提交失败时撤销监听，已收到终态则返回 False。
def ForgetWatch(w: InterruptWatch) -> bool: ...

# 将中断排入原实例的控制队列，由 RequestInterrupt 处理。
def SubmitInterrupt(v: ThreadRuntime) -> Done | Error: ...

# 请求中断。没有目标时只等提交，指定轮次时先监听再发出中断，等到该轮终态。
def Interrupt(t: Thread, id: TurnId | None = None) -> Event | Accepted | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    if id is None:
        result = SubmitInterrupt(v)
        if isinstance(result, Error):
            return result
        return "Accepted"
    w = WatchTerminal(v, id)
    if isinstance(w, Error):
        return w
    if w.submit:
        result = SubmitInterrupt(v)
        if isinstance(result, Error) and ForgetWatch(w):
            return result
    return w.reply.result()

# 异步中断指定任务，目标已被替换时跳过。无目标中断也能取消尚未认领的预留。
def RequestInterrupt(t: Thread, target: Task | None = None) -> None:
    v = Runtime(t)
    if v is None:
        return
    with Locked(v):
        if target is not None and v.task != target:
            return
        if v.task is None:
            if v.slot is not None:
                v.slot = None
                v.interrupted = True
            return
        q = v.task
        v.task = None
        v.finishing = q
        v.interrupting = True
        v.interrupted = True
    Launch(FinishAbort, q, "InterruptedByUser", marker=True)

# 只在轮次仍匹配且没有待处理输入或邮件时中断，检查和认领在同一临界区完成。
def InterruptIfNoPendingInput(t: Thread, r: Turn) -> bool:
    v = Runtime(t)
    if v is None:
        return False
    with Locked(v):
        if v.task is None or v.task.turn != r or v.pending != [] or v.mail != []:
            return False
        q = v.task
        v.task = None
        v.finishing = q
        v.interrupting = True
        v.interrupted = True
    Launch(FinishAbort, q, "InterruptedByUser", marker=False)
    return True

# 认领任务的唯一收尾权，阻止后续输入进入该任务。
def ClaimFinish(q: Task) -> bool:
    v = q.runtime
    with Locked(v):
        if v.task != q:
            return False
        v.task = None
        v.finishing = q
        return True

# 保留未认领的首条输入和中断时应保存的消息，拒绝待交接项。
def SaveOnCancel(q: Task, xs: list[Input], why: AbortReason) -> None: ...

# 取消并等候任务及受它控制的调用退出。
def CancelAndJoin(q: Task) -> None: ...

# 执行用户中断钩子。
def RunInterruptHooks(q: Task) -> None: ...

# 生成当前中断策略要求的模型提示。
def InterruptGuidance(s: Settings) -> list[Item]: ...

# 同步终止指定任务，跳过已被取代的任务，即使新任务沿用相同轮次 ID。
def Abort(q: Task, reason: AbortReason) -> None:
    if not ClaimFinish(q):
        return
    if reason in {"InterruptedByUser", "BudgetLimited"}:
        q.runtime.interrupting = True
        q.runtime.interrupted = True
    FinishAbort(q, reason, marker=True)

# 取消调用与等待，保留未交付输入中应写入历史的部分并发布中止事件。
def FinishAbort(q: Task, reason: AbortReason, marker: bool) -> None:
    t = q.turn.thread
    q.cancelled = True
    DropWaiters(q)
    CancelAndJoin(q)
    SaveOnCancel(q, Concat(Drain(q.initial), Drain(q.runtime.pending)), reason)
    if q.kind == "ReviewTask" and not q.reviewExited:
        q.reviewExited = True
        ExitReview(t, q.turn, None)
    if reason == "InterruptedByUser":
        if marker:
            Record(t, InterruptGuidance(q.next))
        if Persistent(t):
            Note(t, Flush(t))
        RunInterruptHooks(q)
    EndTask(q, TurnAborted(Id(q.turn), reason), notifyIdle=False)

# endregion
# endregion


# region 四、工具调用与审批

# region 工具目录与动作类型

# 判断线程是否允许替换动态工具。
def MutableCatalog(t: Thread) -> bool: ...

# 合并内置、动态、扩展和 MCP 工具并按环境过滤。
def Catalog(t: Thread, s: Settings) -> list[Tool]: ...

# 在本步可调用的工具中按名称查找。
def ResolveTool(tools: list[Tool], name: str) -> Tool | None: ...

# 为可并行工具选择共享锁，其余工具选择独占锁。
def DispatchSlot(s: StepContext, tool: Tool) -> Lock: ...

# 解析参数并执行调用前钩子。
def BeforeTool(q: Task, tool: Tool, c: Call) -> Action | Error: ...

# 替换线程的动态工具清单。持久线程先写入并刷新历史，再修改后续请求可见的清单。
def ReplaceDynamicTools(t: Thread, tools: list[Tool]) -> Done | Error:
    if not MutableCatalog(t):
        return Error("FixedToolCatalog")
    with Locked(t):
        if Persistent(t):
            result = Append(t, [DynamicToolsUpdated(tools)])
            if isinstance(result, Error):
                return result
            result = Flush(t)
            if isinstance(result, Error):
                return result
        t.settings.tools = tools
    return "Done"

# 描述工具实际请求的动作。审批针对动作及其环境，工具输出仍按原调用标识配对。
@dataclass
class Action:
    env: Environment
    operation: Operation

# 区分命令、编辑、模型交互、Agent 控制和扩展工具。
class Command(NamedTuple):
    command: str
    wait: int

class Stdin(NamedTuple):
    id: Key
    bytes: Value
    wait: int

class Patch(NamedTuple): edits: list[Value]

class PlanUpdate(NamedTuple): steps: Value

class Mcp(NamedTuple): call: Value

class AskClient(NamedTuple): req: Request

class AsyncNotice(NamedTuple): data: Value

class Discover(NamedTuple): query: str

class Code(NamedTuple):
    source: str
    wait: int

class WaitCell(NamedTuple):
    id: Key
    wait: int
    stop: bool

class StopWorker(NamedTuple): target: str

class StartAgent(NamedTuple):
    input: Input
    role: str | None
    fork: ForkMode

class SendMail(NamedTuple):
    target: str
    body: Value

class FollowUpTask(NamedTuple):
    target: str
    body: Value

class WaitAgents(NamedTuple):
    targets: list[str]
    deadline: Time

class InterruptWorker(NamedTuple): target: str

class CloseWorker(NamedTuple): target: str

class OtherAction(NamedTuple): data: Value

class CreateObjective(NamedTuple):
    text: str
    budget: float | None

class UpdateObjective(NamedTuple): status: GoalStatus

Operation = (
    Command | Stdin | Patch | PlanUpdate | Mcp | AskClient | AsyncNotice | Discover
    | Code | WaitCell | StopWorker | StartAgent | SendMail | FollowUpTask | WaitAgents
    | InterruptWorker | CloseWorker | OtherAction | CreateObjective | UpdateObjective
    | Literal["NewContext"]
)

# endregion

# region 调用、授权与分派

# 指定授权持续到本次任务结束或当前实例卸载。
PermissionScope = Literal["ForTurn", "ForRuntime"]

# 说明动作是否获准和可用权限。
class Allow(NamedTuple): p: Permissions

class Deny(NamedTuple): reason: str

Decision = Allow | Deny

# 区分审批决定、授权、工具结果和中断请求。
class Grant(NamedTuple):
    p: Permissions
    scope: PermissionScope
    strict: bool

class Answer(NamedTuple): content: Value

Response = Decision | Grant | Answer | Literal["AbortRequested"]

# 指定需要哪个客户端提供什么答复。
class Approval(NamedTuple): a: Action

class PermissionRequest(NamedTuple):
    env: Environment
    p: Permissions

class DynamicRequest(NamedTuple): data: Value

class Questions(NamedTuple): data: Value

class Verification(NamedTuple): data: Value

Request = Approval | PermissionRequest | DynamicRequest | Questions | Verification

# 汇集工具可返回的结果，交给调用后的处理器转换为模型可读内容。
ToolResult = Union[
    Value, "ProcessResult", "CellResult", "EditResult", Response, ThreadId,
    "Delivery", "AgentInfo", "Activity", "Goal", Error, Literal["Done", "Accepted"],
]

# 决定直接放行、拒绝或交给审核者。
ReviewRoute = Decision | Literal["AutomaticReview", "HumanReview"]

# 按调用类型和标识构造配对结果。
def Output(c: Call, value: Value) -> Item: ...

# 把可反馈给模型的工具失败编码成配对结果。
def ToolError(c: Call, why: str) -> Item: ...

# 执行调用后钩子并整理返回给模型的结果。
def AfterTool(q: Task, a: Action, result: ToolResult) -> Value: ...

# 按本步策略和已有授权裁决。
def ReviewPolicy(q: Task, s: StepContext, a: Action, grants: Permissions) -> ReviewRoute: ...

# 将动作和本轮证据交给自动审核者。
def ReviewAction(q: Task, a: Action) -> Decision | Error: ...

# 仅在允许升级的沙箱拒绝后提出调整后的动作。
def Escalation(q: Task, a: Action, result: ToolResult) -> Action | None: ...

# 将获准的请求交给 MCP 服务。
def CallMcp(call: Value, grant: Permissions) -> Value | Error: ...

# 在可延后加载的工具中检索。
def Search(tools: list[Tool], query: str) -> Value: ...

# 调用其余已注册的工具处理器。
def RunHandler(q: Task, a: Action, grant: Permissions) -> Value | Error: ...

# 处理一次工具调用，完成授权、执行和结果包装。升级重试需要重新授权。
def Invoke(q: Task, s: StepContext, c: Call) -> Item | Error:
    tool = ResolveTool(s.tools, c.name)
    if tool is None:
        return ToolError(c, "UnknownTool")
    with Locked(DispatchSlot(s, tool)):
        if q.cancelled or q.boundaryStop:
            return Output(c, "aborted")
        if Tree(q.turn.thread).exhausted:
            return ToolError(c, "BudgetLimited")
        a = BeforeTool(q, tool, c)
        if isinstance(a, Error):
            return ToolError(c, a.reason)
        for attempt in [1, 2]:
            match Authorize(q, s, a):
                case Error(why):
                    return Error(why)
                case Deny(why):
                    return ToolError(c, why)
                case Allow(p):
                    if q.cancelled or q.boundaryStop:
                        return Output(c, "aborted")
                    y = ExecuteAction(q, s, a, p)
            retry = Escalation(q, a, y) if attempt == 1 else None
            if retry is not None:
                a = retry
                continue
            return Output(c, AfterTool(q, a, y))

# 根据策略和已有授权决定是否允许动作，必要时发起自动或人工审核。
def Authorize(q: Task, s: StepContext, a: Action) -> Decision | Error:
    grants = q.runtime.grants.get(a.env, set()) | q.grants.get(a.env, set())
    match ReviewPolicy(q, s, a, grants):
        case "AutomaticReview":
            return ReviewAction(q, a)
        case "HumanReview":
            match Ask(q, Approval(a)):
                case "AbortRequested":
                    return Error("TurnAborted")
                case Allow(p):
                    return Allow(p)
                case Deny(why) | Error(why):
                    return Deny(why)
                case _:
                    return Error("InvalidApproval")
        case decision:
            return decision

# 将获准的动作交给相应操作。工具处理器把结果和可报告的失败都交回调用方。
def ExecuteAction(q: Task, s: StepContext, a: Action, grant: Permissions) -> ToolResult:
    t = q.turn.thread
    match a.operation:
        case Command(cmd, wait):
            return Exec(t, cmd, a.env, grant, wait)
        case Stdin(id, bytes, wait):
            return WriteStdin(q, s, id, bytes, wait)
        case Patch(edits):
            return ApplyPatch(q, a.env, edits, grant)
        case PlanUpdate(steps):
            return UpdatePlan(q, s, steps)
        case Mcp(call):
            return CallMcp(call, grant)
        case AskClient(req):
            return Ask(q, req)
        case AsyncNotice(data):
            return Notify(q, data)
        case Discover(query):
            return Search(s.tools, query)
        case Code(source, wait):
            return ExecuteCell(q, s, source, wait)
        case WaitCell(id, wait, stop):
            return PollCell(t, id, wait, stop)
        case "NewContext":
            return RequestWindowReset(t)
        case StopWorker(target):
            return StopAgent(t, target, s)
        case StartAgent(x, role, fork):
            b = Spawn(t, q.turn, x, role, fork)
            if isinstance(b, Error):
                return b
            return Id(b)
        case SendMail(target, body):
            return Send(t, target, body, q.turn)
        case FollowUpTask(target, body):
            return FollowUp(t, target, body, q.turn)
        case WaitAgents(targets, deadline):
            return Wait(t, deadline, targets)
        case InterruptWorker(target):
            return InterruptAgent(t, target)
        case CloseWorker(target):
            return CloseAgent(t, target)
        case CreateObjective(text, budget):
            return CreateGoalFromTool(t, text, budget)
        case UpdateObjective(status):
            return UpdateGoalFromTool(t, status)
        case OtherAction(_):
            return RunHandler(q, a, grant)

# endregion

# region 客户端请求、答复与授权期限

# 把一次等待绑定到发起请求的任务。
@dataclass(eq=False)
class Waiter:
    task: Task
    request: Request
    reply: Future[Response | Error]
    clients: set[Connection] = field(default_factory=set)

# 建立可由答复或取消完成的等待。
def Promise() -> Future[T]: ...

# 仅第一次完成生效，唤醒等待者。
def ResolveOnce(w: Future[T], value: T) -> None: ...

# 按全局唯一的请求键定位仍登记等待者的实例。
def PendingRuntime(key: Key) -> ThreadRuntime | None: ...

# 选取有能力处理请求的订阅连接。
def Eligible(t: Thread, req: Request) -> set[Connection]: ...

# 从匹配当前账户的连接中选出验证方。
def Verifier(cs: set[Connection]) -> Connection | None: ...

# 把带回调标识的请求交给客户端。
def PublishRequest(c: Connection, key: Key, req: Request) -> None: ...

# 校验答复类型和内容，拒绝无效答复。
def ValidateReply(req: Request, x: Response) -> Response | Error: ...

# 在目标环境内裁剪授权。
def Intersect(env: Environment, asked: Permissions, given: Permissions) -> Permissions: ...

# 让后续步骤按新授权刷新 MCP 工具。
def RefreshToolsOnNextStep(v: ThreadRuntime) -> None: ...

# 判断请求是否仍属于可接收答复的任务。
def CanReply(v: ThreadRuntime, q: Task) -> bool:
    return (
        Runtime(q.turn.thread) is v and v.task is q
        and not q.cancelled and not q.boundaryStop
    )

# 发出请求并等待答复。恢复相同轮次 ID 的新任务不会继承该等待。
def Ask(q: Task, req: Request) -> Response | Error:
    v = q.runtime
    key = Fresh()
    w = Waiter(q, req, Promise())
    with Locked(v):
        if not CanReply(v, q):
            return Error("Expired")
        v.outstanding[key] = w
    try:
        Emit(q.turn.thread, Requested(Id(q.turn), key, req))
        return w.reply.result()
    finally:
        Take(v.outstanding, key)

# 发送异步消息或问题，发出后立即返回。
def Notify(q: Task, body: Value) -> Accepted:
    Emit(q.turn.thread, AsyncItem(Id(q.turn), body))
    return "Accepted"

# 将请求交给合适的客户端。人工审批无人接收时取消等待，用户验证只交给一个连接。
def OnRequest(t: Thread, v: ThreadRuntime, key: Key) -> None:
    with Locked(v):
        w = v.outstanding.get(key)
        if w is None:
            return
        if not CanReply(v, w.task):
            return
        cs = Eligible(t, w.request)
        if isinstance(w.request, Verification):
            owner = Verifier(cs)
            cs = set() if owner is None else {owner}
        if not cs and isinstance(w.request, (Approval, Verification)):
            Take(v.outstanding, key)
            ResolveOnce(w.reply, Error("NoApprover"))
            return
        w.clients = cs
    for c in cs:
        PublishRequest(c, key, w.request)

# 接受首个有资格答复的连接，原子地取走等待者。过期、重复或越权的答复不能唤醒任务。
def Reply(c: Connection, key: Key, x: Response) -> Done | Error:
    v = PendingRuntime(key)
    if v is None:
        return Error("Expired")
    with Locked(v):
        w = v.outstanding.get(key)
        if w is None:
            return Error("Expired")
        if c not in w.clients:
            return Error("IneligibleConnection")
        if not CanReply(v, w.task):
            return Error("Expired")
        Take(v.outstanding, key)
        y = ValidateReply(w.request, x)
        if isinstance(y, Grant):
            y = GrantPermissions(w, y.p, y.scope, y.strict)
        ResolveOnce(w.reply, y)
    if y == "AbortRequested":
        RequestInterrupt(w.task.turn.thread, w.task)
    if isinstance(y, Error):
        return y
    return "Done"

# 在申请范围内授予权限。协议中的 Session 授权只对当前运行实例有效。
def GrantPermissions(
    w: Waiter, p: Permissions, scope: PermissionScope, strict: bool,
) -> Response | Error:
    match w.request:
        case PermissionRequest(env, asked):
            if strict and scope == "ForRuntime":
                return Grant(set(), "ForTurn", False)
            allowed = Intersect(env, asked, p)
            if allowed:
                owner = w.task if scope == "ForTurn" else w.task.runtime
                owner.grants[env] = owner.grants.get(env, set()) | allowed
                if scope == "ForRuntime":
                    RefreshToolsOnNextStep(w.task.runtime)
                if scope == "ForTurn" and strict:
                    w.task.strict = True
            return Grant(allowed, scope, strict)
        case _:
            return Error("WrongRequest")

# 取消指定任务尚未完成的等待，保留其他任务的请求。
def DropWaiters(q: Task) -> None:
    v = q.runtime
    with Locked(v):
        for key in [k for (k, w) in v.outstanding.items() if w.task == q]:
            w = Take(v.outstanding, key)
            ResolveOnce(w.reply, Error("Cancelled"))

# 读取仍处于拒绝状态的审核记录。
def DeniedAction(t: Thread, id: Key) -> Action | Error: ...

# 构造允许模型重试该动作的上下文。
def ApprovedRetry(a: Action) -> Item: ...

# 把获准重试的通知加入上下文，不自动重放被拒绝的动作。
def ApproveDeniedAction(t: Thread, id: Key) -> Done | Error:
    a = DeniedAction(t, id)
    if isinstance(a, Error):
        return a
    result = Inject(t, [ApprovedRetry(a)])
    if isinstance(result, Error):
        return result
    return "Done"

# endregion

# region 命令进程与用户命令

# 标识原运行实例持有的命令进程。
@dataclass(eq=False)
class Process:
    id: Key
    env: Environment
    writable: bool

# 返回进程输出和后续交互标识或退出码。
class ProcessOutput(NamedTuple):
    id: Key
    output: Value

class Exited(NamedTuple):
    code: int
    output: Value

ProcessResult = ProcessOutput | Exited

# 在选定环境内启动进程。
def LaunchProcess(env: Environment, cmd: str, grant: Permissions) -> Process | Error: ...

# 构造针对该进程的输入审批动作。
def TerminalInput(p: Process, bytes: Value) -> Action: ...

# 将获准的字节写入标准输入。
def Write(p: Process, bytes: Value) -> Done | Error: ...

# 读取新增输出，退出且输出读完后才返回退出码。
def ReadProcess(p: Process, wait: int) -> ProcessResult | Error: ...

# 启动命令并收集输出，仍在运行的进程由原运行实例管理。
def Exec(
    t: Thread, cmd: str, env: Environment, grant: Permissions, wait: int,
) -> ProcessResult | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    p = LaunchProcess(env, cmd, grant)
    if isinstance(p, Error):
        return p
    v.terminals[p.id] = p
    return Collect(v, p, wait)

# 向原进程写入输入并取回新输出。输入为空时只读取。
def WriteStdin(
    q: Task, s: StepContext, id: Key, bytes: Value, wait: int,
) -> ProcessResult | Error:
    v = q.runtime
    p = v.terminals.get(id)
    if p is None:
        return Error("Expired")
    with Locked(p):
        if v.terminals.get(id) != p:
            return Error("Expired")
        if Nonempty(bytes):
            if not p.writable:
                return Error("StdinClosed")
            match Authorize(q, s, TerminalInput(p, bytes)):
                case Error(why) | Deny(why):
                    return Error(why)
                case Allow(_):
                    result = Write(p, bytes)
                    if isinstance(result, Error):
                        return result
        return Collect(v, p, wait)

# 读取进程输出。收到最终退出结果后释放交互句柄。
def Collect(v: ThreadRuntime, p: Process, wait: int) -> ProcessResult | Error:
    result = ReadProcess(p, wait)
    if isinstance(result, Exited):
        Take(v.terminals, p.id)
    return result

# 运行用户命令，将命令和输出包装为上下文条目。
def ShellResult(t: Thread, r: Turn, command: str) -> Item: ...

# 执行用户命令。已有轮次时将结果注入该轮，否则单独发布开始和完成事件。
def Shell(t: Thread, command: str) -> Turn | Error:
    if not Loaded(t):
        return Error("NotLoaded")
    r = Active(t)
    if r is not None:
        Launch(lambda: Note(t, Inject(t, [ShellResult(t, r, command)])))
        return r
    r = TurnFor(t, NewTurnId())
    q = Register(t, r, "Regular", t.settings)
    if isinstance(q, Error):
        return q

    # 独立执行命令并记录结果。
    def run_shell() -> None:
        Emit(t, TurnStarted(Id(r), q.root, q.options))
        Record(t, [ShellResult(t, r, command)])
        Note(t, Materialize(t))
        Finish(q, None)

    Launch(run_shell)
    return r

# endregion

# region 代码单元

# 标识可暂停并继续取输出的代码单元。
@dataclass(eq=False)
class Cell:
    id: Key

# 返回代码单元的中间输出或最终结果。
class CellOutput(NamedTuple):
    id: Key
    output: Value

class Finished(NamedTuple):
    output: Value
    result: Value

CellResult = CellOutput | Finished

# 在共享存储中执行代码，嵌套调用沿用本步的 Invoke。
def StartCell(q: Task, s: StepContext, source: str) -> Cell | Error: ...

# 读取新增输出，按需终止，结束后关闭工具分派。
def ReadCell(cell: Cell, wait: int, stop: bool) -> CellResult | Error: ...

# 启动代码单元并等待首批输出，保留继续读取所需的句柄。
def ExecuteCell(q: Task, s: StepContext, source: str, wait: int) -> CellResult | Error:
    cell = StartCell(q, s, source)
    if isinstance(cell, Error):
        return cell
    q.runtime.cells[cell.id] = cell
    return PollCell(q.turn.thread, cell.id, wait)

# 读取代码单元的后续输出，也可请求终止执行。
def PollCell(t: Thread, id: Key, wait: int, stop: bool = False) -> CellResult | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    cell = v.cells.get(id)
    if cell is None:
        return Error("Expired")
    result = ReadCell(cell, wait, stop)
    if isinstance(result, Finished):
        Take(v.cells, id)
    return result

# endregion

# region 文件编辑与差异

# 区分完整写入、部分写入和差异不确定。
class Applied(NamedTuple): diff: list[Value]

class EditFailed(NamedTuple):
    reason: str
    diff: list[Value]

class Uncertain(NamedTuple): reason: str

EditResult = Applied | EditFailed | Uncertain

# 把单项修改写入工作区。
def ApplyEdit(env: Environment, edit: Value, grant: Permissions) -> EditResult: ...

# 将已写入的变化计入本轮工作区差异。
def TrackChanges(q: Task, env: Environment, diffs: list[Value]) -> None: ...

# 标记本轮差异不再可靠。
def InvalidateDiff(q: Task) -> None: ...

# 取可确认的本轮净变化。
def NetDiff(q: Task) -> Value | None: ...

# 逐项修改文件并跟踪差异，已写入的内容对共享工作区的线程可见。
def ApplyPatch(q: Task, env: Environment, edits: list[Value], grant: Permissions) -> EditResult:
    diffs = []
    for edit in edits:
        match ApplyEdit(env, edit, grant):
            case Applied(d):
                diffs = Concat(diffs, d)
            case EditFailed(why, partial):
                diffs = Concat(diffs, partial)
                TrackChanges(q, env, diffs)
                return EditFailed(why, diffs)
            case Uncertain(why):
                InvalidateDiff(q)
                return Uncertain(why)
    TrackChanges(q, env, diffs)
    return Applied(diffs)

# endregion
# endregion


# region 五、线程历史与生命周期

# region 历史回放与上下文重建

# 选出回滚后仍有效的检查点和后缀。
@dataclass
class ReplayPlan:
    base: Checkpoint | None
    suffix: History

# 从后向前按用户轮次处理回滚，去掉撤回的记录和孤立的 TurnContext。
def Surviving(h: History) -> ReplayPlan: ...

# 从含用户输入或完整环境快照的有效轮次恢复设置，缺失时读检查点。
def PreviousSettings(plan: ReplayPlan) -> Settings | None: ...

# 恢复旧摘要、保留标记或尚未写入上下文的历史消息。
def ReplayLegacy(s: ContextState, e: Metadata) -> None: ...

# 取最后一条持久化的轮次开始记录。
def LastStart(h: History) -> TurnId | None: ...

# 只为缺少序号的条目补号，保留从旧窗口带来的标记。
def StampMissing(s: ContextState) -> None:
    for x in s.items:
        if x.sequence is None:
            Stamp(s, x)

# 从条目恢复采样进度。旧输入缺少序号时排在已采样范围之后。
def RestoreProgress(s: ContextState) -> None:
    s.sequence = 0
    s.sampledThrough = 0
    for x in s.items:
        if x.sequence is not None:
            s.sequence = Max(s.sequence, x.sequence)
        s.sampledThrough = Max(s.sampledThrough, x.sampledThrough)
    s.sequence = Max(s.sequence, s.sampledThrough)
    StampMissing(s)

# 从有效检查点重放历史，重建上下文和轮次状态。工具记录不触发执行。
def Replay(h: History) -> ContextState:
    plan = Surviving(h)
    s = ContextState() if plan.base is None else Snapshot(plan.base.state)
    for e in plan.suffix:
        match e:
            case ModelItem(x):
                s.items = Concat(s.items, [Copy(x)])
            case TurnStarted(id, _, o) if o is not None:
                s.attribution = Attribution(id, Copy(o))
            case TurnContext(id, root, b):
                s.baseline = b
                s.world = Copy(b.world)
                s.baselineTurn = id
                s.baselineRoot = root
            case World(w):
                s.world = Copy(w)
            case TokenCount(_, u):
                s.usage = u
            case LegacySummary(_) | StoredMail(_) | RetainedContext(_) | SavedSessionEnd(_):
                ReplayLegacy(s, e)
            case _:
                pass
    s.lastStarted = LastStart(plan.suffix) or s.lastStarted
    s.previous = PreviousSettings(plan)
    RestoreProgress(s)
    s.generation = Fresh()
    return s

# 查找与轮次 ID 匹配的启动归属。没有匹配项时不借用其他轮次的来源。
def RecordedOptions(t: Thread, id: TurnId) -> Options:
    s = Runtime(t).state if Loaded(t) else Replay(Prefix(Head(t)))
    o = Options()
    if s.attribution is not None and s.attribution.id == id:
        o = Copy(s.attribution.options)
    # 旧历史可能只在对应轮次的上下文中保存根轮次 ID。
    if o.root is None and s.baseline is not None and s.baselineTurn == id:
        o.root = s.baselineRoot
    return o

# endregion

# region 关停、卸载与重新加载

# 仅在 v 仍为当前实例时解除注册并释放它，否则报错。
def Unload(t: Thread, v: ThreadRuntime) -> Done | Error: ...

# 取消实例的后台任务，等已完成的请求记账后释放资源。
def StopBackgroundWork(v: ThreadRuntime) -> None: ...

# 刷新并关闭写入器，无持久历史时直接完成。
def FlushAndClose(t: Thread) -> Done | Error: ...

# 等待已认领收尾的任务释放执行位置。
def WaitForFinish(v: ThreadRuntime) -> Done | Error: ...

# 向树控制器登记写入器关闭失败。
def RecordShutdownFailure(g: AgentTree, why: str) -> None: ...

# 禁止新任务，处理活动任务和未决请求，最后关闭历史写入器。
def StopAndDrain(t: Thread, v: ThreadRuntime) -> Done | Error:
    with Locked(v):
        if Runtime(t) != v:
            return Error("Superseded")
        v.accepting = False
        v.slot = None
        q = v.task
    if q is not None:
        Abort(q, "InterruptedByUser")
    result = WaitForFinish(v)
    if isinstance(result, Error):
        return result
    for key, w in DrainWaiters(v).items():
        ResolveOnce(w.reply, Error("ShutDown"))
    StopBackgroundWork(v)
    result = FlushAndClose(t)
    if isinstance(result, Error):
        RecordShutdownFailure(Tree(t), result.reason)
        Emit(t, Problem(result.reason))
        return result
    return "Done"

# 取走实例中所有尚未应答的请求，关闭后旧请求键不再有效。
def DrainWaiters(v: ThreadRuntime) -> dict[Key, Waiter]:
    with Locked(v):
        pending = v.outstanding
        v.outstanding = {}
        return pending

# 关停并卸载运行实例，保留线程及已写入的历史。
def Shutdown(t: Thread) -> Done | Error:
    v = Runtime(t)
    if v is None:
        return "Done"
    result = StopAndDrain(t, v)
    if isinstance(result, Error):
        return result
    with Locked(t):
        if Runtime(t) != v:
            return Error("Superseded")
        v.status = "ShutDown"
        Publish(t, "ShutdownComplete")
        return Unload(t, v)

# 合并历史所属设置和本次恢复覆盖项。
def ResumeSettings(t: Thread, h: History, delta: Changes) -> Settings | Error: ...

# 判断当前实例能否满足显式设置。
def OverridesConflict(t: Thread, delta: Changes) -> bool: ...

# 原子核对空闲和订阅条件，成功时关停并卸载。
def TryUnloadIdle(t: Thread, v: ThreadRuntime) -> bool: ...

# 等待源运行实例关停及所有历史写入器关闭。
def AwaitWriters(g: AgentTree) -> Done | Error: ...

# 回收已停实例，以原树身份装入新控制器并解除启动限制。
def ReplaceController(g: AgentTree) -> Done | Error: ...

# 加载已有线程，通常复用原实例。空闲、无订阅且允许直接输入时才尝试按新配置重载。
def Resume(t: Thread, overrides: Changes | None = None) -> ThreadRuntime | Error:
    overrides = overrides or {}
    if Tree(t).closing:
        if not IsRoot(t):
            return Error("ParentNotLoaded")
        result = AwaitWriters(Tree(t))
        if isinstance(result, Error):
            return result
        result = ReplaceController(Tree(t))
        if isinstance(result, Error):
            return result
    v = Runtime(t)
    if v is not None:
        if not v.accepting:
            return Error("ServerDraining")
        if Flag(t.settings, "isolated"):
            return Error("IsolatedThread")
        if not OverridesConflict(t, overrides):
            return v
        if not DirectInputAllowed(t) or t.subscribers or Occupied(t):
            return v
        if not TryUnloadIdle(t, v):
            return Runtime(t) or Error("Superseded")
    if not DirectInputAllowed(t):
        a = Parent(t)
        if a is None:
            return Error("ParentNotLoaded")
        if not Loaded(a):
            return Error("ParentNotLoaded")
        return EnsureLoaded(t)
    h = Prefix(Head(t))
    s = ResumeSettings(t, h, overrides)
    if isinstance(s, Error):
        return s
    return Open(t, s, h)

# endregion

# region 轮次边界与历史定位

# 指定历史截取边界。Through 包含指定轮次，BeforeUser 的下标从 0 开始。
class BeforeTurn(NamedTuple): id: TurnId

class Through(NamedTuple): id: TurnId

class BeforeUser(NamedTuple): index: int

Cut = BeforeTurn | Through | BeforeUser | Literal["Latest"]

# 定位历史中的一轮，end 为空表示未结束。
@dataclass
class Boundary:
    id: TurnId | None
    start: HistoryPosition
    end: HistoryPosition | None
    explicit: bool

# 按历史顺序定位有效轮次，旧记录可按用户消息推断。
def Boundaries(p: HistoryPosition, visible: bool) -> list[Boundary]: ...

# 取第 n 条有效用户消息前的位置。
def UserBoundary(p: HistoryPosition, n: int) -> HistoryPosition | None: ...

# 取下一条显式轮次起点。
def NextTurnStart(p: HistoryPosition, b: Boundary) -> HistoryPosition | None: ...

# 在同一个历史快照内定位客户端可见的轮次，防止把其他线程的同名轮次当作目标。
def VisibleTurn(t: Thread, r: Turn, p: HistoryPosition) -> Boundary | Error:
    if r.thread != t:
        return Error("WrongThread")
    for b in Boundaries(p, visible=True):
        if b.id == Id(r):
            return b
    return Error("UnknownTurn")

# 取指定轮次开始前的位置，前缀排除整轮。
def Before(t: Thread, r: Turn, p: HistoryPosition | None = None) -> HistoryPosition | Error:
    if p is None:
        p = Head(t)
    b = VisibleTurn(t, r, p)
    if isinstance(b, Error):
        return b
    if not b.explicit:
        return Error("MissingTurnStart")
    return b.start

# 取指定轮次结束后的位置。旧格式保留到下一个显式起点之前。
def After(t: Thread, r: Turn, p: HistoryPosition | None = None) -> HistoryPosition | Error:
    if p is None:
        p = Head(t)
    b = VisibleTurn(t, r, p)
    if isinstance(b, Error):
        return b
    if b.end is None:
        return Error("TurnInProgress")
    if Paginated(t):
        return b.end
    if not b.explicit:
        return Error("MissingTurnStart")
    return NextTurnStart(p, b) or p

# 查找末尾未结束的轮次，旧记录可能没有持久化的轮次 ID。
def UnfinishedTurn(p: HistoryPosition) -> Boundary | None:
    xs = Boundaries(p, visible=False)
    if xs == []:
        return None
    b = xs[Length(xs) - 1]
    return b if b.end is None else None

# 将截取条件转换成固定的历史位置。用户下标越界时去掉尚未结束的尾轮。
def Position(t: Thread, k: Cut) -> HistoryPosition | Error:
    p = Head(t)
    match k:
        case "Latest":
            return p
        case BeforeTurn(id):
            return Before(t, TurnFor(t, id), p)
        case Through(id):
            return After(t, TurnFor(t, id), p)
        case BeforeUser(n):
            if n < 0:
                return Error("InvalidIndex")
            u = UserBoundary(p, n)
            if u is not None:
                return u
            b = UnfinishedTurn(p)
            return p if b is None else b.start

# endregion

# region 分叉与回退

# 区分历史来源、直接父子和附属关系。
Relation = Literal["DerivedFrom", "ChildOf", "AttachedTo"]

# 记录新线程和来源的关系，只有 ChildOf 决定直接父线程。
def Link(b: Thread, k: Relation, a: Thread) -> None:
    match k:
        case "DerivedFrom":
            b.source = a
        case "AttachedTo":
            b.attached = a
        case "ChildOf":
            b.parent = a

# 根据来源线程和覆盖项为独立分叉选取设置。
def ForkSettings(a: Thread, delta: Changes) -> Settings | Error: ...

# 有目标存储时复制来源目标，延迟自动执行。
def CopyDeferredGoal(a: Thread, b: Thread) -> Done | Error: ...

# 仅为副本生成未完成轮次的中断记录，源线程的任务和等待者保持原样。
def CloseCopy(p: HistoryPosition, marker: list[Item]) -> History:
    b = UnfinishedTurn(p)
    if b is None:
        return []
    return Concat([ModelItem(x) for x in marker], [TurnAborted(b.id, "InterruptedByUser")])

# 从选定前缀创建独立线程。附属关系和历史来源都不使它成为子 Agent。
def Fork(
    a: Thread, k: Cut = "Latest", overrides: Changes | None = None, attach: bool = False,
    deferGoal: bool = False,
) -> Thread | Error:
    overrides = overrides or {}
    p = Position(a, k)
    if isinstance(p, Error):
        return p
    s = ForkSettings(a, overrides)
    if isinstance(s, Error):
        return s
    if attach and (not LocalStore(a) or not Paginated(a)):
        return Error("AttachmentUnsupported")
    if attach and (s.ephemeral or deferGoal):
        return Error("InvalidAttachmentOptions")
    if deferGoal and s.ephemeral:
        return Error("CannotDeferGoal")
    h = [] if isinstance(k, BeforeUser) else CloseCopy(p, InterruptGuidance(s))
    if attach:
        h = Concat(h, ["AttachedBoundary"])
    b = Start(s, p, h)
    if isinstance(b, Error):
        return b
    Link(b, "DerivedFrom", a)
    if attach:
        Link(b, "AttachedTo", a)
    if deferGoal:
        result = CopyDeferredGoal(a, b)
        if isinstance(result, Error):
            return result
    return b

# 取当前存储段的标识。
def Segment(t: Thread) -> Key: ...

# 原段仍有效时切换到以 p 为基底的新段。
def ReplaceIfCurrent(t: Thread, old: Key, p: HistoryPosition) -> Done | Error: ...

# 用指定轮次之前的历史替换当前历史段，拒绝覆盖已切换的段。
def ReplaceBaseBefore(t: Thread, id: TurnId) -> Done | Error:
    old = Segment(t)
    p = Position(t, BeforeTurn(id))
    if isinstance(p, Error):
        return p
    return ReplaceIfCurrent(t, old, p)

# 将原线程退回指定轮次开始前，保留身份和订阅，工作区文件保持原样。
def Revert(t: Thread, id: TurnId) -> Thread | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    if not Persistent(t) or not Paginated(t):
        return Error("RevertUnsupported")
    if not DirectInputAllowed(t):
        return Error("DirectInputDenied")
    result = StopAndDrain(t, v)
    if isinstance(result, Error):
        return result
    s = t.settings
    result = Unload(t, v)
    if isinstance(result, Error):
        return result
    result = ReplaceBaseBefore(t, id)
    # 替换失败时仍要尝试从当前历史重载。
    reopened = Open(t, s, Prefix(Head(t)))
    if isinstance(reopened, Error):
        return reopened
    if isinstance(result, Error):
        return result
    return t

# endregion

# region 临时分叉采样

# 沿用源线程设置，关闭样本线程的持久化。
def EphemeralSettings(t: Thread) -> Settings: ...

# 标明样本来自仍在运行的轮次。
def SnapshotNotice() -> Item: ...

# 截获首次生成并阻止其中的工具分派，遇到交互、终止、取消或超时即失败。
def InterceptFirstGeneration(t: Thread) -> Future[Value | Error]: ...

# 在临时分叉中截取首次生成，不执行其中的工具调用。
def Sample(t: Thread, expected: TurnId, x: Input, allowRunning: bool = False) -> Value | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    if not Persistent(t) or not IsRoot(t):
        return Error("InvalidSampleSource")
    if not isinstance(x.body, UserInput) or not DirectPayload(x):
        return Error("EmptyInput")
    if not allowRunning and v.status == "Running":
        return Error("NotIdle")
    generation = v.state.generation
    result = Flush(t)
    if isinstance(result, Error):
        return result
    p = Head(t)
    xs = Boundaries(p, visible=True)
    if xs == []:
        return Error("UnknownTurn")
    last = xs[Length(xs) - 1]
    if last.id != expected:
        return Error("Mismatch")
    if not allowRunning and last.end is None:
        return Error("TurnInProgress")
    s = EphemeralSettings(t)
    marker = [] if allowRunning else InterruptGuidance(s)
    b = Start(s, p, CloseCopy(p, marker))
    if isinstance(b, Error):
        return b
    Link(b, "DerivedFrom", t)
    try:
        capture = InterceptFirstGeneration(b)
        if last.end is None:
            x.extra = Concat(x.extra, [SnapshotNotice()])
        match Submit(b, x, "StartIfIdle"):
            case Started(_, _):
                pass
            case NotSubmitted(why) | Error(why):
                return Error(why)
        y = capture.result()
        if isinstance(y, Error):
            return y
        result = Shutdown(b)
        if isinstance(result, Error):
            return result
        if not allowRunning and (Runtime(t) != v or v.state.generation != generation):
            return Error("SourceChanged")
        return y
    finally:
        if Loaded(b):
            Note(b, Shutdown(b))

# endregion

# region 归档、恢复与删除

# 只沿 ChildOf 收集后代，按先子后父的顺序返回，包含 t。
def SpawnSubtree(t: Thread) -> list[Thread] | Error: ...

# 关停并移除订阅，阻止写入器与存储变更并发。
def PrepareRemoval(t: Thread) -> Done | Error: ...

# 锁定整组写入器，归档并返回实际变化的线程。
def ArchiveStored(group: list[Thread]) -> list[Thread] | Error: ...

# 恢复同次归档的关联线程并更新归档状态。
def RestoreArchived(t: Thread, group: list[Thread]) -> list[Thread] | Error: ...

# 核对可删除的根和完整子树。
def ValidateDeletionRoot(t: Thread, group: list[Thread]) -> Done | Error: ...

# 判断是否为已保存的附属对话。
def SavedSideChat(b: Thread) -> bool: ...

# 检查组外仍依赖这些记录的线程。
def CheckDeletionDependencies(group: list[Thread]) -> Done | Error: ...

# 按给定顺序删除持久记录，返回已删除线程。
def DeleteStored(group: list[Thread]) -> list[Thread] | Error: ...

# 归档指定线程及其子 Agent。普通分叉保持独立。
def Archive(t: Thread) -> list[Thread] | Error:
    if Loaded(t) and Persistent(t):
        result = Materialize(t)
        if isinstance(result, Error):
            return result
    group = SpawnSubtree(t)
    if isinstance(group, Error):
        return group
    for b in group:
        result = PrepareRemoval(b)
        if isinstance(result, Error):
            return result
    return ArchiveStored(group)

# 恢复已归档的线程与相关子 Agent，无法枚举子树时只尝试当前线程。
def Unarchive(t: Thread) -> list[Thread] | Error:
    group = SpawnSubtree(t)
    if isinstance(group, Error):
        Note(t, group)
        group = [t]
    return RestoreArchived(t, group)

# 删除线程和子 Agent，也可一并删除指定的附属对话及其子树。
def Delete(t: Thread, sideChats: list[Thread] | None = None) -> list[Thread] | Error:
    sideChats = sideChats or []
    group = SpawnSubtree(t)
    if isinstance(group, Error):
        return group
    result = ValidateDeletionRoot(t, group)
    if isinstance(result, Error):
        return result
    for b in sideChats:
        if not LocalStore(t) or not SavedSideChat(b) or b.attached != t or b.source != t:
            return Error("InvalidSideChat")
        subtree = SpawnSubtree(b)
        if isinstance(subtree, Error):
            return subtree
        group = Concat([x for x in subtree if x not in group], group)
    result = CheckDeletionDependencies(group)
    if isinstance(result, Error):
        return result
    for b in group:
        result = PrepareRemoval(b)
        if isinstance(result, Error):
            return result
    return DeleteStored(group)

# endregion
# endregion


# region 六、长对话与持续任务

# region 压缩时机与窗口重置

# 标明压缩发生的时机。
Phase = Literal[
    "Manual", "ModelChange", "BeforeInput", "FirstRequest", "MidTurn",
    "AfterAnswer",
]

# 区分本地摘要、远端压缩和预算窗口重建。
CompactionMode = Literal["Local", "Remote", "WindowReset"]

# 标识候选生成时的历史、账户和模型。
@dataclass(frozen=True)
class Attempt:
    generation: Key
    owner: Key | None
    model: Model
    hash: str | None

# 固定压缩前缀和替换窗口所用的设置。
@dataclass
class Source:
    state: ContextState
    attempt: Attempt
    settings: Settings

# 保存尚未应用的压缩结果。
@dataclass
class Candidate:
    source: Source
    items: list[Item]

# 返回实际送入摘要器的内容、摘要和用量。
@dataclass
class SummaryResult:
    input: list[Item]
    summary: list[Item]
    usage: Usage

# 取当前模型账户的身份。
def AuthOwner(t: Thread) -> Key | None: ...

# 取模型的压缩兼容性标识。
def CompactionHash(m: Model) -> str | None: ...

# 选择本地或远端摘要器。
def Compactor(m: Model) -> CompactionMode: ...

# 校验手动压缩的可用性和线程状态。
def ValidateCompaction(t: Thread) -> Done | Error: ...

# 检查本轮和当前阶段是否允许自动压缩。
def InlineAllowed(q: Task, phase: Phase) -> bool: ...

# 判断本阶段是否应压缩，轮末可使用更低的触发阈值。
def LimitReached(q: Task, phase: Phase) -> bool: ...

# 判断当前上下文是否已达到令牌上限。
def TokenLimitReached(q: Task) -> bool: ...

# 判断切换到较小窗口后是否会超限。
def Downshift(q: Task, old: Model) -> bool: ...

# 登记 new_context 请求，由执行循环在工具收尾后切换窗口。
def RequestWindowReset(t: Thread) -> Accepted | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    if not Flag(t.settings, "autoCompact"):
        return Error("ResetDisabled")
    v.reset = True
    return "Accepted"

# 启动独立的手动压缩轮次，发布与其对应的开始和终态事件。
def ManualCompact(t: Thread) -> Turn | Error:
    result = ValidateCompaction(t)
    if isinstance(result, Error):
        return result
    old = CurrentTask(t)
    if old is not None:
        Abort(old, "Replaced")
    r = TurnFor(t, NewTurnId())
    q = Register(t, r, "CompactTask", t.settings)
    if isinstance(q, Error):
        return q

    # 执行本次手动压缩并结束轮次。
    def run_compaction() -> None:
        Emit(t, TurnStarted(Id(r), q.root, None))
        y = Compact(q, "Manual")
        Finish(q, y if isinstance(y, Error) else None)

    Launch(run_compaction)
    return r

# 取本步固定的设置。首步准备前和手动压缩使用本轮的当前设置。
def StepSettings(q: Task) -> Settings:
    return q.next if q.step is None else q.step.settings

# 在当前任务中按需自动压缩，返回窗口是否发生切换。
def MaybeCompact(q: Task, phase: Phase) -> bool | Error:
    v = q.runtime
    s = StepSettings(q)
    if not Flag(s, "autoCompact") or not InlineAllowed(q, phase):
        return False
    if phase == "AfterAnswer":
        if Flag(s, "tokenBudget") or not Flag(s, "postTurn"):
            return False
        if HasDeliverableInput(q) or q.cancelled:
            return False
    window = v.state.window
    if phase == "BeforeInput" and v.state.previous is not None:
        old = v.state.previous.model
        a = CompactionHash(old)
        b = CompactionHash(s.model)
        if (a is not None and b is not None and a != b) or Downshift(q, old):
            result = Compact(q, "ModelChange", old)
            if isinstance(result, Error):
                return result
    reset = phase == "MidTurn" and v.reset
    if reset:
        v.reset = False
    if reset or LimitReached(q, phase) or Ready(v.candidate):
        result = Compact(q, phase, reset=reset)
        if isinstance(result, Error):
            return result
    return v.state.window != window

# endregion

# region 摘要生成与上下文保留

# 执行替换前钩子，失败时保留当前窗口。
def PreCompact(q: Task, phase: Phase) -> Done | Error: ...

# 执行替换后钩子，失败不撤销已安装的窗口。
def PostCompact(q: Task, phase: Phase) -> Done | Error: ...

# 按替换设置重建基线，后台候选使用截取前缀时的环境。
def WindowBaseline(q: Task, p: Source) -> Baseline: ...

# 找出前台压缩期间追加的目标修改。
def GoalEditsSince(t: Thread, p: Source) -> list[Item]: ...

# 标识当前前缀的适用条件。只追加条目不会改变历史版本。
def CurrentAttempt(q: Task, m: Model) -> Attempt:
    return Attempt(q.runtime.state.generation, AuthOwner(q.turn.thread), m, CompactionHash(m))

# 在调用方持有上下文锁时复制前缀，分开记录摘要模型和新窗口的设置。
def CaptureSource(q: Task, m: Model) -> Source:
    return Source(Snapshot(q.runtime.state), CurrentAttempt(q, m), Copy(StepSettings(q)))

# 压缩当前上下文。预算模式直接切换窗口，采用候选后仍超限时至多再做一次前台压缩。
def Compact(
    q: Task, phase: Phase, using: Model | None = None, reset: bool = False,
) -> bool | Error:
    if using is None:
        using = StepSettings(q).model
    t = q.turn.thread
    v = q.runtime
    result = CheckBudget(Tree(t))
    if isinstance(result, Error):
        return result
    result = PreCompact(q, phase)
    if isinstance(result, Error):
        return result
    if Flag(StepSettings(q), "tokenBudget"):
        with Locked(v.state):
            p = CaptureSource(q, using)
        b = WindowBaseline(q, p)
        xs = Concat(InitialContext(b), Retain(p.state.items, "WindowReset"))
        with Locked(v.state):
            Install(q, Concat(xs, GoalEditsSince(t, p)), b)
    else:
        needed = phase in {"Manual", "ModelChange"} or reset or LimitReached(q, phase)
        c = TakeCandidate(q, using, wait=needed)
        adopted = c is not None and Adopt(q, c, using)
        if not adopted and not needed:
            return False
        if not adopted or TokenLimitReached(q):
            with Locked(v.state):
                p = CaptureSource(q, using)
            fresh = PrepareReplacement(q, p)
            if isinstance(fresh, Error):
                return fresh
            b = WindowBaseline(q, p)
            xs = AssembleWindow(b, fresh.items, [])
            with Locked(v.state):
                Install(q, Concat(xs, GoalEditsSince(t, p)), b)
    result = PostCompact(q, phase)
    if isinstance(result, Error):
        return result
    return True

# 本地生成摘要，超限时缩短输入再试。
def SummarizeWithOverflowRetry(m: Model, xs: list[Item]) -> SummaryResult | Error: ...

# 调用远端压缩，按兼容性使用备用模型。
def RemoteCompact(m: Model, xs: list[Item], fallback: Model) -> SummaryResult | Error: ...

# 检查单条 Agent 消息的保留上限。
def FitsMailLimit(x: Item) -> bool: ...

# 选取远端压缩后仍需保留的 Agent 消息。
def EligibleMail(xs: list[Item]) -> list[Item]: ...

# 取客户端指定跨窗口保留的条目。
def ClientRetained(xs: list[Item]) -> list[Item]: ...

# 在保留预算内优先保留较新的内容。
def FitNewest(xs: list[Item]) -> list[Item]: ...

# 找出构成当前输入的完整条目组。
def ActiveInput(xs: list[Item]) -> list[Item]: ...

# 按原位置筛选，重叠的选择只保留一次。
def Select(xs: list[Item], keep: list[Item]) -> list[Item]: ...

# 插在序号达到 first 的首项前，找不到时追加。
def InsertSummary(xs: list[Item], summary: list[Item], first: int | None) -> list[Item]: ...

# 取最终压缩输入中第一封尚未经过普通采样的邮件序号。
def PendingMailIn(xs: list[Item]) -> int | None:
    through = 0
    for x in xs:
        through = Max(through, x.sampledThrough)
    for x in xs:
        if x.kind == "Mail" and x.sequence is not None and x.sequence > through:
            return x.sequence
    return None

# 为同一快照生成摘要与保留项。即使候选随后被放弃，已消耗的用量仍计入预算。
def PrepareReplacement(q: Task, p: Source) -> Candidate | Error:
    m = p.attempt.model
    mode = Compactor(m)
    if mode == "Local":
        y = SummarizeWithOverflowRetry(m, p.state.items)
    else:
        y = RemoteCompact(m, p.state.items, p.settings.model)
    if isinstance(y, Error):
        return y
    result = Account(q, y.usage, sampling=False)
    if isinstance(result, Error):
        return result
    first = PendingMailIn(y.input)
    kept = Retain(y.input, mode, first)
    return Candidate(p, InsertSummary(kept, y.summary, first))

# 按压缩方式筛选条目，保留原始顺序和固定项。
def Retain(xs: list[Item], mode: CompactionMode, first: int | None = None) -> list[Item]:
    pending = [
        x for x in xs
        if x.kind == "Mail" and first is not None and x.sequence is not None
        and x.sequence >= first and FitsMailLimit(x)
    ]
    match mode:
        case "Local":
            eligible = Concat([x for x in xs if x.kind == "User"], pending)
        case "Remote":
            users = [x for x in xs if x.kind in {"User", "HookContext"}]
            mail = Concat(EligibleMail(xs), Concat(ClientRetained(xs), pending))
            eligible = Concat(users, mail)
        case "WindowReset":
            eligible = ClientRetained(xs)
    keep = Concat([x for x in xs if x.pinned], FitNewest(Select(xs, eligible)))
    return Select(xs, Concat(keep, ActiveInput(xs)))

# endregion

# region 后台压缩与窗口替换

# 检查后台开关、临近阈值、首请求建立情况和关停状态。
def CanPrepare(q: Task, phase: Phase) -> bool: ...

# 判断是否有已完成的后台结果。
def Ready(job: Future[T] | None) -> bool: ...

# 为当前步骤预先生成远端摘要。实例持有后台任务，连续相同的尝试只启动一次。
def PrepareCandidate(q: Task, phase: Phase) -> None:
    if not CanPrepare(q, phase) or Tree(q.turn.thread).exhausted:
        return
    s = StepSettings(q)
    if not Flag(s, "autoCompact") or Flag(s, "tokenBudget") or Compactor(s.model) != "Remote":
        return
    if TokenLimitReached(q) or (phase == "AfterAnswer" and LimitReached(q, phase)):
        return
    v = q.runtime
    with Locked(v.state):
        if q.cancelled or not v.accepting or v.state.items == []:
            return
        if v.attempted == CurrentAttempt(q, s.model):
            return
        p = CaptureSource(q, s.model)
        v.attempted = p.attempt
        v.candidate = Launch(PrepareReplacement, q, p)

# 取走兼容的候选。需要前台压缩时才等尚未完成的请求，等待时放开上下文锁。
def TakeCandidate(q: Task, using: Model, wait: bool) -> Candidate | None:
    v = q.runtime
    with Locked(v.state):
        job = v.candidate
        if job is None:
            return None
        if not wait and not Ready(job):
            return None
        v.candidate = None
        if v.attempted != CurrentAttempt(q, using):
            return None
    y = job.result()
    return None if isinstance(y, Error) else y

# 检查前缀中的路径等引用在后缀中是否仍有相同含义。
def CompatibleBaseline(old: WorldState | None, now: WorldState) -> bool: ...

# 保留后缀已反映的环境变化，标记新窗口需重新获取的部分。
def RefreshVolatile(w: WorldState) -> WorldState: ...

# 区分固定前缀和插回输入附近的初始上下文。
def SplitInitial(b: Baseline) -> tuple[list[Item], list[Item]]: ...

# 尾部有输入时放在尾部前，否则放在最后输入或摘要前。
def InsertInitial(xs: list[Item], initial: list[Item], tail: list[Item]) -> list[Item]: ...

# 根据替换后的上下文重新估算窗口占用。
def RecomputeContextUsage(t: Thread) -> None: ...

# 校验并采用后台候选。前缀被替换或截断时放弃，单纯追加的条目仍留在末尾。
def Adopt(q: Task, c: Candidate, using: Model) -> bool:
    p = c.source
    s = q.runtime.state
    b = WindowBaseline(q, p)
    with Locked(s):
        key = CurrentAttempt(q, using)
        n = Length(p.state.items)
        if key != p.attempt or Length(s.items) < n:
            return False
        if not CompatibleBaseline(s.world, b.world):
            return False
        tail = s.items[n:]
        xs = AssembleWindow(b, c.items, tail)
        b.world = RefreshVolatile(s.world or b.world)
        Install(q, xs, b)
        return True

# 将初始上下文插回压缩结果，再接上快照之后新增的条目。
def AssembleWindow(b: Baseline, xs: list[Item], tail: list[Item]) -> list[Item]:
    (prefix, initial) = SplitInitial(b)
    return Concat(prefix, Concat(InsertInitial(xs, initial, tail), tail))

# 切换活动窗口，向历史追加检查点。此前的轮次仍可在原有记录中查阅。
def Install(q: Task, xs: list[Item], b: Baseline) -> None:
    t = q.turn.thread
    v = q.runtime
    s = v.state
    s.items = Copy(xs)
    s.window = Fresh()
    s.generation = Fresh()
    StampMissing(s)
    if s.items != []:
        s.items[0].sampledThrough = s.sampledThrough
    s.baseline = b
    s.world = Copy(b.world)
    s.baselineTurn = Id(q.turn)
    s.baselineRoot = q.root
    s.previous = b.settings
    v.reset = False
    TryAppend(t, [
        Checkpoint(Snapshot(s)),
        TurnContext(Id(q.turn), q.root, b),
        SettingsApplied(t.settings),
    ])
    RecomputeContextUsage(t)

# endregion

# region 跨线程记忆

class MemoryStore: ...                           # 保存可复用的历史摘要、原始记忆和整理结果。

# 记录从单个线程提取的摘要与记忆内容。
@dataclass
class Memory:
    summary: str
    raw: str

# 标记该线程能否作为记忆来源。
MemoryMode = Literal["Enabled", "DisabledForMemory", "Polluted"]

# 写入记忆生成资格并更新存储记录。
def SaveMemoryMode(t: Thread, mode: MemoryMode) -> Done | Error: ...

# 判断上下文是否含会影响记忆生成资格的外部内容。
def ExternalContext(xs: list[Item]) -> bool: ...

# 取当前账户和工作区对应的记忆存储。
def StoreFor(t: Thread) -> MemoryStore | None: ...

# 检查本次记忆提取和整理的用量配额。
def MemoryQuotaAvailable(t: Thread) -> bool: ...

# 移除超过保留期的记忆。
def PruneExpiredMemories(store: MemoryStore) -> None: ...

# 按资格和配额选取历史线程，排除当前线程。
def EligiblePastThreads(store: MemoryStore, t: Thread) -> list[Thread]: ...

# 独占认领尚未提取的历史前缀，离开作用域时释放。
def ClaimHistory(t: Thread) -> ContextManager[HistoryPosition | None]: ...

# 过滤敏感内容并生成摘要和原始记忆。
def ExtractRedacted(h: History) -> Memory | Error: ...

# 保存结果及对应进度。
def SaveExtraction(t: Thread, p: HistoryPosition, m: Memory) -> Done | Error: ...

# 申请独占整理记忆工作区的权限。
def ClaimWorkspace(store: MemoryStore) -> ContextManager[Lock | None]: ...

# 选择并同步近期和相关的提取结果，返回是否需要重新整理。
def SyncMemoryInputs(store: MemoryStore) -> bool | Error: ...

# 在受限执行环境中生成长期记忆。
def RunConsolidation(store: MemoryStore) -> Done | Error: ...

# 确认本次整理完成的输入版本。
def MarkConsolidated(store: MemoryStore) -> Done | Error: ...

# 读取当前工作区适用的使用说明和记忆摘要。
def ReadMemoryFragments(t: Thread) -> list[Item]: ...

# 设置线程是否参与记忆生成，已有记忆的读取另行控制。
def SetMemoryMode(t: Thread, mode: MemoryMode) -> Done | Error:
    if not Persistent(t):
        return Error("NotPersistent")
    result = Materialize(t)
    if isinstance(result, Error):
        return result
    result = Flush(t)
    if isinstance(result, Error):
        return result
    result = SaveMemoryMode(t, mode)
    if isinstance(result, Error):
        return result
    return Flush(t)

# 识别影响记忆资格的外部上下文，按策略停止从本线程生成新记忆。
def CheckMemorySource(t: Thread, xs: list[Item]) -> None:
    if (
        Persistent(t) and Flag(t.settings, "disableMemoryOnExternalContext")
        and ExternalContext(xs)
    ):
        Note(t, SaveMemoryMode(t, "Polluted"))

# 从符合条件的历史线程提取记忆，再合并到已有记忆中。
def RefreshMemories(t: Thread) -> None:
    if not Persistent(t) or not IsRoot(t) or not Flag(t.settings, "memoryTool"):
        return
    store = StoreFor(t)
    if store is None:
        return
    PruneExpiredMemories(store)
    if not MemoryQuotaAvailable(t):
        return
    for a in EligiblePastThreads(store, t):
        Note(t, ExtractMemory(a))
    Note(t, ConsolidateMemories(store))

# 从单个线程的脱敏历史中提取并保存摘要和原始记忆。
def ExtractMemory(t: Thread) -> Memory | None | Error:
    with ClaimHistory(t) as p:
        if p is None:
            return None
        m = ExtractRedacted(Prefix(p))
        if isinstance(m, Error):
            return m
        result = SaveExtraction(t, p, m)
        if isinstance(result, Error):
            return result
        return m

# 将多个线程的提取结果整理成可复用的长期记忆。
def ConsolidateMemories(store: MemoryStore) -> Done | Error:
    with ClaimWorkspace(store) as claim:
        if claim is None:
            return "Done"
        changed = SyncMemoryInputs(store)
        if isinstance(changed, Error):
            return changed
        if changed:
            result = RunConsolidation(store)
            if isinstance(result, Error):
                return result
        return MarkConsolidated(store)

# 为模型上下文提供记忆使用说明和摘要，关闭读取时返回空序列。
def MemoryContext(t: Thread) -> list[Item]:
    return ReadMemoryFragments(t) if Flag(t.settings, "memoryReading") else []

# endregion

# region 计划与审查

# 核对可读的计划文件是否与获批文本一致。
def ReadableAndMatches(t: Thread, path: str, text: str) -> bool: ...

# 将计划文本分成可注入的上下文条目。
def SplitToFit(t: Thread, text: str) -> list[Item] | Error: ...

# 生成按文件或当前上下文执行计划的用户指令。
def ImplementationInput(path: str | None) -> Input: ...

# 发布本轮计划和步骤进度，计划模式下禁止调用该工具。
def UpdatePlan(q: Task, s: StepContext, steps: Value) -> Done | Error:
    if s.settings.plan:
        return Error("PlanMode")
    Emit(q.turn.thread, PlanUpdated(Id(q.turn), steps))
    return "Done"

# 将获批计划转成执行指令。优先引用内容一致的文件，否则先注入计划正文。
def PrepareApprovedPlan(t: Thread, text: str, path: str | None = None) -> Input | Error:
    if not Loaded(t) or Occupied(t):
        return Error("NotIdle")
    if not Nonempty(text):
        return Error("EmptyPlan")
    if path is not None and ReadableAndMatches(t, path, text):
        return ImplementationInput(path)
    items = SplitToFit(t, text)
    if isinstance(items, Error):
        return items
    result = ClientInject(t, items)
    if isinstance(result, Error):
        return result
    return ImplementationInput(None)

# 为审查目标选择受限设置。
def ReviewSettings(t: Thread, target: Value) -> Settings | Error: ...

# 执行受限审查，提取结构化意见或原始文本。
def RunRestrictedDelegate(q: Task, target: Value) -> Value | None: ...

# 生成退出审查模式的上下文。
def ReviewExitMessage(out: Value | None) -> Item: ...

# 将审查结果转成模型可见的回答。
def ReviewAnswer(out: Value | None) -> Item: ...

# 启动内联审查。父线程进入审查模式，结束时发布终态，启动时没有单独的 TurnStarted。
def Review(t: Thread, target: Value) -> Turn | Error:
    if not Loaded(t):
        return Error("NotLoaded")
    s = ReviewSettings(t, target)
    if isinstance(s, Error):
        return s
    old = CurrentTask(t)
    if old is not None:
        Abort(old, "Replaced")
    r = TurnFor(t, NewTurnId())
    Emit(t, EnteredReviewMode(Id(r), target))
    q = Register(t, r, "ReviewTask", s)
    if isinstance(q, Error):
        ExitReview(t, r, None)
        return q

    # 运行审查，确保只退出一次审查模式。
    def run_review() -> None:
        out = RunRestrictedDelegate(q, target)
        with Locked(q.runtime):
            if CurrentTask(t) == q and not q.reviewExited:
                q.reviewExited = True
                ExitReview(t, r, out)
        Finish(q, None)

    Launch(run_review)
    return r

# 退出审查模式，把审查意见写入上下文并通知客户端。
def ExitReview(t: Thread, r: Turn, out: Value | None) -> None:
    Record(t, [ReviewExitMessage(out)])
    Emit(t, ExitedReviewMode(Id(r), out))
    Record(t, [ReviewAnswer(out)])

# endregion

# region 持续目标与进度结算

# 标记目标能否继续推进。
GoalStatus = Literal[
    "ActiveGoal", "Complete", "BlockedGoal", "Paused",
    "GoalBudgetLimited", "UsageLimited",
]

# 保存持续目标、预算和进度。
@dataclass
class Goal:
    id: Key
    objective: str
    limit: float | None
    spent: float
    status: GoalStatus
    deferred: bool

# 区分修改目标、变更状态和清除目标。
class SetObjective(NamedTuple):
    text: str
    limit: int | None

class ChangeStatus(NamedTuple): status: GoalStatus

GoalChange = SetObjective | ChangeStatus | Literal["Clear"]

GoalOrigin = Literal["ByUser", "ByTool"]         # 标明目标变更的授权来源。

# 串行化目标写入和进度结算。
def GoalLock(t: Thread) -> Lock: ...

# 取线程持久保存的目标。
def GoalOf(t: Thread) -> Goal | None: ...

# 检查目标存储、权限和允许的状态转换。
def ValidateGoalChange(t: Thread, change: GoalChange, origin: GoalOrigin) -> Done | Error: ...

# 修改或删除目标前结算未入账的消耗。
def SettlePreviousProgress(t: Thread, g: Goal | None) -> Done | Error: ...

# 先记录用户授权的目标指令。
def RecordGoalInstruction(t: Thread, change: GoalChange) -> Done | Error: ...

# 写入变更后的目标。
def SaveGoal(t: Thread, g: Goal | None, change: GoalChange) -> Goal | Error: ...

# 删除目标，返回是否实际移除。
def DeleteGoal(t: Thread) -> bool | Error: ...

# 把目标变化转成上下文条目。
def GoalNotice(g: Goal) -> Item: ...

# 构造推进目标的内部提示，不增加新的用户授权。
def GoalPrompt(g: Goal) -> Item: ...

# 将尚未结算的进度记入本轮实际关联的目标。
def ChargeGoal(t: Thread, r: Turn) -> Goal | None: ...

# 检查连续执行失败或自动继续却没有进展。
def RepeatedFailure(t: Thread, g: Goal) -> bool: ...

# 保存并公布仍属于该目标的状态变化。
def SetStatus(t: Thread, g: Goal, status: GoalStatus) -> None: ...

# 创建或修改线程目标。用户指令先于目标写入，两次写入可分别失败。
def SetGoal(t: Thread, change: GoalChange, origin: GoalOrigin = "ByUser") -> Goal | Error:
    if not Persistent(t) or change == "Clear":
        return Error("InvalidGoalChange")
    with Locked(GoalLock(t)):
        g = GoalOf(t)
        result = ValidateGoalChange(t, change, origin)
        if isinstance(result, Error):
            return result
        result = SettlePreviousProgress(t, g)
        if isinstance(result, Error):
            return result
        if origin == "ByUser":
            result = RecordGoalInstruction(t, change)
            if isinstance(result, Error):
                return result
        next = SaveGoal(t, g, change)
        if isinstance(next, Error):
            return next
    if Loaded(t):
        TryAppend(t, [GoalUpdated(next)])
    Publish(t, GoalUpdated(next))
    if Loaded(t) and next.status == "ActiveGoal":
        if g is not None and g.id == next.id and g.objective != next.objective:
            v = Runtime(t)
            with Locked(v):
                if v.task is not None:
                    v.pending = Concat(v.pending, [Input(Supplied(GoalNotice(next)))])
                    NotifyInput(t)
        TryAdvanceGoal(t)
    return next

# 结算已有进度并移除目标，只有实际删除后才发布通知。
def ClearGoal(t: Thread, origin: GoalOrigin = "ByUser") -> bool | Error:
    if not Persistent(t):
        return Error("NotPersistent")
    with Locked(GoalLock(t)):
        result = ValidateGoalChange(t, "Clear", origin)
        if isinstance(result, Error):
            return result
        result = SettlePreviousProgress(t, GoalOf(t))
        if isinstance(result, Error):
            return result
        if origin == "ByUser":
            result = RecordGoalInstruction(t, "Clear")
            if isinstance(result, Error):
                return result
        cleared = DeleteGoal(t)
        if isinstance(cleared, Error):
            return cleared
    if cleared:
        Publish(t, "GoalCleared")
    return cleared

# 为可继续的目标尝试自动开新轮，遵守空闲启动、触发邮件和计划模式的限制。
def TryAdvanceGoal(t: Thread) -> None:
    if not Loaded(t) or not Flag(t.settings, "goalTools"):
        return
    with Locked(GoalLock(t)):
        g = GoalOf(t)
        if g is None:
            return
        if g.status != "ActiveGoal" or g.deferred:
            return
        x = Input(Supplied(GoalPrompt(g)))
        Note(t, Submit(t, x, "StartIfIdle"))

# 结算本轮实际关联的目标。若用户已更换目标，不修改新目标的状态。
def SettleGoal(t: Thread, r: Turn, e: Event) -> None:
    with Locked(GoalLock(t)):
        g = ChargeGoal(t, r)
        if g is None:
            return
        current = GoalOf(t)
        if current is None:
            return
        if g.id != current.id:
            return
        if (
            isinstance(e, TurnComplete) and e.error == "UsageLimit"
            and g.status in {"ActiveGoal", "GoalBudgetLimited"}
        ):
            return SetStatus(t, g, "UsageLimited")
        if g.status != "ActiveGoal":
            return
        if g.limit is not None and g.spent >= g.limit:
            return SetStatus(t, g, "GoalBudgetLimited")
        if isinstance(e, TurnComplete) and e.error is not None:
            return SetStatus(t, g, "BlockedGoal")
        if RepeatedFailure(t, g):
            SetStatus(t, g, "BlockedGoal")

# 按工具请求创建目标，已有未完成目标时拒绝覆盖。
def CreateGoalFromTool(t: Thread, objective: str, budget: float | None = None) -> Goal | Error:
    with Locked(GoalLock(t)):
        current = GoalOf(t)
        if current is not None and current.status != "Complete":
            return Error("UnfinishedGoal")
        change = SetObjective(objective, budget)
        result = ValidateGoalChange(t, change, "ByTool")
        if isinstance(result, Error):
            return result
        g = SaveGoal(t, None, change)
        if isinstance(g, Error):
            return g
        Emit(t, GoalUpdated(g))
        return g

# 按工具请求将目标标为完成、受阻或暂停。
def UpdateGoalFromTool(t: Thread, status: GoalStatus) -> Goal | Error:
    if status not in {"Complete", "BlockedGoal", "Paused"}:
        return Error("InvalidGoalStatus")
    with Locked(GoalLock(t)):
        g = GoalOf(t)
        if g is None:
            return Error("NoGoal")
        result = SettlePreviousProgress(t, g)
        if isinstance(result, Error):
            return result
        next = SaveGoal(t, g, ChangeStatus(status))
        if isinstance(next, Error):
            return next
        Emit(t, GoalUpdated(next))
        return next

# endregion
# endregion


# region 七、多 Agent 协作

# region 子 Agent 创建与历史继承

ForkMode = Literal["All", "None"]                # 指定子线程是否读取父线程的模型历史。

# 合并角色、继承设置和权限限制。
def ChildSettings(s: Settings, role: str | None, fork: ForkMode) -> Settings | Error: ...

# 在所属树中检查深度、名称和并发上限，预留名额。
def ReserveChild(a: Thread, s: Settings) -> Key | Error: ...

# 将名额交给成功启动的子线程。
def Commit(slot: Key, b: Thread) -> None: ...

# 释放未提交的名额和子线程，已提交时跳过。
def ReleaseChild(slot: Key, b: Thread | None) -> None: ...

# 取明确允许传给子线程的客户端条目。
def RetainedClientItems(xs: list[Item]) -> list[Item]: ...

# 标记条目来自父上下文，保留相邻配对关系。
def Inherited(xs: list[Item]) -> list[Item]: ...

# 从同一快照读出模型历史和生效的检查点。
def ModelHistory(a: Thread, p: HistoryPosition) -> History | Error: ...

# 判断是否可沿用基线，只有最近的检查点缺少替换历史时才需重建。
def HasModernBaseline(h: History) -> bool: ...

# 将继承前缀与子线程自己的内容隔开。
def ChildBoundary(s: Settings) -> Item: ...

# 按子线程角色调整指令和工具上下文。
def ChildInstructions(h: History, s: Settings, baseline: bool) -> History: ...

# 判断目标是否采用分页历史格式。
def ChildUsesPages(a: Thread, s: Settings) -> bool: ...

# 在父线程所属的树中创建独立运行的子 Agent，投递首个任务后才提交名额。
def Spawn(
    a: Thread, r: Turn, task: Input, role: str | None = None,
    fork: ForkMode | None = None,
) -> Thread | Error:
    if fork is None:
        fork = DefaultFork(a)
    q = RunningTask(a, r)
    if isinstance(q, Error):
        return q
    if q.step is None or not isinstance(task.body, UserInput):
        return Error("InvalidSpawn")
    version = a.settings.agents
    if version == "Disabled":
        return Error("AgentsDisabled")
    if version == "V1" and fork == "All" and role is not None:
        return Error("RoleOverrideDenied")
    s = ChildSettings(q.step.settings, role, fork)
    if isinstance(s, Error):
        return s
    slot = ReserveChild(a, s)
    if isinstance(slot, Error):
        return slot
    b = None
    try:
        h = ChildHistory(a, s, fork)
        if isinstance(h, Error):
            return h
        child = Start(s, h=h, tree=Tree(a))
        if isinstance(child, Error):
            return child
        b = child
        Link(b, "ChildOf", a)
        if fork == "All":
            Link(b, "DerivedFrom", a)
        o = SenderOptions(a, r)
        content = task.body.content
        if version == "V1":
            delivery = SendInput(b, content, o)
        else:
            delivery = Post(b, Message("NewTask", content, o), "TriggerTurn")
        if isinstance(delivery, Error):
            return delivery
        Commit(slot, b)
        Publish(a, Spawned(Id(r), Id(b)))
        return b
    finally:
        ReleaseChild(slot, b)

# 选择子 Agent 的默认历史继承方式。
def DefaultFork(a: Thread) -> ForkMode:
    return "All" if a.settings.agents in {"V2", "V3"} else "None"

# 构造子线程初始历史。None 仍传递显式保留项，All 也会过滤压缩后的内容。
def ChildHistory(a: Thread, s: Settings, fork: ForkMode) -> History | Error:
    if fork == "None":
        xs = Inherited(RetainedClientItems(Context(a)))
        return [ModelItem(x) for x in xs]
    result = Materialize(a)
    if isinstance(result, Error):
        return result
    result = Flush(a)
    if isinstance(result, Error):
        return result
    p = Head(a)
    h = ModelHistory(a, p)
    if isinstance(h, Error):
        return h
    baseline = HasModernBaseline(h)
    keep = a.settings.agents in {"V2", "V3"} and Flag(s, "preservePrefix") and baseline
    if keep:
        h = Concat(h, CloseCopy(p, []))
    h = ProjectForChild(h, keep, baseline, ChildUsesPages(a, s), Flag(s, "tokenBudget"))
    if keep:
        h = Concat(h, [ModelItem(ChildBoundary(s))])
    return ChildInstructions(h, s, baseline)

# 筛选普通条目和检查点中的替换历史，清除检查点内的父线程用量与轮次归属。
def ProjectForChild(
    h: History, keep: bool, baseline: bool, pages: bool, resetWindows: bool,
) -> History:
    result = []
    for e in h:
        match e:
            case ModelItem(x):
                if not InheritItem(x, keep, baseline):
                    continue
                e = ModelItem(Inherited([x])[0])
            case Checkpoint(old):
                s = Snapshot(old)
                s.items = Inherited([x for x in old.items if InheritItem(x, keep, baseline)])
                s.attribution = None
                s.usage = None
                if resetWindows:
                    s.window = Fresh()
                if not baseline:
                    s.baseline = None
                    s.baselineTurn = None
                    s.baselineRoot = None
                    s.previous = None
                    s.world = None
                e = Checkpoint(s)
            case SealedHandoff(_, _):
                continue
            case MailMetadata(_) | StoredMail(_) | RetainedContext(_):
                continue
            case TurnContext(_, _, _) | World(_) if not baseline:
                continue
            case TokenCount(_, _) | GoalUpdated(_) | SettingsApplied(_) if pages:
                continue
            case _:
                pass
        result = Concat(result, [e])
    return result

# 选择子 Agent 可继承的单条上下文，优先采用条目上显式指定的规则。
def InheritItem(x: Item, keep: bool, baseline: bool) -> bool:
    if x.retain is not None:
        return x.retain
    if keep:
        return True
    if x.kind == "AdditionalTools":
        return baseline
    return x.kind in {
        "System", "Developer", "User", "PartialAnswer", "FinalAnswer",
        "StandaloneOutput", "Configuration",
    }

# endregion

# region 消息、派工与唤醒

# 唤醒线程，不新增用户消息或用户授权。
def EmptyWake(opts: Options | None = None, settings: Changes | None = None) -> Input:
    if opts is None:
        opts = Options()
    settings = settings or {}
    return Input("WakeOnly", settings, opts)

# 确认投递已被接受，不能据此断言轮次已启动。
@dataclass
class Delivery:
    recipient: ThreadId
    submission: Key | TurnId

# 区分普通消息、唤醒工作线程和明确派工。
DeliveryMode = Literal["QueueOnly", "WakeWorker", "TriggerTurn"]

# 仅在调用方所属的树中解析可访问的 Agent。
def Resolve(a: Thread, target: str) -> Thread | Error: ...

# 判断接收方是否仍在 Agent 注册表中。
def Known(b: Thread) -> bool: ...

# 判断接收方是否暂时卸载且保留了环境绑定。
def Evicted(b: Thread) -> bool: ...

# 判断交接中的接收方是否需要暂存完成通知。
def ParkingResult(b: Thread, m: Message) -> bool: ...

# 交给原实例的 Receive，逐出期间可拒绝。
def ScheduleDelivery(b: Thread, v: ThreadRuntime, m: Message, id: TurnId) -> Done | Error: ...

# 判断线程是否在持久等待新消息。
def DurableSleep(t: Thread) -> bool: ...

# 取最近一次可继承的唤醒归属，不沿用客户端轮次标识。
def PreviousOrigin(t: Thread) -> Options:
    a = Runtime(t).state.attribution
    if a is None:
        return Options()
    o = Copy(a.options)
    o.client = None
    return o

# 保存发送方、直接父轮次和最初发起工作的根轮次。
def SenderOptions(a: Thread, r: Turn) -> Options:
    root = RootTurnId(a, r)
    return Options(Origin(Id(a), Id(r), root), root, Id(r))

# 向同树 Agent 发消息。V1 提交用户输入，V2 入队，V3 还会触发非根接收方执行。
def Send(a: Thread, target: str, body: Value, r: Turn | None = None) -> Delivery | Error:
    if r is None:
        r = Active(a)
    if r is None or Active(a) != r:
        return Error("NoActiveTurn")
    b = Resolve(a, target)
    if isinstance(b, Error):
        return b
    o = SenderOptions(a, r)
    match a.settings.agents:
        case "V1":
            return SendInput(b, body, o)
        case "V2":
            return Post(b, Message("Letter", body, o), "QueueOnly")
        case "V3":
            return Post(b, Message("Letter", body, o), "WakeWorker")
        case "Disabled":
            return Error("AgentsDisabled")

# 向非根 Agent 派发后续任务，触发接收方处理。
def FollowUp(a: Thread, target: str, body: Value, r: Turn | None = None) -> Delivery | Error:
    if r is None:
        r = Active(a)
    if r is None or Active(a) != r:
        return Error("NoActiveTurn")
    if a.settings.agents not in {"V2", "V3"}:
        return Error("FollowUpUnsupported")
    b = Resolve(a, target)
    if isinstance(b, Error):
        return b
    if IsRoot(b):
        return Error("InvalidTarget")
    return Post(b, Message("NewTask", body, SenderOptions(a, r)), "TriggerTurn")

# 按 V1 用户输入语义投递。追加到现有轮次时仍返回新的提交标识。
def SendInput(b: Thread, body: Value, o: Options, interrupt: bool = False) -> Delivery | Error:
    result = EnsureLoaded(b)
    if isinstance(result, Error):
        return result
    if interrupt:
        RequestInterrupt(b)
    x = Input(UserInput(body), options=o)
    match Submit(b, x):
        case Started(r, _):
            return Delivery(Id(b), Id(r))
        case Steered(_, _):
            return Delivery(Id(b), Fresh())
        case NotSubmitted(why) | Error(why):
            return Error(why)

# 将消息排入投递队列，逐出的接收方可先暂存普通消息。
def Post(b: Thread, m: Message, mode: DeliveryMode) -> Delivery | Error:
    if not Known(b):
        return Error("UnknownAgent")
    m = Copy(m)
    m.trigger = mode == "TriggerTurn" or (mode == "WakeWorker" and not IsRoot(b))
    if not m.trigger:
        m.options.parent = None
    if m.trigger or (not Loaded(b) and not Evicted(b) and m.kind != "ResultMail"):
        result = EnsureLoaded(b)
        if isinstance(result, Error):
            return result
    if m.trigger:
        result = EnsureExecutionCapacity(b)
        if isinstance(result, Error):
            return result
    id = NewTurnId()
    with Locked(b):
        v = Runtime(b)
        if not m.trigger and (v is None or ParkingResult(b, m)):
            b.parked = Concat(b.parked, [m])
        elif v is None:
            return Error("NotLoaded")
        else:
            result = ScheduleDelivery(b, v, m, id)
            if isinstance(result, Error):
                return result
    return Delivery(Id(b), id)

# 接收投递队列中的消息，通知等待者并尝试唤醒线程。
def Receive(b: Thread, v: ThreadRuntime, m: Message, id: TurnId) -> Done | Error:
    with Locked(v):
        if Runtime(b) != v or not v.accepting:
            return Error("ServerDraining")
        v.mail = Concat(v.mail, [m])
    NotifyInput(b)
    Launch(Wake, b, id)
    return "Done"

# 尝试为有消息的空闲线程开启轮次。忙碌时由当前轮次按规则取信。
def Wake(b: Thread, id: TurnId | None = None) -> None:
    if id is None:
        id = NewTurnId()
    v = Runtime(b)
    if v is None:
        return
    with Locked(v):
        if Occupied(b) or not v.accepting or Tree(b).closing or Tree(b).exhausted:
            return
        if v.mail == []:
            if v.recordedMail is None:
                return
            if v.recordedMail <= v.state.sampledThrough:
                v.recordedMail = None
                return
        automatic = (
            IsRoot(b) and Flag(b.settings, "wakeOnMail")
            and not v.interrupted and not b.settings.plan
        )
        if not (HasTriggerMail(v) or DurableSleep(b) or automatic):
            return
        o = TriggerOptions(v.mail) or PreviousOrigin(b)
        x = EmptyWake(o)
        resultMail = any(m.kind == "ResultMail" for m in v.mail)
        if not HasTriggerMail(v) and not resultMail and not AdmitStart(b, x, "MailStart"):
            return
        slot = Fresh()
        v.slot = slot
    try:
        Note(b, Begin(b, x, id, "MailStart", slot))
    finally:
        Release(v, slot)

# 从触发消息中选择启动参数。末条提供设置，首条提供根轮次，父轮次须一致。
def TriggerOptions(ms: list[Message]) -> Options | None:
    xs = [m.options for m in ms if m.trigger]
    if xs == []:
        return None
    o = Copy(xs[Length(xs) - 1])
    parents = {x.parent for x in xs if x.parent is not None}
    o.parent = None
    if Length(parents) == 1:
        for id in parents:
            o.parent = id
    o.root = None if xs[0].parent is None else xs[0].root
    if o.parent is None:
        o.origin = None
    return o

# endregion

# region 结果通知与等待

# 保存操作前观察到的 Agent 身份与状态。
@dataclass
class AgentInfo:
    id: ThreadId
    status: AgentStatus

# 区分收到输入、目标进入终态和超时。
Activity = list[AgentInfo] | Literal["InputReady", "TimeoutReached"]

# 在不加载线程的情况下取 Agent 状态。
def Inspect(b: Thread) -> AgentInfo | Error: ...

# 首个目标结束时，返回全部已完成、失败、关闭或消失的目标。
def ObserveAgents(bs: list[Thread]) -> Future[list[AgentInfo] | Error]: ...

# 原子检查并监听待处理输入和收件箱。
def ObserveInput(v: ThreadRuntime) -> Future[Literal["InputReady"]]: ...

# 通知 V1 的父线程状态观察者。
def NotifyLegacyWatcher(b: Thread, e: Event) -> None: ...

# 向已注册的宿主报告执行结果。
def NotifyHost(b: Thread, r: Turn, status: AgentStatus) -> None: ...

# 向派工方发送完成确认。
def NotifyInitiator(b: Thread, r: Turn, o: Options) -> None: ...

# 按版本和去重规则生成完成或失败通知。
def CompletionMessage(b: Thread, status: AgentStatus) -> Message | None: ...

# 判断 V3 工作线程的原生消息发送是否被拒绝或失败。
def FailedAgentReport(c: Call, y: Item | Error) -> bool: ...

# 报告轮次结果。V3 成功时由子 Agent 自行发送结果正文，失败时仍可通知父线程。
def Report(b: Thread, r: Turn, e: Event) -> None:
    if b.settings.agents == "V1":
        return NotifyLegacyWatcher(b, e)
    if b.settings.agents == "Disabled":
        return
    v = Runtime(b)
    status = v.status
    # 连续拒绝造成的中断向父线程报告失败，子线程自身仍显示中断。
    if (
        isinstance(e, TurnAborted) and e.reason == "InterruptedByUser"
        and e.error == "TooManyDenials"
    ):
        status = Errored("TooManyDenials")
    if status == "Interrupted":
        return
    if (
        isinstance(status, Completed) and v.finishing is not None
        and v.finishing.kind == "CompactTask"
    ):
        return
    if Hosted(b):
        NotifyHost(b, r, status)
    a = Parent(b)
    if a is None:
        return
    if isinstance(status, Completed):
        o = RecordedOptions(b, Id(r))
        if o.parent is not None:
            NotifyInitiator(b, r, o)
        if b.settings.agents == "V3":
            return
    m = CompletionMessage(b, status)
    if m is None:
        return
    Note(b, Post(a, m, "QueueOnly"))

# 等待活动或超时。V1 等目标进入终态，V2、V3 等自身收到消息或追加输入。
def Wait(t: Thread, deadline: Time, targets: list[str] | None = None) -> Activity | Error:
    targets = targets or []
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    if t.settings.agents == "Disabled":
        return Error("AgentsDisabled")
    if t.settings.agents == "V1":
        bs = []
        for target in targets:
            b = Resolve(t, target)
            if isinstance(b, Error):
                return b
            bs = Concat(bs, [b])
        return Race([ObserveAgents(bs), Timeout(deadline)]).result()
    return Race([ObserveInput(v), Timeout(deadline)]).result()

# endregion

# region 中断、停止、逐出与关闭

EvictionResult = Literal["Done", "Busy"]         # 区分已卸载和仍需驻留的线程。

# 判断执行中的采样是否允许在下一条目边界停止。
def StopAtBoundary(q: Task) -> bool: ...

# 停止工具调用和交互，保留已完成的响应条目。
def CancelCalls(q: Task) -> None: ...

# 等待该任务释放执行位置。
def AwaitSlotRelease(v: ThreadRuntime, q: Task) -> Done | Error: ...

# 判断当前工作线程是否可自行停止。
def StoppableWorker(a: Thread) -> bool: ...

# 判断子线程能否释放实例并稍后恢复。
def Evictable(b: Thread) -> bool: ...

# 保存环境和配置，标记为本地逐出。
def SaveBindings(b: Thread) -> None: ...

# 从暂存绑定或父线程恢复配置，并核对所属树。
def RestoreBindings(b: Thread) -> Settings | Error: ...

# 关闭持久化的父子关系并将 b.closed 置为 True。
def MarkSpawnEdgeClosed(b: Thread) -> Done | Error: ...

# 中断目标 Agent，返回中断前的状态。已逐出的工作线程无须为中断重新加载。
def InterruptAgent(a: Thread, target: str) -> AgentInfo | Error:
    b = Resolve(a, target)
    if isinstance(b, Error):
        return b
    version = a.settings.agents
    if version == "Disabled" or (version != "V1" and (b == a or IsRoot(b))):
        return Error("InvalidTarget")
    before = Inspect(b)
    if isinstance(before, Error):
        return before
    v = Runtime(b)
    if v is None:
        return before
    q = v.task
    if q is None:
        RequestInterrupt(b)
        return before
    if version != "V1" and StopAtBoundary(q):
        with Locked(v):
            if v.task != q:
                return before
            q.boundaryStop = True
            v.interrupting = True
            v.interrupted = True
        CancelCalls(q)
        DropWaiters(q)
    else:
        RequestInterrupt(b, q)
    if version == "V3":
        result = AwaitSlotRelease(v, q)
        if isinstance(result, Error):
            return result
    return before

# 停止 V3 工作线程。停止自身时只登记意图，交给本步收尾处理。
def StopAgent(a: Thread, target: str, s: StepContext) -> Done | Error:
    if a.settings.agents != "V3":
        return Error("StopUnsupported")
    b = Resolve(a, target)
    if isinstance(b, Error):
        return b
    if b == a:
        if not StoppableWorker(a):
            return Error("InvalidTarget")
        s.selfStop = True
    else:
        result = InterruptAgent(a, target)
        if isinstance(result, Error):
            return result
    return "Done"

# 卸载可逐出的空闲 Agent，保留线程身份、环境绑定和未读消息。
def Evict(b: Thread) -> EvictionResult | Error:
    with Locked(b):
        v = Runtime(b)
        if v is None:
            return "Busy"
        with Locked(v):
            if not v.accepting or not Evictable(b) or Occupied(b):
                return "Busy"
            v.accepting = False
            SaveBindings(b)
            b.parked = Concat(b.parked, Drain(v.mail))
        result = StopAndDrain(b, v)
        if isinstance(result, Error):
            return result
        result = Unload(b, v)
        if isinstance(result, Error):
            return result
    return "Done"

# 取得目标 Agent 的运行实例。按需加载，并把暂存消息还给原接收方。
def EnsureLoaded(b: Thread) -> ThreadRuntime | Error:
    v = Runtime(b)
    if v is not None:
        return v if v.accepting else Error("ServerDraining")
    if b.closed or not Known(b):
        return Error("UnknownAgent")
    s = RestoreBindings(b)
    if isinstance(s, Error):
        return s
    v = Open(b, s, Prefix(Head(b)))
    if isinstance(v, Error):
        return v
    with Locked(b):
        v.mail = Concat(Drain(b.parked), v.mail)
    return v

# 关闭 V1 目标 Agent 和已加载的后代，返回关闭前的状态。
def CloseAgent(a: Thread, target: str) -> AgentInfo | Error:
    if a.settings.agents != "V1":
        return Error("CloseUnsupported")
    b = Resolve(a, target)
    if isinstance(b, Error):
        return b
    before = Inspect(b)
    if isinstance(before, Error):
        return before
    group = SpawnSubtree(b)
    if isinstance(group, Error):
        return group
    result = MarkSpawnEdgeClosed(b)
    if isinstance(result, Error):
        return result
    for t in group:
        if Loaded(t):
            result = Shutdown(t)
            if isinstance(result, Error):
                return result
    return before

# endregion
# endregion


# region 八、挂起、交接与重启

# region 线程挂起与接续

# 报告是否保留了可恢复的普通轮次。
class Suspended(NamedTuple): id: TurnId

Suspension = Suspended | Literal["NotActive", "UnsupportedTask"]

# 保留未认领的初始输入，按宿主策略保留邮件。
def SaveSuspendedInput(q: Task, first: list[Input], rest: list[Input]) -> Done | Error: ...

# 禁止新启动并异步关停其他成员。
def RequestTreeShutdown(g: AgentTree) -> None: ...

# 挂起根线程的普通任务。先刷新再取消，成功时本线程写入器已关闭，子线程可能仍在清理。
def Suspend(t: Thread) -> Suspension | Error:
    if not IsRoot(t):
        return Error("NotRoot")
    return SuspendOne(t, False)

# 在任务身份不变时取消执行，保留原轮次 ID，跳过正常终态事件。
def SuspendOne(t: Thread, wholeTree: bool) -> Suspension | Error:
    q = CurrentTask(t)
    if q is None:
        return "NotActive"
    if q.kind != "Regular":
        return "UnsupportedTask"
    if not Persistent(t):
        return Error("NotPersistent")
    if Hosted(t) and (q.cancelled or not q.delivered or q.delivering):
        return "UnsupportedTask"
    result = Flush(t)
    if isinstance(result, Error):
        return result
    v = q.runtime
    with Locked(v):
        if v.task != q:
            return "NotActive"
        if Hosted(t) and (q.cancelled or not q.delivered or q.delivering):
            return "UnsupportedTask"
        v.task = None
        v.finishing = q
        v.accepting = False
        q.cancelled = True
    DropWaiters(q)
    CancelAndJoin(q)
    saved = SaveSuspendedInput(q, Drain(q.initial), Drain(v.pending))
    if not wholeTree:
        Tree(t).closing = True
        RequestTreeShutdown(Tree(t))
    StopBackgroundWork(v)
    result = FlushAndClose(t)
    if isinstance(result, Error):
        return result
    if isinstance(saved, Error):
        return saved
    v.finishing = None
    v.status = "ShutDown"
    Publish(t, "ShutdownComplete")
    return Suspended(Id(q.turn))

# 复用指定轮次 ID 启动新任务，不恢复旧等待者，也不添加用户输入。
def Recover(t: Thread, id: TurnId, overrides: Changes | None = None) -> Receipt | Error:
    overrides = overrides or {}
    if not Loaded(t):
        return Error("NotLoaded")
    result = EnsureExecutionCapacity(t)
    if isinstance(result, Error):
        return result
    x = EmptyWake(RecordedOptions(t, id), overrides)
    return BeginIfIdle(t, x, id, "Recovery")

# 以上次启动的轮次为条件开启新轮次。只接受内部条目或空唤醒，计划模式下也可接续。
def Continue(t: Thread, previous: TurnId, x: Input | None = None) -> Receipt | Error:
    if x is None:
        x = EmptyWake()
    if not Loaded(t):
        return Error("NotLoaded")
    match x.body:
        case Supplied(item):
            result = ValidateItems(t, [item])
            if isinstance(result, Error):
                return result
            x.options.client = None
        case "WakeOnly":
            x.options = PreviousOrigin(t)
        case _:
            return Error("InvalidContinuation")
    result = EnsureExecutionCapacity(t)
    if isinstance(result, Error):
        return result
    result = ValidateItems(t, x.extra)
    if isinstance(result, Error):
        return result
    return BeginIfIdle(t, x, NewTurnId(), "Recovery", previous)

# endregion

# region Agent 树的挂起与恢复

# 指定交接后恢复哪些原轮次及何时唤醒空闲根。
@dataclass
class Handoff:
    saved: dict[Thread, TurnId]
    wakeRootAfter: TurnId | None

# 区分可交接的树和不支持挂起的根。
TreeSuspension = Handoff | Literal["Unsupported"]

Receipts = dict[Thread, Receipt]                 # 按接收线程汇总交接后的启动结果。

# 判断子 Agent 是否具有可恢复的持久名称。
def NamedWorker(t: Thread) -> bool: ...

# 从根到目标恢复所属路径上的实例，不启动任务。
def LoadWithAncestors(a: Thread, t: Thread) -> Done | Error: ...

# 有待处理的已存结果时取原根线程最近一轮的 ID。
def WakeRootAfter(a: Thread) -> TurnId | None: ...

# 将尚未投递的子线程结果保存到接收方历史。
def SavePendingResults(t: Thread) -> Done | Error: ...

# 取当前控制器已启动的整树交接任务。
def SuspensionJob(a: Thread) -> Future[Handoff | Error] | None: ...

# 将交接过程绑定到原控制器，调用者离开后仍继续。
def SaveSuspensionJob(a: Thread, job: Future[Handoff | Error]) -> None: ...

# 挂起整棵本地 Agent 树。重复请求复用同一交接任务，预检失败时不阻止新启动。
def SuspendTree(a: Thread) -> TreeSuspension | Error:
    if not IsRoot(a) or Hosted(a) or not Loaded(a):
        return Error("InvalidSuspensionRoot")
    with Locked(Tree(a)):
        job = SuspensionJob(a)
        if job is None:
            q = CurrentTask(a)
            if not Persistent(a) or (q is not None and q.kind != "Regular"):
                return "Unsupported"
            Tree(a).closing = True
            job = Launch(DrainTree, a)
            SaveSuspensionJob(a, job)
    return job.result()

# 先处理子线程，再处理根。只保留持久根和具名 V2、V3 工作线程的普通轮次。
def DrainTree(a: Thread) -> Handoff | Error:
    group = SpawnSubtree(a)
    if isinstance(group, Error):
        return group
    saved = {}
    for t in group:
        if not Loaded(t):
            continue
        result = SavePendingResults(t)
        if isinstance(result, Error):
            return result
        named = t.settings.agents in {"V2", "V3"} and NamedWorker(t)
        if Persistent(t) and (t == a or named):
            match SuspendOne(t, True):
                case Suspended(id):
                    saved[t] = id
                    continue
                case Error(why):
                    return Error(why)
                case _:
                    pass
        result = Shutdown(t)
        if isinstance(result, Error):
            return result
    result = AwaitWriters(Tree(a))
    if isinstance(result, Error):
        return result
    return Handoff(saved, None if a in saved else WakeRootAfter(a))

# 接手已挂起的树。先恢复祖先身份和运行实例，只有已保存的轮次才按原 ID 重新执行。
def RecoverTree(a: Thread, h: Handoff) -> Receipts | Error:
    result = Resume(a)
    if isinstance(result, Error):
        return result
    receipts = {}
    for t, id in h.saved.items():
        if t != a:
            result = LoadWithAncestors(a, t)
            if isinstance(result, Error):
                return result
        y = Recover(t, id)
        if isinstance(y, Error):
            return y
        receipts[t] = y
    if a not in h.saved and h.wakeRootAfter is not None:
        y = Continue(a, h.wakeRootAfter)
        if isinstance(y, Error):
            return y
        receipts[a] = y
    return receipts

# endregion

# region 守护进程重启与任务接续

RestartResult = Receipt | Literal["Skipped"]     # 报告重启后的提交结果或因前提已变而跳过。

# 保存守护进程重启前的执行信息。
@dataclass
class RestartSnapshot:
    id: TurnId
    env: Environment
    options: Options

# 仅在可确定唯一的本地环境时返回它。
def SingleLocalEnvironment(t: Thread) -> Environment | None: ...

# 构造说明上轮因重启中断的内部输入。
def RestartNotice(o: Options) -> Item: ...

# 判断最后一次启动后是否已有匹配的终态。
def TerminalAfterStart(h: History, id: TurnId) -> bool: ...

# 取指定轮次实际使用的上下文基线。
def RecordedContext(h: History, id: TurnId) -> Baseline | None: ...

# 在重启前记录可接续的根轮次、环境和启动参数。
def BeforeRestart(t: Thread) -> RestartSnapshot | None | Error:
    if not IsRoot(t) or not Persistent(t):
        return None
    q = CurrentTask(t)
    if q is None:
        return None
    if q.kind != "Regular" or q.cancelled or not q.delivered:
        return None
    env = SingleLocalEnvironment(t)
    if env is None:
        return None
    saved = RestartSnapshot(Id(q.turn), env, q.options)
    result = Flush(t)
    if isinstance(result, Error):
        return result
    return saved

# 重启后尝试接续工作。先记录旧轮次中断，再开启新轮次，失败也保留中断记录。
def ContinueAfterRestart(t: Thread, saved: RestartSnapshot) -> RestartResult | Error:
    result = Resume(t)
    if isinstance(result, Error):
        return result
    h = Prefix(Head(t))
    id = saved.id
    if LastStart(h) != id or TerminalAfterStart(h, id):
        return "Skipped"
    if SingleLocalEnvironment(t) != saved.env:
        return "Skipped"
    prev = RecordedContext(h, id)
    if prev is None:
        return "Skipped"
    if prev.settings.permissions != t.settings.permissions:
        return "Skipped"
    result = Append(t, [TurnAborted(id, "InterruptedByUser")])
    if isinstance(result, Error):
        return result
    x = Input(Supplied(RestartNotice(saved.options)), options=saved.options)
    return Continue(t, id, x)

# endregion

# region 实时会话的输入交接

HandoffResult = Receipt | Literal["Ignored"]     # 区分新提交的交接和无需重复处理的交接。

# 用 key 去重，id 只在启动新轮次时用作轮次 ID。
@dataclass
class HandoffInput:
    key: Key
    id: TurnId
    text: str
    frames: Value

# 固定本次交接的接收轮次、数据和来源。
@dataclass
class Batch:
    turn: TurnId
    started: bool
    items: list[Item]
    frames: Value

# 按交接键幂等提交整批记录，重试不重复追加。
def SealOnce(t: Thread, key: Key, h: History) -> Done | Error: ...

# 停止实时会话，保留不确定的历史供恢复。
def StopRealtime(t: Thread) -> None: ...

# 只从历史恢复已提交的交接标识，原实例的待写入批次不会重建。
def RestoreHandoffs(h: History) -> set[Key]:
    keys = set()
    for e in h:
        if isinstance(e, SealedHandoff):
            keys.add(e.key)
    return keys

# 认领未提交的交接，排除并发重复投递。
def ReserveHandoff(v: ThreadRuntime, h: HandoffInput) -> bool:
    with Locked(v.reserved):
        if h.key in v.committed or h.key in v.reserved:
            return False
        v.reserved[h.key] = h
        return True

# 释放交接认领。写入结果不确定时保留原批次供确认。
def RejectHandoff(v: ThreadRuntime, key: Key) -> None:
    with Locked(v.reserved):
        Take(v.reserved, key)

# 确认交接完成，释放原实例中的输入和缓存批次。
def ConfirmHandoff(v: ThreadRuntime, key: Key) -> None:
    with Locked(v.reserved):
        v.committed = v.committed | {key}
        Take(v.handoffs, key)
        Take(v.reserved, key)

# 把实时输入提交给新轮次或当前轮次，已有缓存时只允许交给原接收轮次。
def RealtimeHandoff(t: Thread, h: HandoffInput) -> HandoffResult | Error:
    v = Runtime(t)
    if v is None:
        return Error("NotLoaded")
    if not Flag(t.settings, "realtimeFrames"):
        return Submit(t, Input(UserInput(h.text)))
    if not ReserveHandoff(v, h):
        return "Ignored"
    old = v.handoffs.get(h.key)
    match old:
        case None:
            mode = "StartOrSteer"
        case b if Active(t) == TurnFor(t, b.turn):
            mode = SteerInto(b.turn)
        case b if b.started and b.turn == h.id:
            mode = "StartIfIdle"
        case _:
            RejectHandoff(v, h.key)
            return Error("ReceivingTurnUnavailable")
    y = Submit(t, Input(UserInput(h.text), handoff=h.key), mode, id=h.id)
    if isinstance(y, NotSubmitted) or isinstance(y, Error):
        RejectHandoff(v, h.key)
    return y

# 用同一批数据确认一次不确定的写入。确认前不把输入加入模型上下文。
def CommitHandoff(q: Task, key: Key, items: list[Item]) -> Done | Error:
    v = q.runtime
    t = q.turn.thread
    with Locked(v.state):
        if v.uncertain:
            return Error("HistoryNeedsRecovery")
        h = v.reserved.get(key)
        if h is None:
            return Error("Expired")
        id = Id(q.turn)
        b = v.handoffs.get(key)
        if b is None:
            # 先占用序号，确认失败时允许留下空缺。
            b = Batch(id, id == h.id, Copy(items), h.frames)
            for x in b.items:
                Stamp(v.state, x)
            v.handoffs[key] = b
        if b.turn != id:
            return Error("ReceivingTurnUnavailable")
        entries = Concat([SealedHandoff(key, b.frames)], [ModelItem(x) for x in b.items])
        confirmed = False
        try:
            result = SealOnce(t, key, entries)
            if isinstance(result, Error):
                result = SealOnce(t, key, entries)
                if isinstance(result, Error):
                    return result
            if v.uncertain:
                return Error("HistoryNeedsRecovery")
            v.state.items = Concat(v.state.items, b.items)
            ConfirmHandoff(v, key)
            confirmed = True
            return "Done"
        finally:
            if not confirmed:
                v.uncertain = True
                StopRealtime(t)

# endregion
# endregion
