# Telegram API 的 11 个 TL 原型与客户端实现

原型取自本地 [tdesktop Layer 237](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl)，仅调整换行与缩进。对照 [tweb Layer 233](../.reference/tweb/src/lib/mtproto/schema.ts)，这 11 个方法的 ID 和参数顺序一致。以下分别说明协议语义和具体调用路径，页大小、定时器和缓存策略均为客户端选择。各节标题链接到 Telegram 官方方法文档，在线版本可能与本地 Layer 不同。

`#` 后的十六进制数是方法 ID。`flags.n?T` 表示第 n 位控制字段是否存在，`flags.n?true` 只占标志位。`query:!X` 是待执行的嵌套请求，包装后的返回类型仍为 `X`。

| 要解决的问题 | 调用方式 |
| --- | --- |
| 首次调用 API | `invokeWithLayer(layer, initConnection(…, query))`，一次请求即可取得业务结果 |
| 读取配置 | `help.getConfig` 取基础运行参数，`help.getAppConfig` 取可动态更新的客户端配置 |
| 首次建立本地进度 | `updates.getState` 取公共进度，`messages.getDialogs` 还可提供频道进度 |
| 恢复已有数据 | `updates.getDifference` 补公共差量，`updates.getChannelDifference` 补单个频道或超级群 |
| [超级群离线后的大缺口](#超级群离线后的大缺口) | 旧增量不可接续时，重建该群状态和 `pts`，历史按需取回 |
| 浏览和修改消息 | `messages.getDialogs` 看会话列表，`messages.getHistory` 看消息页，`messages.sendMessage` 发送，`messages.deleteHistory` 批量清理 |

另见 [API 初始化](https://core.telegram.org/api/invoking)、[更新同步](https://core.telegram.org/api/updates) 和 [分页规则](https://core.telegram.org/api/offsets)。

## 1. [invokeWithLayer](https://core.telegram.org/method/invokeWithLayer) · 声明 API Layer

```tl
invokeWithLayer#da9b0d0d {X:Type} layer:int query:!X = X;
```

声明客户端用哪一版 TL Schema 执行内层请求。与 `initConnection` 一起使用，服务端保存该版本。客户端传单个版本号，返回值就是内层 RPC 的结果，没有双方版本区间或能力清单。

- **tdesktop**　`SessionPrivate` 通过 `SessionData` 查询数据中心的初始化状态。需要初始化时写入 `mtpc_invokeWithLayer` 和 `kCurrentLayer`，也处理同一容器中的请求。 [session_private.cpp:615](../.reference/tdesktop/Telegram/SourceFiles/mtproto/session_private.cpp#L615) · [session.cpp:552](../.reference/tdesktop/Telegram/SourceFiles/mtproto/session.cpp#L552)
- **tweb**　每个 `MTPNetworker` 检查 `connectionInited`，未初始化时写入 `Schema.layer`。成功收到 API 结果后置位，后续请求直接序列化业务方法。 [networker.ts:430](../.reference/tweb/src/lib/mtproto/networker.ts#L430) · [networker.ts:2224](../.reference/tweb/src/lib/mtproto/networker.ts#L2224)

## 2. [initConnection](https://core.telegram.org/method/initConnection) · 登记客户端参数

```tl
initConnection#c1cd5ea9
    {X:Type}
    flags:#
    api_id:int
    device_model:string
    system_version:string
    app_version:string
    system_lang_code:string
    lang_pack:string
    lang_code:string
    proxy:flags.0?InputClientProxy
    params:flags.1?JSONValue
    query:!X
    = X;
```

随首个 API 请求提交应用、设备、系统、语言和可选参数。应用重启、参数可能变化或绑定临时授权密钥后需重新初始化。它返回 `query` 的结果，不负责登录，也不返回更新进度。

- **tdesktop**　传入 `prepareInitParams()` 生成的 JSON 对象。特定代理类型附带 `proxy`，连接 CDN 时将设备型号和系统版本写成 `n/a`。 [session_private.cpp:712](../.reference/tdesktop/Telegram/SourceFiles/mtproto/session_private.cpp#L712)
- **tweb**　从 `getInitConnectionParams()` 取应用和语言等必需字段。当前包装路径省略 `proxy` 与 `params`，直接嵌入业务调用。 [networker.ts:436](../.reference/tweb/src/lib/mtproto/networker.ts#L436)

## 3. [help.getConfig](https://core.telegram.org/method/help.getConfig) · 读取基础运行配置

```tl
help.getConfig#c4f9186b = Config;
```

无参数，返回强类型 `Config`。其中包括数据中心选项、当前 DC、配置过期时间、消息长度等限制。收到 `updateConfig` 后应刷新基础配置和应用配置。

- **tdesktop**　`ConfigLoader` 常规启动先向主 DC 发请求，安排超时后轮询其他 DC。`updateConfig` 会触发 `requestConfig()` 和应用配置刷新。 [config_loader.cpp:41](../.reference/tdesktop/Telegram/SourceFiles/mtproto/config_loader.cpp#L41) · [api_updates.cpp:2301](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L2301)
- **tweb**　`getConfig()` 优先返回内存缓存，`overwrite` 可绕过缓存。请求通过 `invokeApiSingleProcess` 合并，成功后保存对象并分发 `config` 事件。 [apiManagerMethods.ts:338](../.reference/tweb/src/lib/appManagers/apiManagerMethods.ts#L338)

## 4. [help.getAppConfig](https://core.telegram.org/method/help.getAppConfig) · 按哈希刷新应用配置

```tl
help.getAppConfig#61e3f854 hash:int = help.AppConfig;
```

首次可传 `hash=0`，后续传上次响应的哈希。`help.appConfig` 携带新 `hash` 与 `config:JSONValue`，`help.appConfigNotModified` 表示沿用缓存。典型内容包括功能开关和按普通用户、Premium 用户划分的限制。

- **tdesktop**　本地 `updateConfig` 处理器调用 `appConfig().refresh(true)`。[AppConfig::refresh](../.reference/tdesktop/Telegram/SourceFiles/main/main_app_config.cpp#L379) 发送 `_hash`，区分更新和未修改，常规延迟刷新为 1 小时。 [api_updates.cpp:2303](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L2303)
- **tweb**　持久化配置、哈希和 `cachedTime`。未强制刷新时，若本次运行已请求过或缓存不足 24 小时，就复用缓存。未修改时保留旧内容，应用后分发 `app_config`。 [apiManagerMethods.ts:355](../.reference/tweb/src/lib/appManagers/apiManagerMethods.ts#L355)

## 5. [updates.getState](https://core.telegram.org/method/updates.getState) · 取得公共更新位置

```tl
updates.getState#edd4882a = updates.State;
```

返回 `updates.state(pts, qts, date, seq, unread_count)`。首次登录时据此建立基线。结果只含当前进度与未读数，不含历史消息或各频道的独立 `pts`。已有本地数据时直接覆盖旧进度会跳过离线增量。

- **tdesktop**　构造 `Api::Updates` 时标记正在同步，直接请求当前状态。`stateDone` 设置进度、解除同步标志并启动会话列表加载。运行中收到 `new_session_created` 时清零 `seq` 并尝试补差。 [api_updates.cpp:261](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L261) · [api_updates.cpp:547](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L547) · [api_updates.cpp:976](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L976)
- **tweb**　`attach` 先读持久化的 `updates`。缺 `pts` 或 `date` 才请求初始状态并保存 `seq, pts, date`。仅缺 `seq` 也可走差量。运行中收到 `new_session_created` 会尝试 `forceGetDifference()`。 [apiUpdatesManager.ts:1144](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L1144) · [apiUpdatesManager.ts:282](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L282)

## 6. [updates.getDifference](https://core.telegram.org/method/updates.getDifference) · 补齐公共更新

```tl
updates.getDifference#19c2f763
    flags:#
    pts:int
    pts_limit:flags.1?int
    pts_total_limit:flags.0?int
    date:int
    qts:int
    qts_limit:flags.2?int
    = updates.Difference;
```

用本地 `pts, date, qts` 补离线或遗漏的更新。请求不传 `seq`。`differenceEmpty` 仍带 `date, seq`，`differenceSlice` 需保存 `intermediate_state` 并续拉，`difference` 提供最终 `state`。`pts_limit` 和 `qts_limit` 限制相应序列的差量。`pts_total_limit` 是放弃过大差量的阈值，若 `pts + pts_total_limit < remote_pts` 可直接返回仅带 `pts` 的 `differenceTooLong`。

- **tdesktop**　传当前公共 `pts`、日期和 `_updatesQts`，不设三个可选限制。对分片递归续拉。此版本的 `differenceTooLong` 分支只记录不支持的错误。 [api_updates.cpp:559](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L559) · [api_updates.cpp:778](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L778)
- **tweb**　传 `qts=-1`，启动首轮 `first=true` 设 `pts_total_limit=1200`，续页省略。遇到过长差量，采用返回的 `pts` 和服务器当前时间，删除 `seq`、清空频道状态并调用 `onDifferenceTooLong()`。 [apiUpdatesManager.ts:398](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L398) · [apiUpdatesManager.ts:480](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L480)

## 7. [updates.getChannelDifference](https://core.telegram.org/method/updates.getChannelDifference) · 补齐单个频道或超级群

```tl
updates.getChannelDifference#3173d78
    flags:#
    force:flags.0?true
    channel:InputChannel
    filter:ChannelMessagesFilter
    pts:int
    limit:int
    = updates.ChannelDifference;
```

频道和超级群各有独立的 `pts`。已有本地状态时，启动补公共差量即可从中收到 [`updateChannelTooLong`](https://core.telegram.org/constructor/updateChannelTooLong)，无需遍历所有群。这个提示要求主动拉取该群差量，**不表示旧增量已经过期**。发现频道 `pts` 缺口也可以触发同一请求。

`filter` 可限制消息范围。**`limit` 只限制单次返回量**，频道接口没有第 6 节公共差量的 `pts_total_limit` 参数。常规差量未置 `final` 时，保存本页进度并从该位置续拉。即使 `limit=100`，只要旧增量仍可接续，也可能要拉很多页。完成后，仅对正在查看的频道或超级群按 `timeout` 短轮询。

| [返回类型](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L782) | 内容与处理 |
| --- | --- |
| `updates.channelDifferenceEmpty` | 没有待应用的更新，采用返回的 `pts` |
| `updates.channelDifference` | 应用 `new_messages`、`other_updates`，采用本页 `pts` |
| [`updates.channelDifferenceTooLong`](https://core.telegram.org/constructor/updates.channelDifferenceTooLong) | 旧进度无法接续。`dialog.pts` 提供新基线，`messages` 是最近的消息，不是从旧进度开始的第一页。此结果没有顶层 `pts` 或 `other_updates` |

### 超级群离线后的大缺口

**追平 `pts` 不要求下载离线期间的全部消息。** [官方文档](https://core.telegram.org/api/updates#recovering-gaps-for-very-old-messages)说明，用于补差的更新序列（Message Box）容量有限。每个超级群或频道通常保留约 10 万个 `pts` 的跨度，私聊和普通群共享的公共序列通常约 500 万。这是可变的服务端实现细节，既不是消息条数，也不是聊天历史的保留期限。客户端以返回类型为准，不按这些数字自行跳过更新。

例如离线前该群 `pts=100000`，重连时已到 `400000`。若旧增量已过期，服务端可返回 `channelDifferenceTooLong`，附 `dialog.pts=400000` 和最近一批消息。客户端重建该群状态后，下一条 `pts=400001, pts_count=1` 的更新就能正常接续。中间的历史可以一直未加载，重建本身也不把这些消息标为已读。

离线期间已缓存的消息可能被编辑或删除，不能只改进度。两端的处理不同：

- **tdesktop**　[常规请求](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L808)用空过滤器、[`limit=100`](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L88)，依触发路径设置 `force`。[收到过长差量](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L434)时，若已有历史，先标记缓存未覆盖底部，尝试用旧 `pts` 和[已加载的消息 ID 区间](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L880)另发校验请求。随后用 `dialog.pts` 初始化频道进度，应用会话和最近消息。活跃会话的轮询超时缺省为 1 秒。
- **tweb**　[常规请求](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L543)用空过滤器、`limit=1000`，省略 `force`。[订阅](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L1036)按频道计数，首次立即检查，之后每 3 秒检查，避开正在同步或刚拉取过的频道。过长时[删除该群进度](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L564)，发出本地 `updateChannelReload`，[清理该群缓存并重载会话](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L13055)。重载调用 [`messages.getPeerDialogs`](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L7406)，不直接复用过长差量中的 `dialog`。

**旧消息按需取回。** 普通浏览用第 9 节的 `messages.getHistory`。若要修复超出频道更新窗口的历史缺口，官方指出该方法也受窗口限制，应在实际查看时用 [`channels.getMessages`](https://core.telegram.org/method/channels.getMessages) 按 ID 分批查询所需区间，每批最多 200 个 ID。极旧消息仍可能不可访问。可单独记录已核实的区间，避免把删除造成的 ID 跳号当成漏收。

## 8. [messages.getDialogs](https://core.telegram.org/method/messages.getDialogs) · 分页读取会话列表

```tl
messages.getDialogs#a0f4cb4f
    flags:#
    exclude_pinned:flags.0?true
    folder_id:flags.1?int
    offset_date:int
    offset_id:int
    offset_peer:InputPeer
    limit:int
    hash:long
    = messages.Dialogs;
```

取账号的会话条目及关联消息、用户和群组。可按文件夹筛选、排除置顶。`offset_date, offset_id, offset_peer` 共同定位分页边界，`hash` 用于缓存校验。返回 `dialogs`、`dialogsSlice` 或 `dialogsNotModified`。频道条目的 `dialog.pts` 可提供初始频道位置。

- **tdesktop**　`requestMoreDialogs` 指定文件夹并排除置顶，首批请求 20 条，后续请求 500 条，`hash=0`。置顶会话走 `requestPinnedDialogs`。这里是请求数量，服务端可以返回更少。 [apiwrap.cpp:134](../.reference/tdesktop/Telegram/SourceFiles/apiwrap.cpp#L134) · [apiwrap.cpp:996](../.reference/tdesktop/Telegram/SourceFiles/apiwrap.cpp#L996) · [apiwrap.cpp:1070](../.reference/tdesktop/Telegram/SourceFiles/apiwrap.cpp#L1070)
- **tweb**　普通列表分支传文件夹和三个偏移量，使用 `useLimit=100` 与 `hash='0'`，没有设置 `exclude_pinned`。 [appMessagesManager.ts:6213](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L6213) · [appMessagesManager.ts:6496](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L6496)

## 9. [messages.getHistory](https://core.telegram.org/method/messages.getHistory) · 读取指定会话的历史消息

```tl
messages.getHistory#4423e6c5
    peer:InputPeer
    offset_id:int
    offset_date:int
    add_offset:int
    limit:int
    max_id:int
    min_id:int
    hash:long
    = messages.Messages;
```

`peer` 选定会话。`offset_id`、`offset_date` 定位，`add_offset` 允许负向移动窗口，`limit` 指定数量。非零 `min_id`、`max_id` 分别为开区间下界和上界。结果可为完整页、切片、含频道 `pts` 的 `channelMessages` 或未修改。按历史翻页不能替代同步编辑、删除等事件。

- **tdesktop**　本地可见的两个专用调用中，`requestFakeChatListMessage` 取最近 2 条以补列表预览，`requestGroupAround` 以目标消息为锚点，用 `add_offset=-10, limit=19` 补齐相册。 [data_histories.cpp:585](../.reference/tdesktop/Telegram/SourceFiles/data/data_histories.cpp#L585) · [data_histories.cpp:634](../.reference/tdesktop/Telegram/SourceFiles/data/data_histories.cpp#L634)
- **tweb**　`requestHistory` 统一构造偏移和数量，普通历史分支用 `max_id=min_id=hash=0`。回复、收藏和搜索场景分流到其他方法。等待结果期间若频道可见边界发生变化，会重新请求。 [appMessagesManager.ts:15073](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L15073) · [appMessagesManager.ts:15178](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L15178)

### 历史页、已读位置与更新位置

在超级群中，可以保留上次浏览的窗口，再用 `offset_id=0, offset_date=0, add_offset=0, limit=50` 请求最新一页，不必先取两者之间的消息。实际返回数量受可见范围等条件限制。[`dialog`](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L225) 分别存放 `top_message`（最新消息）、`read_inbox_max_id`（收件已读边界）和可选的 `pts`（频道更新位置）。历史查询不等于调用 [`channels.readHistory`](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L3026)，屏内滚动偏移也不是 `pts`。

[`messages.channelMessages`](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L300) 的 `count`、本页 `messages` 长度和 `pts` 含义不同。`pts` 是事件序列的位置，[编辑](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L366)和[删除](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L357)也能推进它。对带 `pts_count` 的实时更新，连续条件是 `local_pts + pts_count == pts`。`pts_count` 可以为零，不是外层更新数组的长度。

本地 tweb [处理历史结果](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L15230)时，若有 `pts` 就调用 [`addChannelState`](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L682)。其中 `??=` 只在没有该频道状态时初始化。首次只取一页也能建立频道进度；已有进度时，翻到最新页不覆盖它，漏掉的更新仍走[频道补差](../.reference/tweb/src/lib/appManagers/apiUpdatesManager.ts#L543)。这条路径不适用于共享公共进度的普通群。

类似地，[`messages.getPeerDialogs`](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L2766) 的[结果](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl#L878)同时带指定会话的数据与公共 `state`。这说明查询可携带同步位置，不能据此推断客户端已取得整个账号的历史或所有分页固定在同一时刻。

## 10. [messages.sendMessage](https://core.telegram.org/method/messages.sendMessage) · 发送一条消息

```tl
messages.sendMessage#fef48f62
    flags:#
    no_webpage:flags.1?true
    silent:flags.5?true
    background:flags.6?true
    clear_draft:flags.7?true
    noforwards:flags.14?true
    update_stickersets_order:flags.15?true
    invert_media:flags.16?true
    allow_paid_floodskip:flags.19?true
    peer:InputPeer
    reply_to:flags.0?InputReplyTo
    message:string
    random_id:long
    reply_markup:flags.2?ReplyMarkup
    entities:flags.3?Vector<MessageEntity>
    schedule_date:flags.10?int
    schedule_repeat_period:flags.24?int
    send_as:flags.13?InputPeer
    quick_reply_shortcut:flags.17?InputQuickReplyShortcut
    effect:flags.18?long
    allow_paid_stars:flags.21?long
    suggested_post:flags.22?SuggestedPost
    rich_message:flags.23?InputRichMessage
    = Updates;
```

向 `peer` 发送文本或支持的富文本内容。`random_id` 由客户端生成，同一次发送重试时沿用，用于去重及关联本地待发送项。返回 `Updates`，可能包含 `updateMessageID`，也可能直接返回 `updateShortSentMessage`，不保证回传完整 `Message`。

- **tdesktop**　通过 `Histories::PrepareMessage` 和 `sendPreparedMessage` 提交。收到短响应时用 `randomId` 查找本地消息，处理服务端 ID 映射，调用 `applySentMessage` 补齐字段并检查 `pts`。 [apiwrap.cpp:5301](../.reference/tdesktop/Telegram/SourceFiles/apiwrap.cpp#L5301) · [api_updates.cpp:1685](../.reference/tdesktop/Telegram/SourceFiles/api/api_updates.cpp#L1685)
- **tweb**　通过 `invokeApiAfter` 关联同一会话的待发送请求。收到短响应时复制本地消息并补齐字段，合成本地 `updateMessageID` 和对应的新消息更新交给更新管理器。 [appMessagesManager.ts:3484](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L3484)

## 11. [messages.deleteHistory](https://core.telegram.org/method/messages.deleteHistory) · 批量清理指定会话的消息

```tl
messages.deleteHistory#b08f922a
    flags:#
    just_clear:flags.0?true
    revoke:flags.1?true
    peer:InputPeer
    max_id:int
    min_date:flags.2?int
    max_date:flags.3?int
    = messages.AffectedHistory;
```

`max_id` 指定清理上界，两端清理全部时传 0。`just_clear` 表示清空本方历史，`revoke` 请求对所有参与者撤回，受权限和会话类型约束。`min_date` 与 `max_date` 用于限定时间，非用户会话可能被拒绝。返回 `messages.affectedHistory(pts, pts_count, offset)`。处理进度后，若 `offset>0`，按原条件继续调用至 0。请求没有 `offset` 入参。

- **tdesktop**　全量清理和按日期清理分开处理。日期路径把首日零点和末日最后一秒各向外扩一秒，设置 `just_clear` 与日期标志。两条路径都用 `applyAffectedHistory` 处理结果，并按需续删。 [data_histories.cpp:908](../.reference/tdesktop/Telegram/SourceFiles/data/data_histories.cpp#L908) · [data_histories.cpp:929](../.reference/tdesktop/Telegram/SourceFiles/data/data_histories.cpp#L929)
- **tweb**　`doFlushHistory` 依据普通会话、话题、收藏和指定参与者选择方法。普通路径传 `max_id=0` 及可选日期，按 `offset` 递归。带日期时绕开缺少日期参数的 `channels.deleteHistory`，避免清空整个频道。 [appMessagesManager.ts:7619](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L7619) · [appMessagesManager.ts:7655](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L7655) · [appMessagesManager.ts:7690](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L7690)
