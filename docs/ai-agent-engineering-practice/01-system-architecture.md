# 系统架构：16 个模块与真实代码映射

> 标注规则：**【已实现】** 有代码证据；**【部分】** 有代码但能力不完整；**【目标】** 项目未实现，仅作为训练目标设计。
> 本图区分「当前真实架构」与「规划架构」，不把规划画成现状。

## 1. 整体架构图（实线=已实现，虚线=规划）

```mermaid
flowchart TD
    U[用户 / 小程序 / Web] -->|HTTP /api/v1/*| API[FastAPI API Layer<br/>认证 / 租户 / RBAC]
    API -->|/ai/chat| AR[AgentRuntime<br/>ai/agent/runtime.py]
    API -->|/ai/actions/confirm| TE
    AR --> SESS[(Redis Session<br/>ai:session / ai:state / ai:lock)]
    AR --> INTENT[意图识别<br/>规则 / LLM]
    INTENT --> LLM[LLM 调用<br/>ai/llm/ark.py]
    LLM -->|tool_calls| LOOP[AgentLoop<br/>ai/agent/loop.py]
    LOOP --> TE[Tool Executor<br/>ai/mcp_server.py 四关校验]
    TE --> SVC[业务 Service 层<br/>booking / membership / schedule]
    API --> SVC
    SVC --> REPO[Repository 层<br/>TenantAwareRepository]
    REPO --> PG[(PostgreSQL)]
    SVC -->|同事务写入| IDEM[(idempotency_keys)]
    SVC -->|副作用任务| JQ[(job_queue)]
    JQ --> WK[JobWorker<br/>modules/task/worker.py]
    WK --> H[HANDLERS<br/>通知/状态回写]
    H --> SVC
    SVC --> BUS[NotifyBus<br/>Redis Pub/Sub 信号]
    SVC -.目标设计.-> OB[(Outbox Event)]
    OB -.未实现.-> DISP[Dispatcher]
    DISP -.未实现.-> CON[Consumer]
    CON -.未实现.-> PE[(processed_events)]
    AR -.目标设计.-> AT[(Agent Task 状态)]
    TE -.目标设计.-> TX[(tool_execution 记录)]
```

## 2. 模块逐项说明

| # | 模块 | 是什么 / 为什么需要 | 谁调用它 | 它调用谁 | 输入 → 输出 | 保存什么数据 | 异常怎么办 |
|---|---|---|---|---|---|---|---|
| 1 | 用户请求入口 | 小程序/Web 发起自然语言或业务请求 | 用户 | API Layer | 消息 / 业务参数 → HTTP 响应 | 不存 | 前端提示；401 走刷新重放 |
| 2 | FastAPI API Layer | 唯一数据出入口，做认证、租户、RBAC、DTO 校验 | 前端、Agent 工具 | Service | HTTP 请求 → 统一信封 | 不存（无状态） | 统一异常体系返回信封，不回传堆栈 |
| 3 | Agent Runtime | 组织一次对话：取会话、选链路、调 LLM、写回消息 | `modules/ai/router.py` | Session、AgentLoop、LLM | 用户消息 + 可信身份 → 回复 | 不直接存；委托 Redis | Redis 失败降级为空历史（`session.py:64-70`） |
| 4 | Agent Session | 多轮上下文与中间状态 | Runtime | Redis | session_id → history/state | `ai:session:{user}:{sid}` TTL 3600s；`ai:state` TTL 600s；`ai:lock` 并发锁 | 读写异常仅记日志，返回空/None，不中断对话 |
| 5 | Tool Calling（模型侧） | 模型输出结构化工具调用 | LLM | AgentLoop | messages → tool_calls | 不存 | 参数非法 → 返回工具错误文本 |
| 6 | Tool Executor | 工具注册、四关校验、调用 Service | AgentLoop、确认接口 | Service | 工具名+参数+可信身份 → 结构化结果 | 不存（**【目标】** tool_execution） | 捕获业务异常转友好文本；写工具需确认令牌 |
| 7 | 业务 Service | 全部业务规则与事务边界 | API、Tool Executor、Worker Handler | Repository、其他 Service | DTO → 业务结果 | 业务表 | 抛 BusinessException；事务回滚 |
| 8 | PostgreSQL | 业务事实与一致性来源 | Repository | — | SQL → 行 | bookings、membership、job_queue、idempotency_keys 等 | 连接异常上抛；事务回滚 |
| 9 | Redis | 短期会话、缓存、锁、信号 | Session、RBAC、NotifyBus、限流 | — | key → value | AI 会话/状态/锁、权限缓存、token 黑名单、Pub/Sub 频道 | 读失败降级；**不作为业务事实源** |
| 10 | Task Manager（入队） | 把副作用变成可重试任务 | Service（booking/schedule/membership） | job_queue | 类型+payload+幂等键 → job 行 | job_queue | 唯一键冲突忽略重复投递 |
| 11 | Worker（任务执行） | 后台消费 job_queue | `main.py` lifespan 启动 | Repository、HANDLERS | 批次 claim → 执行 → 回写 | job_queue 状态/attempts/locked_by | 单任务异常标 failed/dead；单 tick 异常隔离 |
| 12 | Outbox | **【目标】** 与业务同事务落事件 | Service | — | 业务变更 → 事件行 | outbox 表（不存在） | 未实现 |
| 13 | Event Publisher / Dispatcher | **【目标】** 从 Outbox 投递事件 | 后台循环 | MQ/Consumer | 事件行 → 投递 | 投递状态（不存在） | 未实现 |
| 14 | Consumer | **【目标】** 消费事件并幂等处理 | Dispatcher | Service | event → 业务更新 | processed_events（不存在） | 未实现 |
| 15 | processed_events | **【目标】** 消费去重表 | Consumer | — | event_id → 已处理标记 | 不存在 | 未实现 |
| 16 | 结果返回 | 把业务结果转成用户可读回复 | Runtime / API | 用户 | 业务结果 → 自然语言/JSON | 不存 | 明确成功/失败/处理中，不把未知报成功 |

## 3. 关键模块补充说明

### 3.1 Agent Runtime 与 AgentLoop（【已实现】）
- Runtime 负责会话与链路选择；Loop 负责工具循环、轮次上限、总预算。
- 硬约束：`MAX_TOTAL_TOOL_CALLS=5`、`AI_LLM_MAX_TOOL_LOOPS=4`、`AI_LLM_TOTAL_BUDGET_MS=15000`、单次调用 `AI_LLM_TIMEOUT_MS=6000`（`ai/agent/loop.py:35`、`core/config.py:65-78`）。
- 现状：只有「只读工具」默认可见；写工具需要 `AI_LLM_READONLY_ONLY=False` 且 `AI_LLM_WRITE_TOOLS=True`，并走 `/ai/actions/confirm`。

### 3.2 Tool Executor（【已实现】+【部分】）
- 已实现：工具注册、按角色过滤、四关校验（认证/授权/租户/入参）、写操作确认令牌（`ai/mcp_server.py`，行号待 Day08 亲手复核）。
- 缺失：没有一次工具调用的持久化执行记录，失败/超时/结果未知无法事后审计与重放。

### 3.3 任务队列与 Worker（【已实现】）
- `job_queue` 只承载「副作用」（通知、状态回写等），不承担业务状态正确性；业务正确性由数据库约束与派生状态保证（`task/models.py:25-31`）。
- 认领：`FOR UPDATE SKIP LOCKED` + `UPDATE ... RETURNING`（`task/repository.py:183-205`）。
- 租约：`locked_at + lease <= now()` 可被重新认领（`repository.py:157`，默认 120s）；**无独立心跳**，续租靠重新 claim。
- 重试：失败即 `failed`，下一 tick 立刻可再 claim；`attempts>=max` 转 `dead`。**无指数退避**。

### 3.4 通知总线（【部分】）
- `publish_change` 走 Redis `PUBLISH notify:events`，失败降级进程内广播；订阅端 `start_listener` 分发（`notify/bus.py:132-202`）。
- 设计取舍：只推「变更信号」，不推业务数据；客户端收到后重查 PostgreSQL。因此消息丢失不会造成业务错误，只会延迟刷新。
- 这**不是** Outbox：没有持久化、没有 ACK、没有重投。

## 4. PostgreSQL 与 Redis 职责对比

```mermaid
flowchart LR
    subgraph PG[PostgreSQL：事实与一致性]
        B[bookings 预约]
        I[idempotency_keys 幂等]
        J[job_queue 任务]
        M[membership 卡/扣次流水]
        AT[(Agent Task 目标)]
        OB[(Outbox 目标)]
        PE[(processed_events 目标)]
    end
    subgraph RD[Redis：短期与协调]
        S[ai:session / ai:state / ai:lock]
        N[notify:events Pub/Sub]
        P[perms:{tenant}:{user} TTL 300s]
        BL[blacklist:jti]
    end
    SVC[业务 Service] --> PG
    SVC --> RD
    RD -.丢失影响.-> L1[会话丢失→重开对话<br/>信号丢失→刷新延迟<br/>缓存丢失→回源 DB]
    PG -.丢失影响.-> L2[业务事实丢失→不可接受]
```

| 维度 | PostgreSQL | Redis |
|---|---|---|
| 定位 | 业务事实源、事务边界、唯一约束 | 短期状态、缓存、协调、信号 |
| 本项目实际数据 | 预约、扣次、幂等键、任务队列 | AI 会话/状态/锁、权限缓存、Token 黑名单、变更信号 |
| 能否作为预约成功依据 | 能 | 不能 |
| 故障影响 | 业务不可用/数据风险 | 降级：重开对话、刷新延迟、回源 DB |
| 跨系统原子性 | 只管自己事务 | 不参与 PG 事务，需幂等/补偿 |

## 5. 架构边界（与项目规则一致）

- 前端只经 HTTP API；不直连 DB/Redis。
- Service 是业务规则唯一权威；Tool 只能调 Service，禁止直连 Repository/SQL/Redis 写业务。
- 租户身份来自可信上下文，不接受模型或请求体传入。
- 后台 Worker 处理租户数据前必须设置租户上下文（项目现有 handler 已按 tenant_id 传参，见 `task/worker.py:210`）。
