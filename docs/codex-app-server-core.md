# Codex 中 app-server 与 core 如何分工

以下分析基于本地 `.reference/codex` 的 `2db65292e416` 版本，主要跟踪普通交互式轮次。文中引用的测试只核对了用例和断言，未在本机编译运行。最后一节单独讨论 [WideHarness 的分层选择](server.md#server-与-core-的代码分层)。

假设用户在电脑上发起任务，又从手机打开同一线程。`core` 知道这一轮在执行什么、哪个工具还在等决定、下一次要发给模型什么内容。`app-server` 知道两个连接各自订阅了什么、哪条请求需要回复、恢复响应里还需要补发哪些内容。只要原线程仍在运行，手机就可以接回它。

## 先分清三个对象

| 对象 | 谁管理 | 保存什么 |
| --- | --- | --- |
| 运行中的线程 | `core::ThreadManager`、`CodexThread` 和内部 `Session` | 已加载线程、模型上下文、活动轮次、输入队列、工具等待中的答复 |
| 面向客户端的线程状态 | `app-server` 的 `ThreadStateManager` 与 `ThreadState` | 各连接的订阅、监听任务、待回复的中断请求、轮次摘要和当前界面所需的状态 |
| 可重新读取的线程记录 | 两层共用的 `ThreadStore` | 创建、恢复、追加和读取历史所需的数据，由具体存储后端决定如何保存 |

源码入口分别是 [运行线程表](../.reference/codex/codex-rs/core/src/thread_manager.rs#L717)、[执行会话](../.reference/codex/codex-rs/core/src/session/session.rs#L79)、[客户端线程状态](../.reference/codex/codex-rs/app-server/src/thread_state.rs#L123) 和 [存储接口](../.reference/codex/codex-rs/thread-store/src/store.rs#L191)。

注意同名概念。这里的 `core::Session` 是某个 `thread_id` 的执行环境，里面有一个 `active_turn`。[对外的 Thread](../.reference/codex/codex-rs/app-server-protocol/src/protocol/v2/thread_data.rs#L205) 另有整树共享的 `session_id`，还区分直接父线程、分叉来源和挂接关系。WideHarness 的 Session 对应这里的会话树。如果把并发限制设成每棵树只能有一个活动轮次，子 Agent 就无法并行工作。

## 同进程如何接起来

```text
客户端 ── 请求 ──→ app-server ── 方法调用、提交输入或操作 ──→ core
客户端 ←─ 响应、通知、审批请求 ── app-server ←─ 事件 ─────── core
                         ↘                         ↙
                            共用 ThreadStore
```

- **启动。** `MessageProcessor` 创建进程共用的 [ThreadStore](../.reference/codex/codex-rs/app-server/src/message_processor.rs#L363)，将同一实例交给 [ThreadManager](../.reference/codex/codex-rs/app-server/src/message_processor.rs#L420) 和 [请求处理器](../.reference/codex/codex-rs/app-server/src/message_processor.rs#L597)。宿主还可以注入策略。例如 `app-server` 实现[新轮次准入接口](../.reference/codex/codex-rs/app-server/src/turn_admission.rs#L110)，`core` 在[尝试启动新轮次](../.reference/codex/codex-rs/core/src/session/turn_input.rs#L594)时询问宿主，停机期间可以拒绝新的工作。
- **内嵌有两种用法。** [in_process](../.reference/codex/codex-rs/app-server/src/in_process.rs#L1) 用有界内存通道替代套接字，仍走同一套请求处理、握手和响应逻辑。另一条路径见 [thread-manager-sample](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L155)，宿主通过 `codex-core-api` 直接创建线程管理器，自己[提交输入并消费事件](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L443)。后一种用法需要宿主自行处理客户端交互。
- **依赖方向。** [app-server](../.reference/codex/codex-rs/app-server/Cargo.toml#L50) 直接依赖 `codex-core`。`core` 没有反向依赖这个服务实现，但[依赖了 app-server-protocol](../.reference/codex/codex-rs/core/Cargo.toml#L27)，例如[从历史重建轮次](../.reference/codex/codex-rs/core/src/thread_rollout_truncation.rs#L10)会用到其中的类型。代码复用与对外协议的耦合程度可以分别决定。

## 一次提问走过哪些代码

### 创建线程和启动轮次

1. **创建线程。** `thread/start` 的处理器准备配置和初始历史，调用 [ThreadManager::start_thread](../.reference/codex/codex-rs/app-server/src/request_processors/thread_processor.rs#L1789)。`core` [创建执行环境](../.reference/codex/codex-rs/core/src/thread_manager.rs#L3271)，将 [CodexThread 注册到运行线程表](../.reference/codex/codex-rs/core/src/thread_manager.rs#L3494)。`app-server` 再为请求连接[安装监听器](../.reference/codex/codex-rs/app-server/src/request_processors/thread_processor.rs#L1862)。运行线程和订阅线程是两步。
2. **安排请求顺序。** [协议声明](../.reference/codex/codex-rs/app-server-protocol/src/protocol/common.rs#L1198)将 `turn/start`、`turn/steer` 和 `turn/interrupt` 按线程 ID 排队。[队列键](../.reference/codex/codex-rs/app-server/src/request_serialization.rs#L71)不含连接 ID，同一线程上来自不同连接的这些请求也会[依次处理](../.reference/codex/codex-rs/app-server/src/message_processor.rs#L1169)。`turn/start` 在输入受理后即可返回，无需等模型生成完整回答。
3. **提交输入。** `app-server` [检查线程及参数](../.reference/codex/codex-rs/app-server/src/request_processors/turn_processor.rs#L655)，构造 `TurnInputRequest`。[CodexThread](../.reference/codex/codex-rs/core/src/codex_thread.rs#L953) 将输入交给内部队列，[提交端](../.reference/codex/codex-rs/core/src/session/mod.rs#L1391)等待一次受理结果，[运行时循环](../.reference/codex/codex-rs/core/src/session/handlers.rs#L819)调用 `turn_input::admit` 决定怎样处理。
4. **执行模型与工具。** `core` 的 [RegularTask](../.reference/codex/codex-rs/core/src/tasks/regular.rs#L140) 驱动 [run_turn](../.reference/codex/codex-rs/core/src/session/turn.rs#L234)。模型要求调用工具时，[输出处理器](../.reference/codex/codex-rs/core/src/stream_events_utils.rs#L356) 把调用交给 [ToolCallRuntime](../.reference/codex/codex-rs/core/src/tools/parallel.rs#L138)，工具结果可进入下一次模型请求。整个过程属于同一轮。
5. **向客户端展示进展。** `core` [发出事件](../.reference/codex/codex-rs/core/src/session/mod.rs#L3334)。`app-server` 的[线程监听器](../.reference/codex/codex-rs/app-server/src/request_processors/thread_lifecycle.rs#L576)读取 `next_event()`，先更新本地轮次摘要，再找订阅连接，把内部事件转换成客户端通知。例如 [TurnStarted](../.reference/codex/codex-rs/app-server/src/bespoke_event_handling.rs#L166) 会转换为带 `InProgress` 状态的轮次。

### 为什么调用 turn/start 也可能追加到旧轮次

[请求处理器](../.reference/codex/codex-rs/app-server/src/request_processors/turn_processor.rs#L810) 调用的是 `start_or_steer_turn`。对于可以追加的用户输入，[运行时先尝试追加](../.reference/codex/codex-rs/core/src/session/turn_input.rs#L557)，没有活动轮次时才尝试启动。两种成功结果都能构成 [TurnStartResponse](../.reference/codex/codex-rs/app-server/src/request_processors/turn_processor.rs#L881)。[并发输入测试](../.reference/codex/codex-rs/core/tests/suite/turn_input_submission.rs#L1783)明确断言一个请求启动、另一个追加，两者拿到同一个轮次 ID。

| 想表达的意图 | core 已有入口 | 对 WideHarness 的意义 |
| --- | --- | --- |
| 启动或追加都可以 | [start_or_steer_turn](../.reference/codex/codex-rs/core/src/codex_thread.rs#L706) | 适合允许自动追加的交互 |
| 只在空闲时启动 | [start_turn_if_idle](../.reference/codex/codex-rs/core/src/codex_thread.rs#L718) | 更接近 `turns.start`，另需核对预期线程头和重试回执 |
| 只向用户看到的那一轮追加 | [steer_turn](../.reference/codex/codex-rs/core/src/codex_thread.rs#L904) | `turn/steer` [传入 expected_turn_id](../.reference/codex/codex-rs/app-server/src/request_processors/turn_processor.rs#L1344)，避免输入落到下一轮 |

中断也分两步。对带目标轮次的普通请求，`app-server` [核对当前轮次并登记待回复请求](../.reference/codex/codex-rs/app-server/src/request_processors/turn_processor.rs#L1763)，需要中断时才提交 `Op::Interrupt`。`core` [接收操作](../.reference/codex/codex-rs/core/src/session/handlers.rs#L852)并[中断实际任务](../.reference/codex/codex-rs/core/src/session/handlers.rs#L163)。请求已受理、执行已停止、客户端收到终态可以发生在不同时间。

## 工具审批为什么有两处等待

以需要用户决定的命令执行审批为例。工具需要一个决定才能继续，客户端需要一个请求 ID 才能把答复送回来。两层分别管理这两个等待关系。

| 阶段 | 负责方 | 实际操作 |
| --- | --- | --- |
| 工具请求审批 | `core` | 在[当前轮次](../.reference/codex/codex-rs/core/src/state/turn.rs#L135)保存审批对象和一次性答复通道。用审批 ID 登记后，[发出 ExecApprovalRequest 并等待答复](../.reference/codex/codex-rs/core/src/session/mod.rs#L3758) |
| 向客户端发问 | `app-server` | 把事件转换成 [CommandExecutionRequestApproval](../.reference/codex/codex-rs/app-server/src/bespoke_event_handling.rs#L780)，用对外的请求 ID [保存回调和接收者信息](../.reference/codex/codex-rs/app-server/src/outgoing_message.rs#L568) |
| 接收答复 | `app-server` | [检查连接资格并取走回调](../.reference/codex/codex-rs/app-server/src/outgoing_message.rs#L809)，将答复转换为带审批 ID 和轮次 ID 的 [Op::ExecApproval](../.reference/codex/codex-rs/app-server/src/bespoke_event_handling.rs#L2106) |
| 继续或终止工具 | `core` | [取出仍在等待的审批并校验决定](../.reference/codex/codex-rs/core/src/session/handlers.rs#L281)。原轮次有相应的等待者，工具才有机会继续 |

连接资格按请求种类处理。[HumanCommand](../.reference/codex/codex-rs/app-server/src/outgoing_message.rs#L1204) 会检查人工审批资格和接收者集合。专属用户验证请求只允许指定连接回答，[查询重放列表](../.reference/codex/codex-rs/app-server/src/outgoing_message.rs#L840)时也会排除这类请求。能看见线程不代表能回答其中每个请求。

原运行时仍在时，重新加入线程可以找回尚未完成的请求。[审批重放测试](../.reference/codex/codex-rs/app-server/tests/suite/v2/thread_resume.rs#L6381)在同一个客户端调用 `thread/resume`，核对重发的请求与原请求相同。这个测试没有覆盖进程重启后另一台设备接手审批的场景。后者还需要能从持久记录中定位待办、还原审阅版本、确认任务是否仍可执行。

## 谁保存历史，谁负责恢复

**两层共用存储接口，各自有读写路径。** `core` 在[发布需要保存的事件](../.reference/codex/codex-rs/core/src/session/mod.rs#L3281)之前尝试追加历史，通过 [LiveThread](../.reference/codex/codex-rs/core/src/session/mod.rs#L6018) 交给存储层。对本地分页历史，[写入器](../.reference/codex/codex-rs/thread-store/src/local/live_writer.rs#L532)按保留策略筛选条目，写入 [JSONL 记录](../.reference/codex/codex-rs/rollout/src/recorder.rs#L1)。此路径中的 SQLite 历史视图可以重建。`app-server` 的 [thread/read](../.reference/codex/codex-rs/app-server/src/request_processors/thread_processor.rs#L3405) 会组合存储记录和可用的运行状态。它还会写入数据。例如显式追加输入不会产生新一轮的开始事件，`app-server` 在有状态库时会[单独更新线程列表的最近活动时间](../.reference/codex/codex-rs/app-server/src/request_processors/turn_processor.rs#L1446)。

**历史写入与通知的关系。** 在上述事件发布路径中，追加失败时，[写入函数](../.reference/codex/codex-rs/core/src/session/mod.rs#L6018)可以返回 `false`，调用者没有检查这个返回值就继续[后续投递](../.reference/codex/codex-rs/core/src/session/mod.rs#L3305)。因此，看到客户端通知不足以证明对应记录已成功落盘。WideHarness 的可靠更新需要自行保证提交成功后才对外发布。

**两种队列解决不同问题。** [请求排序队列](../.reference/codex/codex-rs/app-server/src/request_serialization.rs#L25)控制 RPC 的处理顺序。可选的 [QueueStore](../.reference/codex/codex-rs/thread-store/src/queue_store.rs#L13) 保存按线程排列的用户输入，[队列扩展](../.reference/codex/codex-rs/ext/queue/src/service.rs#L492)可以等线程空闲再启动。两者都没有表达 WideHarness 的 `job` 所需的「这个外部操作可能已经发出」这一事实。

### 断线、卸载和进程重启

| 情况 | 本地实现做了什么 |
| --- | --- |
| 客户端断开 | [卸载判断](../.reference/codex/codex-rs/app-server/src/request_processors/thread_lifecycle.rs#L75)同时看活动状态、订阅归属和延时。活动中的线程在这条路径上不会因订阅消失立即卸载。直接通过 `command/exec` 启动的连接级进程另有[断开清理](../.reference/codex/codex-rs/app-server/src/command_exec.rs#L394) |
| 原线程仍在运行 | `thread/resume` 先[尝试接回已有线程](../.reference/codex/codex-rs/app-server/src/request_processors/thread_processor.rs#L4227)。监听器[发送恢复响应](../.reference/codex/codex-rs/app-server/src/request_processors/thread_lifecycle.rs#L1374)，补发进行中的内容，尝试重放仍在内存中的请求。[项目说明](../.reference/codex/codex-rs/app-server/README.md#L57)明确了重放的限制 |
| 线程已经卸载 | `app-server` 准备历史和配置，[用初始历史重新启动线程](../.reference/codex/codex-rs/app-server/src/request_processors/thread_processor.rs#L4640)，由 `core` 建立新的运行环境 |
| 守护进程保存了重启快照 | `app-server` [选择已持久化的根线程](../.reference/codex/codex-rs/app-server/src/request_processors/daemon_snapshot.rs#L15)。重启后核对最新轮次、结束记录、执行环境和权限，条件符合才[记录旧轮次中断并尝试启动新的续跑轮次](../.reference/codex/codex-rs/app-server/src/request_processors/daemon_continuation.rs#L87)。这依赖可用的交接记录 |
| 宿主主动暂停并保留原轮次 ID | `core` 另有 [suspend_turn_and_shutdown](../.reference/codex/codex-rs/core/src/codex_thread.rs#L856) 和 [recover_turn_if_idle](../.reference/codex/codex-rs/core/src/codex_thread.rs#L803)。接口注释说明后代轮次不会自动恢复，审批等等待者可能丢失。这和守护进程使用的 [continue_turn_if_idle](../.reference/codex/codex-rs/core/src/codex_thread.rs#L784) 是不同路径 |

## 子 Agent 由谁创建，进度由谁转发

以本地创建子 Agent 为例，`core` [准备父子关系并创建子线程](../.reference/codex/codex-rs/core/src/agent/control/spawn.rs#L918)，线程管理器提供[新线程通知](../.reference/codex/codex-rs/core/src/thread_manager.rs#L1431)。`app-server` [收到线程 ID 后尝试安装监听器](../.reference/codex/codex-rs/app-server/src/lib.rs#L1309)。对符合条件的持久化 V2 子线程，[监听器](../.reference/codex/codex-rs/app-server/src/request_processors/thread_lifecycle.rs#L381)会查找祖先，[订阅管理器](../.reference/codex/codex-rs/app-server/src/thread_state.rs#L1005)根据连接已打开的祖先决定继承关系。即使父子线程的监听器安装顺序相反，执行层也已经掌握父子关系。

订阅继承解决了哪些连接可以跟踪子 Agent 的问题。这条通知路径没有提供整棵树的连续提交位置。WideHarness 若要求离线后发现所有待办，还要保留整树活动索引和树级补差。

## 对 WideHarness 的建议

[独立运行样例](../.reference/codex/codex-rs/thread-manager-sample/src/main.rs#L443)证明宿主可以直接驱动 `core`。若要让内嵌、IPC 和远程端共享同样的审批、重试和恢复规则，建议三种入口均经过同一个业务处理器。直接驱动执行器很适合测试模型和工具。

对照[持久化的三种方案](server.md#持久化的三种方案)，Codex 展示了两层共用存储实例的做法。方案 C 还要求一次业务写入共用**同一笔事务**。可以用第 46 次提交检查这个区别。

1. `server` 核对调用者和原回执，`core` 判断审批版本、轮次和其他前提是否仍然有效。
2. 由一个命令处理器统一提交审批、步骤、必要的待执行工作、树更新、受影响的目录更新和回执。任一步失败，整笔回滚。
3. 提交之后才唤醒执行器并发送通知。即使进程在唤醒前退出，工作仍可找回。若工具可能已经调用，先按执行 ID 核对，详见[工作执行与重启](server.md#工作执行与重启)。

这三步是 WideHarness 可以验证的设计选择。Codex 的线程监听器适合借鉴来分发已经发生的变化，审批决定和待执行工作的持久化仍由命令处理器完成。
