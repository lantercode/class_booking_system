# Agent 工程主线架构设计

> 版本：v1.0  
> 日期：2026-12-04  
> 状态：设计稿，**部分不采纳**（见下方说明）  
> 前置：[能力审计](../../ai-agent-engineering-practice/08-capability-audit.md)

> ⚠️ **不采纳说明（2026-12，对应审计 K-8 / 决策 D-10）**
>
> 本文第 214-338 行提出的「Multi-Agent 编排、顶层 `agent/` 目录、统一 `/agent/chat`」方案**不予采纳**。
> 当前实现维持 `app/ai/` 单入口（HTTP 出口仍为 `POST /api/v1/ai/chat`），
> 多 Agent 编排与目录重构不在当前路线图内；阅读本文架构建议时请以 D-10 与
> `docs/ai-workflow/project-audit/06-decision-record.md` 为准。
> 其余章节（边界、测试先行、渐进演进）仍然有效。

---

## 1. 设计原则

1. **业务系统不动**：`modules/booking`、`modules/membership`、`modules/schedule` 等现有业务模块保持原样，Agent 通过 Service 层调用，不侵入业务逻辑。
2. **Agent 工程独立**：AI 相关代码从 `app/ai/` 升级为独立的工程主线，有清晰的模块边界和接口契约。
3. **渐进式演进**：每个子系统可以独立开发、测试、部署，不阻塞其他模块。
4. **测试先行**：每个模块的完成标准是「代码 + 测试通过」，不是「文件存在」。

---

## 2. 总体架构

```
┌─────────────────────────────────────────────────────────────────┐
│                        前端（4 端）                              │
│  admin-web / student-web / teacher-web / miniapp                │
│  唯一入口：POST /api/v1/agent/chat                               │
└─────────────────────────┬───────────────────────────────────────┘
                          │
┌─────────────────────────▼───────────────────────────────────────┐
│                    Agent Runtime                                 │
│  对话编排 / 任务调度 / 状态机 / 生命周期                          │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐           │
│  │ Session  │ │ Task     │ │ Agent    │ │ Stream   │           │
│  │ Manager  │ │ Manager  │ │ Registry │ │ Handler  │           │
│  └──────────┘ └──────────┘ └──────────┘ └──────────┘           │
└──────┬──────────────┬──────────────┬──────────────┬────────────┘
       │              │              │              │
┌──────▼──────┐ ┌─────▼──────┐ ┌─────▼──────┐ ┌─────▼──────┐
│  Harness     │ │  Context   │ │  Multi     │ │  Security  │
│  (执行框架)   │ │  Engineering│ │  Agent     │ │  (安全治理) │
│             │ │            │ │            │ │            │
│ Tool 注册   │ │ 记忆管理   │ │ Agent 协作 │ │ 认证鉴权   │
│ Tool 执行   │ │ RAG 检索   │ │ 任务分配   │ │ 权限治理   │
│ 状态追踪    │ │ 上下文压缩 │ │ 结果聚合   │ │ 审计日志   │
│ 超时重试    │ │ 注入防护   │ │ 冲突仲裁   │ │ 脱敏过滤   │
└──────┬──────┘ └─────┬──────┘ └─────┬──────┘ └─────┬──────┘
       │              │              │              │
       └──────────────┴──────┬───────┴──────────────┘
                            │
┌───────────────────────────▼───────────────────────────────────┐
│                    业务 Service 层（不动）                      │
│  BookingService / MembershipCardService / ScheduleService ...  │
└───────────────────────────┬───────────────────────────────────┘
                            │
┌───────────────────────────▼───────────────────────────────────┐
│              Repository → PostgreSQL / Redis                   │
└───────────────────────────────────────────────────────────────┘
```

---

## 3. 子系统设计

### 3.1 Agent Runtime（运行时）

**职责**：对话编排、任务调度、状态机管理、Agent 生命周期。

**模块划分**：

| 模块 | 文件 | 职责 | 现有基础 |
|---|---|---|---|
| Runtime 核心 | `agent/runtime/` | 对话入口、意图路由、LLM/规则分流 | `ai/agent/runtime.py` |
| Session 管理 | `agent/runtime/session.py` | 会话创建、恢复、销毁、持久化 | `ai/agent/session.py` |
| Task 管理 | `agent/runtime/task.py` | Agent 任务的创建、调度、状态机 | 新建（参考 `modules/task/`） |
| Agent 注册 | `agent/runtime/registry.py` | Agent 类型注册、实例化、配置 | 新建 |
| Stream 处理 | `agent/runtime/stream.py` | SSE 流式响应、工具执行状态推送 | 新建 |

**关键接口**：

```python
class AgentRuntime:
    async def chat(self, input: ChatInput) -> ChatOutput: ...
    async def stream(self, input: ChatInput) -> AsyncIterator[ChatEvent]: ...
    async def get_task(self, task_id: str) -> TaskStatus: ...
    async def cancel_task(self, task_id: str) -> bool: ...
```

**Agent Task 状态机**：

```
PENDING ──(claim)──→ RUNNING ──(success)──→ DONE
                        │
                        ├──(失败, retry)──→ FAILED ──(下次 claim)──→ RUNNING
                        ├──(失败, max)────→ DEAD
                        ├──(用户取消)─────→ CANCELLED
                        └──(超时)─────────→ TIMEOUT
```

**与现有 JobQueue 的关系**：
- 现有 `modules/task/` 处理业务定时任务（卡过期、通知），**不动**。
- Agent Task 是新的任务类型，处理对话级别的异步操作（如长时间查询、多步工具链）。
- 两者可以共享 `job_queue` 表，通过 `type` 字段区分。

---

### 3.2 Harness（执行框架）

**职责**：Tool 注册、执行、状态追踪、超时重试。

**模块划分**：

| 模块 | 文件 | 职责 | 现有基础 |
|---|---|---|---|
| Tool 注册 | `agent/harness/registry.py` | Tool 定义、Schema、版本管理 | `ai/mcp_server.py` TOOL_SPECS |
| Tool 执行 | `agent/harness/executor.py` | 四关校验、执行、错误封套 | `ai/mcp_server.py` execute_tool |
| 状态追踪 | `agent/harness/tracker.py` | Tool 执行记录、耗时、结果 | 新建 |
| 超时重试 | `agent/harness/retry.py` | 指数退避、可重试异常分类 | `ai/agent/loop.py` _should_retry |
| 执行记录 | `agent/harness/recorder.py` | Tool 执行持久化（PG） | 新建 |

**关键接口**：

```python
class ToolExecutor:
    async def execute(self, tool_name: str, args: dict, ctx: ToolContext) -> ToolOutcome: ...
    async def get_execution(self, execution_id: str) -> ToolExecution: ...

class ToolTracker:
    async def start(self, tool_name: str, args: dict) -> str: ...  # 返回 execution_id
    async def finish(self, execution_id: str, outcome: ToolOutcome): ...
    async def get_history(self, session_id: str) -> list[ToolExecution]: ...
```

**Tool 执行记录表**：

```sql
CREATE TABLE tool_executions (
    id BIGSERIAL PRIMARY KEY,
    execution_id UUID NOT NULL UNIQUE,
    session_id VARCHAR(64) NOT NULL,
    tool_name VARCHAR(50) NOT NULL,
    arguments JSONB NOT NULL,
    status VARCHAR(12) NOT NULL,  -- running/success/failed/timeout
    result TEXT,
    error_type VARCHAR(50),
    latency_ms INTEGER,
    tenant_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT now()
);
```

**重试策略**：

```python
RETRY_POLICY = {
    "readonly": {
        "max_retries": 2,
        "backoff_base": 1.0,  # 1s, 2s, 4s
        "retryable": ["TimeoutError", "ConnectError", "ServiceUnavailable"],
    },
    "write": {
        "max_retries": 0,  # 写操作不自动重试
    },
}
```

---

### 3.3 Context Engineering（上下文工程）

**职责**：记忆管理、RAG 检索、上下文压缩、注入防护。

**模块划分**：

| 模块 | 文件 | 职责 | 现有基础 |
|---|---|---|---|
| 记忆管理 | `agent/context/memory.py` | 短期记忆（Redis）+ 长期记忆（PG） | `ai/agent/session.py` |
| RAG 检索 | `agent/context/retriever.py` | 向量检索、重排、引用 | `ai/rag/retriever.py`（重写） |
| 向量化 | `agent/context/embedder.py` | 文本向量化、批量处理 | `ai/rag/embedder.py`（重写） |
| 上下文压缩 | `agent/context/compressor.py` | 历史摘要、关键信息提取 | 新建 |
| 注入防护 | `agent/context/guard.py` | Prompt Injection 检测、内容过滤 | `ai/agent/prompts.py`（扩展） |

**记忆分层**：

```
L1 短期记忆（Redis）
  - 对话历史（最近 20 条）
  - 中间状态（多轮对话）
  - TTL：1 小时

L2 工作记忆（Redis）
  - 当前任务上下文
  - 工具执行结果缓存
  - TTL：24 小时

L3 长期记忆（PostgreSQL）
  - 用户偏好
  - 历史行为摘要
  - 知识库（FAQ、课程介绍）
  - 不过期
```

**RAG 流程**：

```
用户输入 → Embedder.embed() → 向量检索（Top-K）
  → 重排（相关性 + 时效性）→ 注入 system message
  → LLM 生成 → 引用标注
```

**与现有 RAG 的关系**：现有 `ai/rag/` 是 stub，全部重写。

---

### 3.4 Multi-Agent（多 Agent 协作）

**职责**：Agent 协作、任务分配、结果聚合、冲突仲裁。

**模块划分**：

| 模块 | 文件 | 职责 | 现有基础 |
|---|---|---|---|
| Agent 定义 | `agent/multi/agent.py` | Agent 类型、能力、配置 | 新建 |
| 任务分配 | `agent/multi/dispatcher.py` | 按能力/负载分配任务 | 新建 |
| 结果聚合 | `agent/multi/aggregator.py` | 多 Agent 结果合并、去重 | 新建 |
| 冲突仲裁 | `agent/multi/arbitrator.py` | 冲突检测、优先级仲裁 | 新建 |

**Agent 类型**：

```python
AGENT_TYPES = {
    "booking_assistant": {
        "tools": ["query_schedules", "create_booking", "cancel_booking"],
        "description": "预约助手",
    },
    "course_advisor": {
        "tools": ["query_courses", "query_schedules"],
        "description": "课程顾问",
    },
    "member_service": {
        "tools": ["get_my_balance", "get_my_bookings", "query_expiring_cards"],
        "description": "会员服务",
    },
}
```

**协作模式**：

```
用户输入 → Dispatcher 分析意图
  ├── 单 Agent 可处理 → 直接分配
  └── 多 Agent 协作 → 并行执行 → Aggregator 合并 → Arbitrator 仲裁
```

**当前阶段**：Multi-Agent 是远期目标，Phase 1 只实现单 Agent + 多工具。

---

### 3.5 Security（安全治理）

**职责**：认证鉴权、权限治理、审计日志、脱敏过滤。

**模块划分**：

| 模块 | 文件 | 职责 | 现有基础 |
|---|---|---|---|
| 认证 | `agent/security/auth.py` | JWT 验证、身份注入 | `core/auth/`（复用） |
| 权限 | `agent/security/permission.py` | RBAC + Tool 角色检查 | `core/rbac/`（复用） |
| 审计 | `agent/security/audit.py` | 操作日志、合规追踪 | `modules/notification/service.py` |
| 脱敏 | `agent/security/sanitizer.py` | PII 检测、敏感信息脱敏 | `ai/mcp_server.py` _INTERNAL_PATTERN |
| 注入防护 | `agent/security/injection.py` | SQL/Prompt 注入检测 | 新建 |

**安全链路**：

```
请求 → JWT 验证 → 身份注入 → RBAC 检查 → Tool 四关校验
  → 参数脱敏 → 执行 → 结果脱敏 → 审计日志 → 返回
```

**与现有安全的关系**：完全复用现有 RBAC + JWT，不新建权限体系。

---

## 4. 目录结构

```
apps/api/src/app/
├── modules/                    # 业务模块（不动）
│   ├── booking/
│   ├── membership/
│   ├── schedule/
│   └── ...
├── agent/                      # Agent 工程主线（新）
│   ├── __init__.py
│   ├── runtime/                # Agent Runtime
│   │   ├── __init__.py
│   │   ├── runtime.py          # 对话入口
│   │   ├── session.py          # 会话管理
│   │   ├── task.py             # Agent 任务调度
│   │   ├── registry.py         # Agent 注册
│   │   └── stream.py           # 流式处理
│   ├── harness/                # 执行框架
│   │   ├── __init__.py
│   │   ├── registry.py         # Tool 注册
│   │   ├── executor.py         # Tool 执行
│   │   ├── tracker.py          # 状态追踪
│   │   ├── retry.py            # 超时重试
│   │   └── recorder.py         # 执行记录
│   ├── context/                # 上下文工程
│   │   ├── __init__.py
│   │   ├── memory.py           # 记忆管理
│   │   ├── retriever.py        # RAG 检索
│   │   ├── embedder.py         # 向量化
│   │   ├── compressor.py       # 上下文压缩
│   │   └── guard.py            # 注入防护
│   ├── multi/                  # 多 Agent（远期）
│   │   ├── __init__.py
│   │   ├── agent.py            # Agent 定义
│   │   ├── dispatcher.py       # 任务分配
│   │   ├── aggregator.py       # 结果聚合
│   │   └── arbitrator.py       # 冲突仲裁
│   └── security/               # 安全治理
│       ├── __init__.py
│       ├── auth.py             # 认证
│       ├── permission.py       # 权限
│       ├── audit.py            # 审计
│       ├── sanitizer.py        # 脱敏
│       └── injection.py        # 注入防护
├── ai/                         # 旧 AI 模块（逐步迁移到 agent/）
│   └── ...
└── core/                       # 核心基础设施（不动）
    ├── auth/
    ├── rbac/
    ├── database.py
    └── ...
```

---

## 5. 迁移路径

### Phase 1：Harness 升级（Day07-Day08）

1. 将 `ai/mcp_server.py` 的 Tool 注册/执行迁移到 `agent/harness/`
2. 新增 Tool 执行记录持久化（`tool_executions` 表）
3. 新增指数退避重试策略
4. 保持 `/api/v1/ai/chat` 接口不变，内部走新 Harness

### Phase 2：Context Engineering（Day09-Day10）

1. 重写 `ai/rag/` 为 `agent/context/`
2. 接入真实向量库（Milvus 或 pgvector）
3. 实现上下文压缩（历史摘要）
4. 实现记忆分层（L1/L2/L3）

### Phase 3：Agent Runtime 升级（Day11-Day12）

1. 将 `ai/agent/runtime.py` 迁移到 `agent/runtime/`
2. 新增 Agent Task 状态机
3. 新增 SSE 流式响应
4. 实现 Outbox Pattern（事件投递）

### Phase 4：Multi-Agent（远期）

1. 实现 Agent 类型定义
2. 实现任务分配与结果聚合
3. 实现冲突仲裁

---

## 6. 接口契约

### 6.1 对话接口（不变）

```
POST /api/v1/agent/chat
{
    "message": "帮我预约明天的瑜伽课",
    "session_id": "default"
}
```

### 6.2 流式接口（新增）

```
POST /api/v1/agent/stream
{
    "message": "帮我预约明天的瑜伽课",
    "session_id": "default"
}

# SSE 响应
event: tool_start
data: {"tool": "query_schedules", "args": {"date": "2026-12-05"}}

event: tool_end
data: {"tool": "query_schedules", "status": "success", "latency_ms": 150}

event: message
data: {"content": "找到以下排期..."}

event: done
data: {"status": "success"}
```

### 6.3 任务接口（新增）

```
GET /api/v1/agent/tasks/{task_id}
{
    "task_id": "abc123",
    "status": "running",
    "progress": 60,
    "steps": [
        {"tool": "query_schedules", "status": "success"},
        {"tool": "create_booking", "status": "running"}
    ]
}
```

---

## 7. 与现有系统的关系

| 现有模块 | 关系 | 说明 |
|---|---|---|
| `modules/booking` | **不动** | Agent 通过 BookingService 调用 |
| `modules/membership` | **不动** | Agent 通过 MembershipCardService 调用 |
| `modules/task` | **不动** | 业务定时任务继续运行，Agent Task 是新增类型 |
| `core/rbac` | **复用** | Agent 权限检查复用现有 RBAC |
| `core/auth` | **复用** | Agent 认证复用现有 JWT |
| `ai/` | **迁移** | 逐步迁移到 `agent/`，保持接口兼容 |
| `ai/rag/` | **重写** | 从 stub 重写为真实实现 |

---

## 8. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| 迁移过程中接口不兼容 | 前端无法使用 | 保持 `/api/v1/ai/chat` 接口不变，内部切换实现 |
| 新旧代码并存 | 维护成本高 | 每个 Phase 完成后删除旧代码 |
| 测试覆盖不足 | 迁移引入 bug | 每个模块必须有测试，测试通过才算完成 |
| 性能下降 | 新增持久化/追踪增加延迟 | 异步写入、批量处理、缓存 |
