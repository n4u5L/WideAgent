## 项目背景

WideHarness 是面向桌面端、Web 和 Android 的多端 Agent 项目。计划支持三种客户端与服务端的运行方式。

- **远程连接**：客户端通过 WebSocket、HTTPS、TCP 等协议连接远程服务端。
- **本机共享**：同一台设备上的多个客户端通过 IPC 连接本机服务端。
- **内嵌运行**：客户端与服务端集成在同一应用中运行。

core 没有双向依赖，未来经过明确设计的接口对外导出，它可以被作为库来调用（如python import）

参考代码位于仓库根目录的 `.reference/`。

## 总原则

不为美好理念而实现出教条和刻板式工程；
不为10%收益付出90%复杂度；
不为性能死要求而阉割算法准确率和功能；
不因仅缺消费者和接线就判定半成品代码为需删除对象；
不为通过率而做假绿功能；
不在不恰当的地方乱用正则或词袋实现出脆弱且无用的功能；
不在有限情况不明确的地方做N态死硬划分；
不为消除代码重复而强行合并语义不同的逻辑。
不为防御假想中的未来需求而提前引入复杂架构。
不在信息不足时擅自作出不可逆的判断，尤其是丢弃数据、吞掉异常和删除已有实现。

## 测试规则

- 只做临时的必要测试。非必要不测试。所有测试都在 `D:\MyPrograms\TEMP` 下运行，测试脚本、数据和产物也只放在该目录下，不得写入项目仓库。

## WideHarness 词汇表

- `thread_id` 标识一条具体会话，`session_id` 标识整棵会话树。主会话的 `session_id = thread_id`。所有层级的 Sub-agent 各有自己的 `thread_id`，共享根节点的 `session_id`。
- 例如 A 创建 B，B 再创建 C，三者的 `session_id` 都是 A。单凭这个字段无法知道 C 的直接父节点是 B。若需还原树，可另设 `parent_thread_id`。
- `turn` 表示一个轮次，一轮内可能有多轮工具调用和输出。
- 下文的 Telegram MTProto Session 指通信会话，与 WideHarness 的会话树含义不同。

## Telegram 协议速查

以下记录 Telegram API 的协议语义和本地参考实现。服务端为何重排更新、如何存储和分发消息，无法仅凭客户端代码确定。

### 更新序列与乱序

`Updates` 是外层容器，`Update` 是单个事件。主动推送和部分 RPC 返回值都可能携带 `Updates`。协议要求先按各自的 `pts` 或 `qts` 处理内部事件，再对其余事件检查外层 `seq`。

| 序列 | 作用域 | 连续条件 |
| --- | --- | --- |
| `pts` | 同一账号的私聊和普通群共享 | `local_pts + pts_count == pts` |
| 频道 `pts` | 每个频道、超级群各自独立，字段仍叫 `pts` | 在对应频道内做同样的判断 |
| `qts` | 秘密聊天和部分 Bot 等事件的独立序列 | `local_qts + 1 == qts` |
| `seq` | 账号公共 Updates 批次序列，与 MTProto 消息的 `msg_seqno` 独立 | `local_seq + 1 == seq_start` |

- `pts_count` 是该更新覆盖的事件数，可为 0。左侧小于收到的 `pts` 表示缺口，大于表示重复。同一序列按顺序推进，不同序列可并发补差。私聊 A 缺一条会影响普通群 B 的公共进度，频道 C 有独立进度。
- `updates` 可含多个事件，隐含 `seq_start = seq`。`updatesCombined` 覆盖区间 `[seq_start, seq]`，区间长度不能从事件数组长度推算。`seq_start == 0` 免检。否则起点过旧则忽略，超前则等待补缺，连续则应用并更新 `date` 和非零的结束 `seq`。
- 例如本地 `seq=100`，先收到 `[103,105]`，可暂存到 `[101,102]` 到达后再推进至 105。官方建议可等约 0.5 秒容纳乱序，仍有缺口再拉差量。
- `updateShort`、`updateShortMessage`、`updateShortChatMessage`、`updateShortSentMessage` 都没有外层 `seq`。仍要检查适用的内部序列。`updatesTooLong` 提示主动拉差量。

### 初始化与恢复

| 场景 | Telegram 原 API 与处理方式 |
| --- | --- |
| 首次登录，无本地状态 | `updates.getState()` 取得当前 `pts, qts, date, seq, unread_count`。初始频道进度可取自 `messages.getDialogs` 返回的 `dialog.pts`。历史内容另用 `messages.getHistory` 加载。 |
| 已有状态启动，或公共序列缺口 | `updates.getDifference(pts, date, qts, …)` 从本地进度补差。请求不传 `seq`，响应可校准 `seq`。直接用最新状态覆盖旧进度会跳过离线更新。 |
| 底层会话重建 | `new_session_created` 不含 `seq`，提示可能漏推。已有同步状态时触发补差。 |
| 频道缺口或 `updateChannelTooLong` | `updates.getChannelDifference(channel, filter, pts, limit, …)` 独立补差。提示不表示增量已过期；`limit` 只限制单页，常规差量未置 `final` 则续拉。 |
| 返回 `updates.channelDifferenceTooLong` | 旧增量无法接续。可用 `dialog.pts` 和最近消息重建该群状态，校验或丢弃旧缓存，历史按需取。不要按固定阈值跳过更新。详见[超级群离线后的大缺口](docs/telegram-api.md#超级群离线后的大缺口)。 |

`differenceEmpty` 也返回 `date, seq`。`differenceSlice` 应用本页后保存 `intermediate_state` 并续拉，`difference` 保存最终 `state`。`differenceTooLong` 只返回 `pts`，需重建受影响的状态，必要时另取历史。它与推送侧的 `updatesTooLong` 含义不同。补差期间应协调同一序列的实时推送，避免重复补差或覆盖新进度。

### 流式草稿和文件

- Live draft 复用 `Updates`。发送方调用 `messages.setTyping`，接收方例如从 `updateUserTyping.action` 取得 `sendMessageTextDraftAction`。同一聊天、话题和 `random_id` 下用完整内容替换前一版，草稿自身没有 `pts`。漏掉中间版本可由后续快照覆盖，客户端在超时或正式消息到达时清理。正式消息按正常消息序列同步。
- `StreamedMessageDraft` 是 tweb 本地模型。差量中也可能出现草稿动作。tweb 对差量中的文本或富文本草稿按作用域、ID 和内容匹配清理，避免迟到的旧版本清掉正在显示的新版本。
- `Photo`、`Document` 随消息携带元数据和引用。客户端据此构建 `InputFileLocation`，用 `upload.getFile(location, offset, limit)` 分块下载，消息进度无需等待下载。上传有 `upload.saveFilePart` 和 `upload.saveBigFilePart`。正文、富文本结构和部分缩略图仍可内联。

### 版本和扩展

- 首次 API 调用可包装为 `invokeWithLayer(layer, initConnection(…, query))`。客户端声明 TL Layer 和设备、应用、语言等参数，服务端保存供后续调用使用。应用重启或参数变化时重新初始化。`help.getConfig`、`help.getAppConfig` 提供动态配置，部分能力由单次 RPC 的 flags 声明。
- 各端采用同一套 TL 协议的不同版本，业务功能可按需实现。未知 TL 构造器通常缺少可供通用跳过的长度信息，解码器仍需认识服务端可能发送的构造器。
- tdesktop 把协议对象转换成 `HistoryItem`、`DocumentData` 等本地模型。tweb 用 `flags.-1?` 标记生成 TS 类型时追加的字段，运行时只序列化 Schema 声明的参数。`schema_type_excludes.json` 可过滤联合类型成员与字段，本地版本的排除列表为空。
- 协议显式预留开放字段。例如 `initConnection.params` 用递归 TL 类型 `JSONValue`，`theme_params` 用包装 JSON 字符串的 `DataJSON`。Widget 的 `public_data`、`chat_data` 为字符串，`payload` 为字节。

### 本地实现差异与查证入口

以下是当前参考代码的行为.

| 场景 | tdesktop（Layer 237） | tweb（Layer 233） |
| --- | --- | --- |
| 启动 | 创建应用层 `Api::Updates` 时调用 `getState` | `attach` 有本地 `pts, date` 则拉差量，否则取初始状态 |
| `new_session_created` | 清零本地 `seq` 后尝试补差 | 主数据中心的非文件连接通知 `forceGetDifference` |
| 乱序 | 先检查外层 `seq`，按起点缓存整包，等待 1000 ms | 拆包后逐事件优先检查 `pts`，按起点暂存适用的事件，`SYNC_DELAY` 为 6 ms |

- `.reference/tdesktop/Telegram/SourceFiles/` 下查 `mtproto/scheme/api.tl` 的类型和 RPC，`api/api_updates.cpp` 的 `applyUpdates`、`setState`、`differenceDone`、`mtpNewSessionCreated`，以及 `data/data_pts_waiter.h` 的等待常量。
- `.reference/tweb/src/` 下查 `lib/appManagers/apiUpdatesManager.ts` 的 `attach`、`processUpdate`、`getDifference`、`getChannelDifference`，同目录 `appMessagesManager.ts` 的 `handleStreamedMessageTypingUpdate`。类型生成见 `scripts/generate_mtproto_types.js` 和 `scripts/in/`，实际编码见 `lib/mtproto/tl_utils.ts` 的 `storeBody`。
- 官方文档：[Updates](https://core.telegram.org/api/updates) · [Layer 与初始化](https://core.telegram.org/api/invoking) · [Session 通知](https://core.telegram.org/mtproto/service_messages) · [流式草稿](https://core.telegram.org/api/bots/ai#live-response-streaming) · [文件](https://core.telegram.org/api/files)。

## WideHarness 协议候选方案（未定稿）

以下仅记录讨论方向，尚未确定编码、接口签名或同步规则。三种运行方式可共享同一套业务语义。

- 公共 `pts` 管理会话目录和账号状态, 按 `session_id` 为整棵树维护一条 `session_pts`，按 `thread_id` 区分事件归属。不同会话可并发执行。子 Agent 可并发执行，持久化事件在树内按提交顺序推进。
- 保留 `updates.getState` 和 `updates.getDifference`。将 `updates.getChannelDifference` 映射为 `updates.getSessionDifference`，将 `messages.getDialogs`、`messages.getHistory` 分别映射为 `sessions.getSessions`、`threads.getHistory`。由 `sessions.getSession` 返回活动及待办索引和对应的树进度。历史可按锚点跳转，翻页不覆盖已有 `pts`。详见[多端协议提案](docs/protocol.md)。
- 公共目录与各树独立判断日志过期和整轮补差预算，单页 `limit` 不决定是否重建。`differenceTooLong` 重建公共目录，`sessionDifferenceTooLong` 用同一快照的整树活动及待办索引和 `Cursor` 重建该树，不能只改 `pts`。见[差量分页与基线重建](docs/protocol.md#差量分页与基线重建)。
- [WideAgent 服务端设计](docs/server.md)是独立提案，不能从 Telegram 客户端反推其服务端实现。建议在同一事务中提交业务状态、进度、日志、回执和待执行工作。外部操作结果不明时先核对。可用 `python3 -B docs/check_server.py -v` 复跑 SQLite 设计检查。
- 若每批只覆盖一个同步域内的连续事件，可在批次上携带 `pts, pts_count`，暂缓独立 `seq`。需保证所有可靠事件都纳入可恢复序列，并明确重叠批次的处理。草稿、工具进度可用独立 `revision` 和最新快照，正式结果和审批事件需要可靠恢复。
- 若选 Protobuf，可用字段编号兼容新增字段，删除字段后保留编号和名称。Layer 管理不兼容的业务语义，Capabilities 描述可选能力。旧客户端可能把未知 `oneof` 分支视为未设置。遇到无法识别的必处理事件（如审批请求）时，不能直接忽略并推进 `pts`。
