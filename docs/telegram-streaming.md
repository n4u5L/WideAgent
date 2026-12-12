# Telegram 流式回复与正式消息如何同步

以 Bot 私聊中的一条回复为例。两部设备中，桌面端在线，Web 端在生成结束后才重连。桌面端可能看到十次文字变化，Web 端可能只看到最后一条消息。只要两端取得同一条服务端消息，两端的历史就能一致。**客户端无需先收齐草稿，才能接受正式消息。**

本文讨论 Telegram API 的 live draft。普通输入框的云草稿走 `messages.saveDraft` 和 `updateDraftMessage`。先发送正式消息再调用 `messages.editMessage` 则会产生正式的编辑事件。这三条路径有不同的恢复语义。

## 一次回复的时序

假设收件方公共 `pts=100`，期间没有其他消息事件。下表省略外层容器及其他字段，数字仅为示例。

| 步骤 | 发送方调用 | 收件方看见的事件或结果 | 收件方公共 pts |
| --- | --- | --- | --- |
| 1 | `messages.setTyping`，草稿 42，文本“北” | `updateUserTyping`，创建临时气泡 | 100 |
| 2 | 同一草稿，文本“北京” | 假设该版本未显示 | 100 |
| 3 | 同一草稿，文本“北京今天晴” | 用本次完整内容替换“北” | 100 |
| 4 | `messages.sendMessage`，正文“北京今天晴，气温 18°C。” | `updateNewMessage(message.id=808, pts=101, pts_count=1)`，或稍后由差量带回消息 | 实时连续应用后为 101，补差时按返回状态推进 |

第 4 步需要发送方另行提交。停止刷新、发出停止动作或等到草稿过期，都不会自动生成消息 808。若 Bot 在第 3 步后退出且从未成功发送，收件方可能看过一段文字，最终历史中却没有这条回复。

## 线上的两条路径

以下为本地 [Telegram API Layer 237](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L604) 的 TL 定义。[正式发送及差量 RPC 完整原型](telegram-api.md) 另列。两条路径都可以通过 `Updates` 送达，区别在于内部事件的含义。

```tl
messages.setTyping#58943ee2 flags:# peer:InputPeer top_msg_id:flags.0?int action:SendMessageAction = Bool;

updateUserTyping#2a17bf5c flags:# user_id:long top_msg_id:flags.0?int action:SendMessageAction = Update;

sendMessageTextDraftAction#3630b85a flags:# can_stop:flags.0?true keep_on_stop:flags.1?true random_id:long text:TextWithEntities = SendMessageAction;
inputSendMessageRichMessageDraftAction#a937c7be flags:# can_stop:flags.0?true keep_on_stop:flags.1?true random_id:long rich_message:InputRichMessage = SendMessageAction;
sendMessageRichMessageDraftAction#52564893 flags:# can_stop:flags.0?true keep_on_stop:flags.1?true random_id:long rich_message:RichMessage = SendMessageAction;
sendMessageStopDraftAction#fbf902b0 random_id:long = SendMessageAction;

updateNewMessage#1f2b0afd message:Message pts:int pts_count:int = Update;
updateMessageID#4e90bfd6 id:int random_id:long = Update;
```

### 生成期间

- 生成方自行决定何时发送一版内容，可以按字符数或时间合并。每次 `setTyping` 返回 `Bool`，没有正式消息 ID。接收方从 typing 动作中得到当前全文和格式实体，或富文本结构。无需逐 token 追加，也允许改写已有文字。
- [官方文本草稿说明](https://core.telegram.org/api/bots/ai#live-response-streaming) 按聊天、话题、草稿 `random_id` 识别同一份草稿，描述了多份草稿共存和超时清理。该页面展示的文本构造器版本早于本地 Schema。页面描述的发送范围是向用户发送。两端还处理群组和频道的 typing 构造器，仅凭接收代码无法证明服务端允许所有聊天类型发送此动作。
- typing 更新自身没有 `pts`、`pts_count`、内容偏移量或服务端版本号。收到新版快照可覆盖遗漏的中间内容，但无法仅凭 `random_id` 判定两个实时快照谁更新。外层若带 `seq` 仍按外层规则处理，不能据此推断草稿版本连续，也不能声称草稿永远绕过所有排序。
- `can_stop` 使客户端能提供停止操作。用户点击后，两端都通过 `messages.setTyping` 发送带草稿 ID 的 `sendMessageStopDraftAction`，并立即更新本地状态。`keep_on_stop` 控制是否暂留已显示的内容。暂留时关闭停止入口，仍受过期和正式消息到达影响。这些 UI 变化本身无法证明模型已停机或消息已写入服务端。

### 正式提交

- **发送方**调用 `messages.sendMessage`，其 `random_id` 用于本次正式发送的重试去重和本地待发送项关联。同一草稿可以重复使用草稿 ID 推送不同内容。两种 ID 的用途不同，不要求数值相等。正式发送返回 `Updates`，可能通过 `updateMessageID` 给出服务器 ID 映射，也可能返回 `updateShortSentMessage`。
- **接收方**在普通私聊中可得到 `updateNewMessage`，也可能收到短包或差量中的 `new_messages`。收到的普通 [`message`](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L126) 没有指明来源草稿的 `random_id`。接收方不能把发送侧的 `updateMessageID` 当成关联草稿的依据。消息的内容、时间和 ID 以正式结果为准。
- **进度恢复**遵循[普通更新规则](https://core.telegram.org/api/updates)。实时消息按所属序列检查 `local_pts + pts_count == pts`，不能用一条不连续的推送直接推进进度。私聊和普通群用公共 `updates.getDifference`，频道和超级群用独立 `updates.getChannelDifference`。常规差量中的消息可直接出现在 `new_messages`，进度取自响应的状态或频道 `pts`，无需为每条消息倒推一条实时事件。若返回 [`updates.channelDifferenceTooLong`](telegram-api.md#超级群离线后的大缺口)，则重建该群状态，`messages` 仅含最近消息，不保证逐条重放离线期间的正式消息。

## 两端如何管理临时气泡

本地 tdesktop 的 [typing 分派](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L1194) 和 [新消息入口](../.reference/tdesktop/Telegram/SourceFiles/data/data_session.cpp#L3704) 可直接核对。草稿管理器见本地 [HistoryStreamedDrafts](../.reference/tdesktop/Telegram/SourceFiles/history/history_streamed_drafts.cpp#L98)。Web 端依据本地 tweb Layer 233。

| 阶段 | tdesktop | tweb |
| --- | --- | --- |
| 创建 | 在所属 History 里按 `random_id` 查找。新建带 `Local` 和 `TextAppearing` 标记的 `HistoryItem`，分配本地 ID。 | 以 `peerId, threadId, authorId, randomId` 四元组为键。生成带 `currentlyTyping` 的临时消息，把临时 ID 插入本地历史索引，去掉未读标记。 |
| 续写 | 在原对象上更新文本或富文本、停止标记和最后更新时间。 | 复用 `tempId`。内容变化才增加本地 `revision` 并通知重绘，内容相同也刷新过期时间。该计数不在线上传输。 |
| 同一作者、话题换草稿 ID | 新建后清除同一话题和作者的旧草稿。 | 键未命中时移除同一作用域的旧草稿。两端在这个场景下都收敛到一份，与官方允许多份并存的模型有差异。 |
| 超时 | 使用固定 30 秒，从最近一次更新计时。 | 读取 `message_typing_draft_ttl`，有效值按秒转换，缺失或无效时回退到 30 秒。 |
| 停止 | 命中现存草稿后在管理器内记录已停止 ID。根据 `keep_on_stop` 删除或保留该项。 | 按完整键记录停止标记，即使草稿还没到也可登记。标记保留一个 TTL，期间拒绝迟到的同键快照。普通 `sendMessageCancelAction` 不带草稿 ID，不能用来清除指定草稿。 |

代码入口：[桌面端创建和更新](../.reference/tdesktop/Telegram/SourceFiles/history/history_streamed_drafts.cpp#L171)、[停止](../.reference/tdesktop/Telegram/SourceFiles/history/history_streamed_drafts.cpp#L336)、[过期](../.reference/tdesktop/Telegram/SourceFiles/history/history_streamed_drafts.cpp#L507)。Web 端的 [upsert](../.reference/tweb/src/lib/appManagers/utils/messages/streamedMessageDrafts.ts#L78)、[接收和停止](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L16792)、[生成临时消息](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L16960)、[TTL](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L17168)。

## 正式消息如何接替草稿

两端都要先判断这条入站消息是否对应屏幕上的草稿。候选范围取决于聊天、发送者和话题，也会考虑符合条件的直接回复目标。比较时使用文本或富文本的摘要，优先选择同种内容中有共同前缀的候选，再考虑跨类型前缀。**匹配影响界面能否沿用气泡，不决定正式消息是否有效。**

- **tdesktop** 在已加载 History 的未读新消息路径尝试 [`adoptIncoming`](../.reference/tdesktop/Telegram/SourceFiles/history/history_streamed_drafts.cpp#L390)。按主话题、次选回复目标依次查找。富文本可回退到最近的同类草稿。匹配且允许原地转换时，给原 `HistoryItem` 换上服务端 ID，应用正式内容并通知视图。转发、相册、已有同 ID 消息等情况会清掉匹配草稿，让常规消息路径继续处理。
- **tweb** 对[非重复投递](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L13478)尝试 [`adoptStreamedMessageDraft`](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L17068)，排除出站和临时消息。先在各候选范围找前缀匹配，再尝试回退。富文本可选最近的同类草稿，Bot 私聊中的非空正文也允许完全改写。命中后从历史索引和存储移除临时项，发出 `streamed_message_finalize` 和 `history_update` 关联临时 ID 与正式消息，并为该键保留一个 TTL 的 `finalized` 标记，抑制迟到的草稿。
- **完全改写示例**　草稿写“北京今天晴”，最终写“预计今晚降雨”。两者没有共同前缀。上述桌面端代码不会仅凭最近时间匹配普通文本，原草稿可能留到超时。tweb 在 Bot 私聊中可选最近的同类草稿。两端都接受正式内容。

## 断线和补差

草稿动作可能出现在差量响应中。不能据此假定服务端保存了每一版，或能从某个字符位置续传。两端的补差处理也有区别。

- **tdesktop** 的 typing 分派根据 `requestingDifference()` 选择时间。处于公共补差时传 `when=0`，管理器 [`applyPrepared`](../.reference/tdesktop/Telegram/SourceFiles/history/history_streamed_drafts.cpp#L184) 按草稿 ID 清理并返回，不创建临时消息。这个判断依赖公共补差标志，不能直接外推到所有频道补差。
- **tweb** 在[公共补差](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L455)和[频道补差](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L579)中先收集草稿与停止动作，跨页保留，在[收尾或异常时统一处理](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L997)。文本和富文本只有在键与内容都一致时才清掉现有草稿。停止动作按停止逻辑分发。这样，差量中旧版“北京”不会删掉实时显示的“北京今天晴”。
- **从未看过草稿**的客户端仍能通过正式推送、差量或消息历史拿到最终内容。若正式发送尚未完成，重连时不保证立即恢复正在生成的草稿，可能要等下一次实时快照或最终消息。
- **正式消息先到**且没有匹配到草稿时，接收方通常没有对应的草稿 ID，不能保证识别所有迟到快照。tweb 的 `finalized` 只保护成功匹配过的键。两端的过期机制限制临时内容滞留时间。

正式消息按消息序列检测缺口，在可恢复范围内补差，超出范围时重建状态并按需加载历史。流式草稿提供当前显示内容，允许不同设备看到不同数量的中间版本。两者共用网络连接和更新容器，但不要求共享逐版本的恢复进度。

## tweb 如何防止草稿重新出现

同一个草稿键由聊天、话题、作者和 `random_id` 组成。下面三张表共用 TTL 配置，各条记录从不同时间起算。它们可以同时包含同一个键，例如用户停止后保留的草稿既在 `drafts` 中，也受 `stopped` 保护。

| 表 | 写入时机和内容 | 能挡住什么 |
| --- | --- | --- |
| `drafts` | 首次收到实时内容时创建。后续快照复用 `tempId`，维护 `revision`、内容、停止标志和 `expiresAt`。相同内容也刷新到期时间。 | 同键更新复用气泡。这里的版本号只记录本地内容变更，不能判断网络包的新旧。 |
| `finalized` | 正式消息成功匹配并接替草稿时，从此刻起记一个 TTL。 | 匹配过的草稿到达迟到快照时，不会重新显示。没有匹配就没有这项保护。 |
| `stopped` | 本地发出停止请求或收到停止动作时，从处理停止的时刻起记一个 TTL。 | 即使停止先于草稿到达，也可拒绝同键的在途快照。 |

每个消息管理器用 [getNextExpiration](../.reference/tweb/src/lib/appManagers/utils/messages/streamedMessageDrafts.ts#L186) 找三张表中最近的到期时间。[scheduleStreamedMessageDraftExpiration](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L17175) 先取消旧定时器，再为最近的到期时间挂一个 `setTimeout`。触发时批量清理并重新调度。标记过期后不再提供去重保证。

### 停止按钮

[stopStreamedMessageDraft](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L16876) 用强制发送绕过 typing 动作去重，随即本地执行 `applyStreamedMessageDraftStop`，不等待网络响应。若 `keepOnStop=false`，立即移除气泡。若为真，保留当前内容并关闭 `canStop`。保留项仍按原有的草稿到期时间清理，停止标记则有自己的到期时间。正式消息可能在此期间接替草稿，也可能始终没有到达。

## tweb 补差时的处理顺序

假设屏幕上已有草稿 42，内容为“北京今天晴”。公共差量第一页带回相同草稿动作，第二页才带回正式消息。若第一时间清除草稿，第二页就无法沿用它。tweb 采用以下顺序。

1. [公共差量](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L455) 和 [频道差量](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L579) 分别维护本次拉取的 `StreamedMessageDraftDifferenceState`。从 `other_updates` 中收集文本、富文本和停止动作，翻页时传递同一份状态。
2. 各页先分发正式消息，让新消息处理器有机会接替草稿。这里保证的是处理顺序，没有等待数据库事务提交的承诺。
3. 正常收尾时[统一处理暂存动作](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L997)。若后续分片失败，最外层错误处理也会对已收集的动作做一次清理，再抛出错误。`reconciled` 避免重复执行。

**三类动作的删除条件不同。** 差量里的文本和富文本快照交给 [removeExact](../.reference/tweb/src/lib/appManagers/utils/messages/streamedMessageDrafts.ts#L110)，只有键和内容都匹配才清理。若补差带回“北京”，屏幕已是“北京今天晴”，则保留新版。`sendMessageStopDraftAction` 按键执行停止规则，不比较内容。普通 `sendMessageCancelAction` 不指定草稿 ID，交给普通输入状态处理。

### 等待期限和无法解析的响应

- [waitForSync](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L718) 默认容忍 10 秒无进展。每收到一页就更新对应的 `syncProgressTime`。若同时等待公共和频道同步，取其中最久未更新的一项计算剩余时间。超时只让调用方停止等待，不取消底层请求，也不代表已经追平。
- 公共差量遇到 [NETWORK_RESULT_UNREADABLE](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L424) 时调用 `updates.getState`，取当前 `pts` 转入过长差量的恢复路径。这会跳过无法解析的区间，不能保证逐条恢复。频道差量遇到同类错误时按 [channelDifferenceTooLong](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L549) 处理，丢弃该频道状态并触发重载。

相关测试覆盖 [旧快照和取消动作](../.reference/tweb/src/tests/streamedMessageManager.test.ts#L462)、[先接替再清理以及后续分片失败](../.reference/tweb/src/tests/streamedMessageManager.test.ts#L895)。

## tweb 如何稳定渲染流式富文本

### 保留块实例和用户选择

[createStablePageBlockEntries](../.reference/tweb/src/components/instantView.tsx#L1073) 先匹配新旧块，为新块创建独立的 `createStore(copy(block))`。匹配成功后复用原条目，在 `batch` 中删除消失的属性，用 `deepEqual` 跳过相同值。普通数组和对象用 `reconcile(value, {merge: true})` 合并，减少 Solid `<For>` 重建未变化的兄弟节点。嵌套 PageBlock 集合则复制整份新快照，交给子级匹配身份，避免媒体重排时按索引把新内容写入旧组件。

[pageBlockDetails](../.reference/tweb/src/components/instantView.tsx#L1992) 在用户首次操作前跟随服务端 `open`。用户点击后设置 `userToggled`，后续快照不再覆盖本地选择。这个标志属于组件实例，若把同一块卸载后重新创建，标志也会重置。这正是复用实例对交互状态有价值的原因。

### 三个阶段，两种渲染方式

[Latex](../.reference/tweb/src/components/instantViewMath.tsx#L244) 把公式注册到正文共用的显示游标，按字素簇边界切出可见源码，避免截断组合字符。

| 阶段 | 渲染方式 |
| --- | --- |
| `streaming` | 用 `textContent` 显示可见源码。即使游标临时追平了这一版内容，也保持纯文本。 |
| `finalizing` | 最终内容已到，游标仍在展示剩余字符，继续使用纯文本。 |
| `final` | 只有可见源码等于完整源码时才调用公式排版。渲染键包含模式和可见内容，因而同一段源码也能从纯文本切到排版结果。 |

延迟排版可以避免反复解析越来越长的公式。若每次解析都是线性开销，逐字符重解析的累计成本可达二次方。相关测试见[折叠选择与代码块复用](../.reference/tweb/src/tests/instantViewStreaming.test.tsx#L601)和[低速输出时游标追平](../.reference/tweb/src/tests/instantViewStreaming.test.tsx#L953)。

### 与 WideHarness 的关系

[ChainOfThought](../web/src/components/ChainOfThought/ChainOfThought.tsx#L96) 已用 `choice() ?? props.defaultExpanded ?? false` 保留用户选择。若上游持续替换整个步骤数组，可以按 `step.id` 复用条目，让未变化的步骤保持原组件实例。对代码差异、Markdown 表格和公式，可按块判断内容是否完整、游标是否追平，先显示可读文本，再进行高开销排版。已完成步骤无需等待整个 Agent 回合结束。这是可选的界面设计，不属于 Telegram 的同步协议。
