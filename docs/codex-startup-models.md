# Codex 如何用 `build_startup_models` 准备模型目录

基于本地 `.reference/codex` 的 `2db65292e416`。下文沿 [thread-manager-sample](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L123) 的普通线程路径追踪，并对照 app-server 和测试源码。未编译运行 Rust 测试。

**`codex_core_api::build_startup_models` 给 `ThreadManager` 准备一份可共享的模型目录，同时保留创建它所用的凭据、运行时身份和工厂。** 标准实现会当场创建目录管理器。读取模型缓存、请求远端目录和选定线程模型发生在后续调用中。这个过程处理的是[模型元数据](../.reference/codex/codex-rs/protocol/src/openai_models.rs#L441)，包括模型名、上下文窗口、推理档位和工具能力，不加载模型权重，也不提交推理请求。

## 从样例看调用顺序

`codex_core_api` 是公开入口。沿着 [core-api](../.reference/codex/codex-rs/core-api/src/lib.rs#L76) → [core](../.reference/codex/codex-rs/core/src/lib.rs#L226) → [thread_manager](../.reference/codex/codex-rs/core/src/thread_manager.rs#L755) 的三处 `pub use`，可以找到[实现](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L36)。

```rust
pub fn build_startup_models(
    config: &Config,
    credentials: Arc<AuthManager>,
    installation_id: String,
    factory: Arc<dyn ModelCatalogFactory>,
) -> StartupModels
```

| 阶段 | 样例中发生的事 |
| --- | --- |
| [调用前](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L123) | 宿主准备 `Config`、共享的 `AuthManager` 和安装 ID。[`resolve_installation_id`](../.reference/codex/codex-rs/runtime-agent-instance/src/installation_id.rs#L19) 从 `CODEX_HOME/installation_id` 读取或生成 UUID。这个 ID 属于安装实例，与 `thread_id`、`session_id` 无关。 |
| [第 149 行](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L149) | 样例传入 `ModelCatalogSettings::disk(config.codex_home.to_path_buf())`。函数同步返回 `StartupModels`，签名没有 `async` 和 `Result`。 |
| [第 155 行](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L155) | `ThreadManager::new` 按值接收并[拆开四个字段](../.reference/codex/codex-rs/core/src/thread_manager.rs#L789)，把它们存进共享状态。插件管理器也拿到相同的凭据和运行时认证槽。 |
| [第 171 行](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L171) | `start_thread` 按本线程的配置和身份选择目录，再由 [`Session::resolve_startup_model`](../.reference/codex/codex-rs/core/src/session/mod.rs#L733) 确定模型名和元数据。样例在第 179 行才提交用户轮次。 |

样例[固定选择内置 OpenAI 提供方](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L235)，把 `--model` 放进 `config.model`，设置 [`model_catalog: None`](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L375)，并[采用默认功能开关](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L431)。这个版本默认[启用 API Key 模型发现](../.reference/codex/codex-rs/features/src/lib.rs#L1802)、[关闭运行时实例](../.reference/codex/codex-rs/features/src/lib.rs#L2800)。样例的这些选择不限制其他宿主。

## 为什么要把目录和认证一起交给 ThreadManager

假设宿主启动时使用提供方 A，随后要给一个新线程指定提供方 B。只保存 A 的模型列表，无法向 B 查询能力。只保存 A 的管理器，也无法知道宿主希望 B 使用磁盘缓存、自定义缓存，还是完全关闭持久化。因此 [`StartupModels`](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L19) 将四个字段一并交给线程管理器。

| 字段 | 用途 |
| --- | --- |
| `credentials: Arc<AuthManager>` | 共享宿主的凭据管理器，线程选择目录时可以判断凭据是否由同一个对象管理。 |
| `runtime_auth: RuntimeAuthSlot` | 在同一认证上下文内共享可延迟初始化的运行时认证管理器。 |
| `installation_id: String` | 保留安装 ID，供后续线程启用运行时认证时使用。 |
| [`catalog: ThreadModelCatalog`](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L83) | 保存启动目录管理器、提供方配置、可选静态目录、工厂、API Key 发现默认值和可选运行时认证模式。 |

## 构造时执行了哪些代码

1. [四参数入口](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L36) 创建一个默认的 `RuntimeAuthSlot`，转入 `build_startup_models_with_runtime_auth`。该槽的类型是 [`Arc<OnceLock<Arc<RuntimeAuthManager>>>`](../.reference/codex/codex-rs/core/src/runtime_auth.rs#L12)。[`runtime_for_config`](../.reference/codex/codex-rs/core/src/runtime_auth.rs#L29) 检查 `Feature::RuntimeAgentInstances`。关闭时本次取到 `None`，后续线程仍可启用。开启时通过 `get_or_init` 获取或创建管理器，首次初始化用到凭据、`chatgpt_base_url` 和安装 ID。构造时[不会注册实例或生成密钥](../.reference/codex/codex-rs/runtime-agent-instance/src/manager.rs#L83)。
2. [构造函数](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L59) 将凭据和可选的运行时管理器、认证模式组合为 [`ProviderAuthContext`](../.reference/codex/codex-rs/model-provider/src/auth.rs#L41)，再根据 `config.model_provider` 创建提供方。通用提供方[分别判断目录与推理目的地址](../.reference/codex/codex-rs/model-provider/src/provider.rs#L539)是否使用运行时认证。
3. [`ThreadModelCatalog::new`](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L110) 立即调用 `factory.build(provider, catalog, api_key_model_discovery_default)`。标准[工厂实现](../.reference/codex/codex-rs/model-provider/src/catalog_factory.rs#L24)复制缓存设置，写入发现开关，再让提供方创建管理器。宿主也可以传入自定义实现，其内部行为由宿主决定。

宿主可以在交出 `startup` 前调用 `startup.models_manager()`，之后调用 `thread_manager.get_models_manager()`。两者都克隆同一个 [`Arc<dyn ModelsManager>`](../.reference/codex/codex-rs/models-manager/src/manager.rs#L365)，可以共享预取结果。仅获取句柄不会触发预取。[线程自身的推理提供方](../.reference/codex/codex-rs/core/src/session/mod.rs#L1163)在创建会话时另行构造。

## 标准工厂会给出什么目录

| 条件 | 构造结果和后续行为 |
| --- | --- |
| 通用提供方，`config.model_catalog = Some(...)` | 直接使用 [`StaticModelsManager`](../.reference/codex/codex-rs/model-provider/src/provider.rs#L770)，优先于远程目录地址。常规配置加载器已在[读取 `model_catalog_json`](../.reference/codex/codex-rs/core/src/config/mod.rs#L2470) 时解析并检查非空。静态目录忽略刷新策略。 |
| 通用提供方，无静态目录，设置了 `model_catalog_url` | 创建 `OpenAiModelsManager`，再调用 [`with_provider_catalog`](../.reference/codex/codex-rs/models-manager/src/manager.rs#L519) 清空初始内置列表。没有可用快照时不拿内置模型填充该目录。 |
| 通用提供方，两者都没设置 | 创建 [`OpenAiModelsManager`](../.reference/codex/codex-rs/models-manager/src/manager.rs#L493)。标准设置用[编译时嵌入的 `models.json`](../.reference/codex/codex-rs/models-manager/src/lib.rs#L19) 初始化内存。后续按[认证和返回内容](../.reference/codex/codex-rs/models-manager/src/manager.rs#L1091)决定采用远端列表或按模型名与内置列表合并。 |
| Amazon Bedrock 或 GCP | [提供方工厂](../.reference/codex/codex-rs/model-provider/src/provider.rs#L471) 选择专门实现。[Bedrock](../.reference/codex/codex-rs/model-provider/src/amazon_bedrock/mod.rs#L453) 和 [GCP](../.reference/codex/codex-rs/model-provider/src/gcp/mod.rs#L150) 分别处理各自的静态目录。 |

[`ModelCatalogSettings::disk`](../.reference/codex/codex-rs/models-manager/src/manager.rs#L401) 只配置缓存路径与有效期。默认文件为 `CODEX_HOME/models_cache.json`，[有效期 300 秒](../.reference/codex/codex-rs/models-manager/src/manager.rs#L46)。实际读取时检查[客户端版本和新鲜度](../.reference/codex/codex-rs/models-manager/src/cache.rs#L224)，还要匹配[提供方与认证身份](../.reference/codex/codex-rs/models-manager/src/manager.rs#L1164)。`with_cache` 允许宿主自定义缓存，`default()` 不挂缓存后端，管理器仍保有内存快照。

## 线程怎样选择目录和模型

普通线程启动时，[线程管理器](../.reference/codex/codex-rs/core/src/thread_manager.rs#L2216)先确定当前凭据、运行时模式、提供方和调用来源 `originator`，然后按 [`for_thread` 和 `for_config`](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L134) 选择管理器。

- **目录内容**优先用线程显式配置。线程未提供且提供方匹配时，允许沿用启动时的静态目录。直接调用 [`models_manager_for_config`](../.reference/codex/codex-rs/core/src/thread_manager.rs#L1317) 则按传入配置原样判断，不走这一步继承。
- **基础管理器**只有在凭据是同一个 `Arc`、可选运行时模式相同、提供方匹配、有效静态目录相等、API Key 发现默认值相同时才复用。否则重新调用保存的工厂。提供方比较仅忽略 `request_max_retries`、`stream_max_retries`、`supports_websockets`，仍比较请求头和路由。仅改变 `config.model` 不影响这个判断。
- **调用来源**还可能改变最终结果。动态管理器对[支持的来源](../.reference/codex/codex-rs/models-manager/src/originator.rs#L17)维护[独立目录](../.reference/codex/codex-rs/models-manager/src/manager.rs#L660)。例如 `codex_work_web` 与 `codex_work_desktop` 有各自的请求头和[缓存文件](../.reference/codex/codex-rs/models-manager/src/cache.rs#L176)。普通来源沿用基础管理器。

[选定目录之后](../.reference/codex/codex-rs/core/src/session/mod.rs#L733)，根线程先执行 `list_models(OnlineIfUncached, …)`，即便给了 `--model` 也会走这一步。子 Agent 在选目录时先调用 [`ensure_initialized`](../.reference/codex/codex-rs/models-manager/src/manager.rs#L557)，已有匹配快照就保留，缺少时可能读缓存或联网。进入选模型阶段后，子 Agent 只用 `InMemory`。

接着调用 `get_default_model` 和 `get_model_info`。动态管理器[保留显式模型名](../.reference/codex/codex-rs/models-manager/src/manager.rs#L318)，未指定时会再次调用 `list_models`，从按优先级排序、按认证过滤的候选项中取[默认项或首项](../.reference/codex/codex-rs/models-manager/src/manager.rs#L1283)。静态管理器支持[在允许回退时替换不可用的指定模型](../.reference/codex/codex-rs/models-manager/src/manager.rs#L1218)，[`StartThreadOptions::new` 默认关闭回退](../.reference/codex/codex-rs/core/src/thread_manager.rs#L532)。

如果最终模型名为空，启动会报 `No models are available`。若已有名字却查不到对应元数据，标准实现会[合成带有 `Synthetic` 来源的描述](../.reference/codex/codex-rs/models-manager/src/manager.rs#L1361)，再[应用上下文窗口等配置](../.reference/codex/codex-rs/models-manager/src/model_info.rs#L20)。因此拿到了 `ModelInfo` 仍不能证明服务端接受该模型名。

## 排查启动时的目录请求

动态管理器的[加载逻辑](../.reference/codex/codex-rs/models-manager/src/manager.rs#L873)区分四种策略。`InMemory` 只读内存，`Offline` 可读缓存，`OnlineIfUncached` 优先尝试有效缓存，`Online` 跳过缓存读取。后两者是否发出目录请求还取决于[提供方、认证方式和发现开关](../.reference/codex/codex-rs/models-manager/src/manager.rs#L1048)。允许刷新时，客户端向 [`/models` 或配置的目录 URL](../.reference/codex/codex-rs/model-provider/src/models_endpoint.rs#L228) 发送带 `client_version` 的 [GET 请求](../.reference/codex/codex-rs/codex-api/src/endpoint/models.rs#L42)。

- **一次启动可能触发两次查询。** 根线程未指定模型时，首次列目录和选默认模型都可能走 `OnlineIfUncached`。使用 `default()` 时没有缓存后端，内存里已有上次结果也可能再次请求。[无缓存测试](../.reference/codex/codex-rs/core/src/thread_manager_tests.rs#L3767)对两次显式调用断言收到两个请求且没有生成缓存文件。
- **app-server 启动后可以立刻请求目录。** 它在开启运行时认证时[提前准备共享认证槽](../.reference/codex/codex-rs/app-server/src/lib.rs#L733)，调用[五参数版本](../.reference/codex/codex-rs/app-server/src/message_processor.rs#L413)，然后[单独启动刷新任务](../.reference/codex/codex-rs/app-server/src/message_processor.rs#L478)。[后台循环](../.reference/codex/codex-rs/app-server/src/models_refresh_worker.rs#L42)先按 `Online` 刷新，每次完成后等 270 秒。客户端的 [`model/list`](../.reference/codex/codex-rs/app-server/src/request_processors/catalog_processor.rs#L302) 另走 `OnlineIfUncached`。直接使用样例不会自动启动这个后台任务。
- **运行中也可以更新。** 收到 [`ModelsEtag`](../.reference/codex/codex-rs/core/src/session/turn.rs#L3981) 后，动态管理器在身份和 ETag 匹配时尝试为缓存续期，否则[尝试在线刷新](../.reference/codex/codex-rs/models-manager/src/manager.rs#L820)。[刷新失败](../.reference/codex/codex-rs/models-manager/src/manager.rs#L944)通常保留原有匹配快照，显式远端目录遇到访问被拒等情况会清除失效快照。

## 宿主该调用哪个接口

| 目的 | 接口 |
| --- | --- |
| 创建线程管理器，并自行决定目录缓存方式 | [`build_startup_models`](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L36) → `ThreadManager::new` |
| 独立查询目录，无需启动线程 | [`build_models_manager`](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L92) 直接返回共享管理器，固定传入磁盘设置。[CLI 的 debug models](../.reference/codex/codex-rs/cli/src/main.rs#L2276) 使用此路径。 |
| 拿启动目录做预取或展示 | [`startup.models_manager()`](../.reference/codex/codex-rs/core/src/thread_manager/model_catalog.rs#L26) 或 [`thread_manager.get_models_manager()`](../.reference/codex/codex-rs/core/src/thread_manager.rs#L1310)，再调用 `list_models` |
| 预查普通新线程或冷恢复线程将使用的模型 | [`thread_manager.resolve_startup_model(&options).await`](../.reference/codex/codex-rs/core/src/thread_manager.rs#L1346)，随后用同一份选项启动。预查也可能触发刷新。 |
| 查看已有线程下一轮所选模型，或查询该线程目录里的其他模型 | [`thread.selected_model_info().await` 或 `thread.model_info(…).await`](../.reference/codex/codex-rs/core/src/codex_thread.rs#L1559) |

可以用三组测试断言交叉核对这些边界。[提供方与来源测试](../.reference/codex/codex-rs/core/src/thread_manager_tests.rs#L3607)检查请求头、子 Agent 首轮元数据和普通来源的指针复用。[预查与线程测试](../.reference/codex/codex-rs/core/tests/suite/models_cache_auth.rs#L393)比较预查结果、实际启动结果和更换模型后的元数据。[后台任务测试](../.reference/codex/codex-rs/app-server/src/models_refresh_worker_tests.rs#L143)检查立即刷新、周期刷新与释放后停止。
