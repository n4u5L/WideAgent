# Telegram 如何分开同步消息与传输文件

本文讨论普通云聊天中的照片、视频和文档，使用本地 [tdesktop Layer 237 的 TL 定义](../.reference/tdesktop/Telegram/SourceFiles/mtproto/scheme/api.tl) 和 tweb Layer 233 的典型调用路径。秘密聊天、外部网页资源和实时通话另有协议。

**消息进度回答“哪些变化已经应用”，文件进度回答“哪些字节在本机可用”。** 两者都可以使用 MTProto RPC。文件流量可由专用连接和队列承载，协议没有要求每条消息与每个文件必须使用不同的物理连接。

## 一条 64 MiB 视频消息

假设收件方桌面端和 Web 端的公共 `pts` 都为 100，期间只发生下面两次普通消息事件，每次 `pts_count=1`。

| 操作 | 收件方消息状态 | 桌面端视频 | Web 端视频 |
| --- | --- | --- | --- |
| 发送者上传全部分片 | 尚未发布，仍为 100 | 无 | 无 |
| 发送者提交视频消息，两台设备接收并应用 | 收到消息 808，进度 101 | 自动下载了部分内容 | 仅显示元数据和预览 |
| 发送者发出后续文字，两台设备应用 | 收到消息 809，进度 102 | 下载中断 | 仍未下载 |
| Web 端用户拖动播放进度条 | 仍为 102 | 可稍后重试 | 按需取目标区间 |

两台接收设备可独立维护下载任务、自动下载策略和缓存。即使其中一台完整下载了视频，另一台也不会因此多收到一条表示下载完成的消息事件。

## 1. 上传和发布有先后依赖

对于新文件，发送端先在本地生成临时 `file_id`，按从 0 开始的 `file_part` 上传。每次返回的 `Bool` 只确认该分片操作。服务端暂存分片，暂存期有限。客户端在分片就绪后自行构造 `InputFile`，再把它放进 `InputMedia`。

```tl
upload.saveFilePart#b304a621 file_id:long file_part:int bytes:bytes = Bool;
upload.saveBigFilePart#de7b673d file_id:long file_part:int file_total_parts:int bytes:bytes = Bool;
inputFile#f52ff27f id:long parts:int name:string md5_checksum:string = InputFile;
inputFileBig#fa4f0bb5 id:long parts:int name:string = InputFile;
```

- **发送新文档**。构造 `inputMediaUploadedDocument(file=…, mime_type=…, attributes=…)`，通过 `messages.sendMedia` 提交给目标会话。发送方可在此之前显示本地待发送项和上传进度。只有发布成功，接收端才有正式消息可同步。
- **先准备媒体**。`messages.uploadMedia` 可将上传结果转换成 `MessageMedia`，供相册等场景后续使用。它本身不向聊天发布消息，单文件发送也无需一律先调这一步。
- **复用已有媒体**。若已有可用的 `Document`，可用 `inputDocument` 包装其引用，再构造 `inputMediaDocument` 发送，通常无需重传字节。照片有对应的 Photo 类型。

```tl
inputMediaUploadedDocument#37c9330 flags:# nosound_video:flags.3?true force_file:flags.4?true spoiler:flags.5?true file:InputFile thumb:flags.2?InputFile mime_type:string attributes:Vector<DocumentAttribute> stickers:flags.0?Vector<InputDocument> video_cover:flags.6?InputPhoto video_timestamp:flags.7?int ttl_seconds:flags.1?int = InputMedia;
messages.uploadMedia#14967978 flags:# business_connection_id:flags.0?string peer:InputPeer media:InputMedia = MessageMedia;
inputDocument#1abfb575 id:long access_hash:long file_reference:bytes = InputDocument;
inputMediaDocument#a8763ab5 flags:# spoiler:flags.2?true id:InputDocument video_cover:flags.3?InputPhoto video_timestamp:flags.4?int ttl_seconds:flags.0?int query:flags.1?string = InputMedia;
messages.sendMedia#330e77f flags:# silent:flags.5?true background:flags.6?true clear_draft:flags.7?true noforwards:flags.14?true update_stickersets_order:flags.15?true invert_media:flags.16?true allow_paid_floodskip:flags.19?true peer:InputPeer reply_to:flags.0?InputReplyTo media:InputMedia message:string random_id:long reply_markup:flags.2?ReplyMarkup entities:flags.3?Vector<MessageEntity> schedule_date:flags.10?int schedule_repeat_period:flags.24?int send_as:flags.13?InputPeer quick_reply_shortcut:flags.17?InputQuickReplyShortcut effect:flags.18?long allow_paid_stars:flags.21?long suggested_post:flags.22?SuggestedPost = Updates;
```

`messages.sendMedia` 的返回类型是 `Updates`。正式发送使用 `random_id` 去重并关联待发送项。若响应丢失，同一次发送重试要沿用该值。上传使用的 `file_id`、正式媒体的 `document.id`、消息的 `message.id` 和发送的 `random_id` 各有用途，不能互相代替。

## 2. 消息同步到媒体描述为止

接收端典型路径为 `Updates → updateNewMessage → message.media → messageMediaDocument → document`。还可从频道更新、差量响应的 `new_messages` 或历史页获得消息。

```tl
updateNewMessage#1f2b0afd message:Message pts:int pts_count:int = Update;
updateNewChannelMessage#62ba04d9 message:Message pts:int pts_count:int = Update;
messageMediaDocument#52d8ccd9 flags:# nopremium:flags.3?true spoiler:flags.4?true video:flags.6?true round:flags.7?true voice:flags.8?true document:flags.0?Document alt_documents:flags.5?Vector<Document> video_cover:flags.9?Photo video_timestamp:flags.10?int ttl_seconds:flags.2?int = MessageMedia;
document#8fd4c4d8 flags:# id:long access_hash:long file_reference:bytes date:int mime_type:string size:long thumbs:flags.0?Vector<PhotoSize> video_thumbs:flags.1?Vector<VideoSize> dc_id:int attributes:Vector<DocumentAttribute> = Document;
photoStrippedSize#e0b0bc2e type:string bytes:bytes = PhotoSize;
```

`document` 包含大小、MIME 类型、属性、缩略图、所在数据中心和取文件所需的信息。原文件字节不会按文件大小塞进消息更新。小预览可以内联，例如 `photoStrippedSize.bytes`。正文、说明、实体和富文本结构也可以内联，不能把这套机制推广成任意大字段都会自动转引用。

实时消息先在对应序列检查 `local_pts + pts_count == pts`。私聊和普通群使用公共序列，频道和超级群分别维护自己的序列。应用包含媒体描述的消息后即可推进进度。更新缺口通过 `updates.getDifference` 或 `updates.getChannelDifference` 补差；若[超级群的旧增量已过期](telegram-api.md#超级群离线后的大缺口)，重建进度时连中间的消息都不必全部取回。同步追平不表示附件已缓存，下载附件也不能填补更新缺口。

## 3. 获取文件字节

从媒体描述选出资源和规格。用 `dc_id` 选择目标数据中心，用 `id`、`access_hash`、`file_reference` 和 `thumb_size` 构造文件位置。文档原件通常用空的 `thumb_size`，照片按所需尺寸类型选择。相同媒体的缩略图和原件可以分别缓存。

```tl
inputDocumentFileLocation#bad07584 id:long access_hash:long file_reference:bytes thumb_size:string = InputFileLocation;
inputPhotoFileLocation#40181ffe id:long access_hash:long file_reference:bytes thumb_size:string = InputFileLocation;
upload.getFile#be5335be flags:# precise:flags.0?true cdn_supported:flags.1?true location:InputFileLocation offset:long limit:int = upload.File;
upload.file#96a18d5 type:storage.FileType mtime:int bytes:bytes = upload.File;
upload.fileCdnRedirect#f18cda44 dc_id:int file_token:bytes encryption_key:bytes encryption_iv:bytes file_hashes:Vector<FileHash> = upload.File;
upload.getCdnFile#395f69da file_token:bytes offset:long limit:int = upload.CdnFile;
```

客户端查本地缓存，缺少时用 `offset` 和 `limit` 请求字节范围。`upload.file.bytes` 是这次请求的内容。分片可并发、乱序完成，按偏移写入或交给播放器。完整下载要求所有目标范围就绪，播放可能只需要部分范围。网络请求仍须遵守 [Telegram 文件 API](https://core.telegram.org/api/files) 的对齐和大小限制，播放器请求的任意字节范围可能需要先对齐再裁剪。

声明 `cdn_supported` 的请求还可能收到 `upload.fileCdnRedirect`。客户端根据响应切换至 CDN，使用 `upload.getCdnFile` 取回分片，解密并验证哈希后才交付内容。CDN 重定向、校验和重取都属于文件任务。

## 4. tdesktop 和 tweb 的具体实现

| 阶段 | tdesktop | tweb |
| --- | --- | --- |
| 常规文档上传 | [Uploader](../.reference/tdesktop/Telegram/SourceFiles/storage/file_upload.cpp#L815) 按大小和最大分片数选取 32、64、128、256 或 512 KiB。文档严格大于 [30 MiB](../.reference/tdesktop/Telegram/SourceFiles/storage/file_upload.h#L29) 时用大文件方法。通过 `MTP::uploadDcId` 分配请求。 | [ApiFileManager.upload](../.reference/tweb/src/lib/appManagers/apiFileManager.ts#L1193) 用 `Blob.slice` 取分片，标记 `fileUpload`。常规已知大小从 64 KiB 起按需倍增，上限 512 KiB。大小达到 10 MiB 就用大文件方法。 |
| 提交与接收 | [sendUploadedDocument](../.reference/tdesktop/Telegram/SourceFiles/apiwrap.cpp#L4696) 接手上传结果。消息处理中的 [processDocument](../.reference/tdesktop/Telegram/SourceFiles/data/data_session.cpp#L4142) 维护本地 `DocumentData`。 | [构造上传媒体](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L3858) 后走 [sendMedia](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L3996)。保存消息时把 [媒体及其来源](../.reference/tweb/src/lib/appManagers/appMessagesManager.ts#L8576) 交给 `saveDoc`。 |
| 常规下载 | [DownloadMtprotoTask](../.reference/tdesktop/Telegram/SourceFiles/storage/download_manager_mtproto.cpp#L556) 在下载 DC 上按 [128 KiB](../.reference/tdesktop/Telegram/SourceFiles/storage/download_manager_mtproto.h#L26) 请求。普通存储文件声明 `cdn_supported`，实现了 [重定向](../.reference/tdesktop/Telegram/SourceFiles/storage/download_manager_mtproto.cpp#L674) 和 [SHA-256 校验](../.reference/tdesktop/Telegram/SourceFiles/storage/download_manager_mtproto.cpp#L776)。 | [requestFilePart](../.reference/tweb/src/lib/appManagers/apiFileManager.ts#L476) 按 DC、队列和优先级调度，设置 `fileDownload`。这里仅传 `location, offset, limit`，未声明 CDN 支持。普通已知大小的下载可按 [分片算法](../.reference/tweb/src/lib/appManagers/apiFileManager.ts#L531) 选到 1 MiB，也允许上层指定分片大小。 |
| 缓存与播放 | [普通文件加载器](../.reference/tdesktop/Telegram/SourceFiles/storage/file_download_mtproto.cpp#L144) 按偏移接收分片。[流媒体加载器](../.reference/tdesktop/Telegram/SourceFiles/media/streaming/media_streaming_loader_mtproto.cpp#L45) 可先复用已下载区间，再按播放优先级请求缺失区间。 | [普通下载](../.reference/tweb/src/lib/appManagers/apiFileManager.ts#L935) 可复用浏览器文件缓存。[Service Worker](../.reference/tweb/src/lib/serviceWorker/stream.ts#L218) 接受播放器的 HTTP Range，查分片缓存、对齐请求并裁剪响应。浏览器的 Range 与 Telegram 的 `upload.getFile` 是两层接口。 |

上表记录本地代码，不能把某端常量当成全局协议限制。[官方文件文档](https://core.telegram.org/api/files) 对已知大小文件写的是大于 10 MB 走大文件上传，与上述桌面端实现有出入。未知总长度的流式上传另有规则。普通上传除末片外等长，分片大小必须是 1024 的倍数且能整除 512 KiB。上传分片大小和下载请求大小无需相同。

## 5. 引用过期与失败恢复

`file_reference` 是可能过期的服务端引用。客户端保留媒体来源，才能在过期后按来源重新取得描述。以普通消息附件为例，原消息仍可访问时，可以用其会话和消息 ID 重新读取消息，提取同一媒体的新引用，重试失败的区间。这个定点读取与按 `pts` 补差目的不同。

- **tdesktop** 在 [normalPartFailed](../.reference/tdesktop/Telegram/SourceFiles/storage/download_manager_mtproto.cpp#L1028) 识别 `FILE_REFERENCE_*`。API 层[按来源合并刷新请求](../.reference/tdesktop/Telegram/SourceFiles/apiwrap.cpp#L2946)，普通消息和频道消息分别可走 [messages.getMessages 或 channels.getMessages](../.reference/tdesktop/Telegram/SourceFiles/apiwrap.cpp#L3091)。[更新下载位置](../.reference/tdesktop/Telegram/SourceFiles/storage/download_manager_mtproto.cpp#L482) 后若引用未变则报告失败，变更后重新请求尚未完成的分片。
- **tweb** 在 [invokeApiWithReference](../.reference/tweb/src/lib/appManagers/apiFileManager.ts#L645) 处理 `FILE_REFERENCE_EXPIRED` 和 `FILE_REFERENCE_INVALID`。[按旧引用的字节值共享刷新任务](../.reference/tweb/src/lib/appManagers/apiFileManager.ts#L719)，由 [ReferencesStorage](../.reference/tweb/src/lib/storages/references.ts#L298) 根据上下文重载原消息等来源，再用更新后的引用重试。

| 失败点 | 应恢复的状态 |
| --- | --- |
| 分片未上传齐或暂存已过期 | 补传缺片，必要时重传文件。已有本地气泡不代表消息已发布。 |
| 上传成功，正式发送结果未知 | 按原发送标识核对或重试正式 RPC，避免重复发布。 |
| 消息事件遗漏 | 按消息序列补差。即使文件已在缓存中，也不能据此推断消息内容、归属或删除状态。 |
| 文件下载中断、用户取消或缓存被回收 | 保持已应用的消息进度。后续按本地仍可用的区间决定重取范围，协议支持按区间请求，不保证每个客户端跨进程保留部分文件。 |
| 原消息已删除、媒体被替换或权限丢失 | 旧引用可能无法再刷新。按最新消息状态处理，不能承诺附件始终可下载，也无需为文件失败回退 `pts`。 |

参考：[文件引用](https://core.telegram.org/api/file_reference) · [CDN 文件传输](https://core.telegram.org/api/cdn) · [更新同步](https://core.telegram.org/api/updates) · [本地 RPC 对照](telegram-api.md)。
