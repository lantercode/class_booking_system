# AI Agent 能力全面审计

> 审计日期：2026-12-04  
> 审计方式：只读代码审计 + 单元测试实际执行  
> 判定标准：有代码 + 有测试验证 = 已实现；有代码无测试 = 部分实现；无代码 = 未实现

---

## 1. Agent Runtime

**状态：已实现**

### 证据

| 文件 | 职责 | 测试覆盖 |
|---|---|---|
| `ai/agent/runtime.py` | 对话入口、意图路由、LLM/规则双链路、trace 记录 | ✅ `test_ai_llm_runtime.py` |
| `ai/agent/loop.py` | Function Calling 循环（max_loops + 预算 + 重试） | ✅ `test_ai_llm_loop.py` |
| `ai/agent/intent.py` | 关键词匹配意图识别（7 种意图） | ✅ 隐含在 runtime 测试中 |
| `ai/agent/prompts.py` | System Prompt 组装 + 历史裁剪 | ✅ `test_ai_llm_prompts.py` |

### 架构

```
用户输入 → AgentRuntime.chat()
  ├── 获取 Redis 分布式锁（SET NX EX + Lua 释放）
  ├── 读取中间状态（多轮对话恢复）
  ├── 分流：
  │   ├── LLM 启用 → AgentLoop.run()（Function Calling）
  │   └── 未启用 → IntentRecognizer → execute_tool → 格式化
  ├── 写入对话历史
  └── 释放锁 + 记录 trace
```

### 缺口

- **无 SSE 流式响应**：`/ai/chat` 是一次性 JSON 返回，不支持流式输出。
- **无工具执行 trace 返回给前端**：trace 只写日志，前端看不到工具调用过程。
- **无跨会话持久化**：对话历史存 Redis（TTL 1h），不落 PostgreSQL，重启后丢失。

---

## 2. 上下文管理

**状态：已实现**

### 证据

| 文件 | 职责 | 测试覆盖 |
|---|---|---|
| `ai/agent/session.py` | Redis 会话管理（user_id + session_id 双层隔离） | ✅ 隐含在 runtime 测试中 |
| `ai/agent/prompts.py` | 历史裁剪（条数 + 字符预算双限） | ✅ `test_ai_llm_prompts.py` |

### 已实现能力

- Redis Key 隔离：`ai:session:{user_id}:{session_id}`
- 对话历史自动截断（max_history=10，保留最近 20 条）
- 中间状态 TTL 10 分钟自动过期
- LLM 消息组装时按条数 + 字符预算裁剪历史

### 缺口

- **无上下文压缩/摘要**：历史超过阈值后直接丢弃旧消息，不做摘要。
- **无跨会话记忆**：每个 session 独立，不共享知识。

---

## 3. 记忆机制

**状态：未实现**

### 证据

| 文件 | 状态 |
|---|---|
| `ai/rag/retriever.py` | **Stub**：返回硬编码假数据，未被任何模块引用 |
| `ai/rag/embedder.py` | **Stub**：返回零向量，未被任何模块引用 |

### 缺口

- **无向量数据库**：Milvus/Pinecone 等未接入。
- **无 Embedding 调用**：Embedder 是空壳。
- **无知识库**：FAQ、课程介绍等静态知识没有向量化存储。
- **无长期记忆**：没有跨会话的用户偏好、历史行为记忆。
- **RAG 模块完全未被引用**：`from app.ai.rag` 在整个 src 中搜索不到。

---

## 4. MCP Server

**状态：已实现**

### 证据

| 文件 | 职责 | 测试覆盖 |
|---|---|---|
| `ai/mcp_server.py` | FastMCP stdio 服务，7 个 Tool 注册 | ✅ `test_ai_p1_tool_platform.py` |
| `ai/agent/tool_schema.py` | Tool Schema → OpenAI tools[] 投影 | ✅ `test_ai_llm_schema.py` |

### 已实现能力

- **7 个 Tool**：query_courses, query_schedules, get_my_bookings, get_my_balance, create_booking, cancel_booking, query_expiring_cards
- **四关校验**：Authentication → Authorization → Tenant Validation → Input Validation
- **统一错误封套**：ToolOutcome（success / business_error / system_error）
- **身份信任边界**：只接受 ToolContext（Runtime 注入），拒绝 LLM 传入的身份参数
- **stdio 独立运行**：`mcp.run(transport="stdio")`，不暴露网络端口

### 缺口

- **无 MCP 客户端**：没有前端/外部系统通过 MCP 协议调用 Tool 的实际场景。
- **无 Tool 执行记录持久化**：Tool 调用只写日志，不落库。
- **无 Tool 版本管理**：Tool 注册是静态的，不支持动态注册/版本切换。

---

## 5. Skill 管理

**状态：未实现**

### 证据

项目中没有任何 Skill 注册、加载、执行相关的代码。

### 缺口

- **无 Skill 注册表**：没有 Skill 定义、加载、执行框架。
- **无 Skill 生命周期**：没有 Skill 的安装、卸载、启用、禁用机制。
- **无 Skill 沙箱**：没有 Skill 执行的隔离环境。

---

## 6. 任务调度

**状态：已实现**

### 证据

| 文件 | 职责 | 测试覆盖 |
|---|---|---|
| `modules/task/models.py` | JobQueue 表（PENDING/RUNNING/DONE/FAILED/DEAD） | ✅ `test_task_queue.py`（17 passed） |
| `modules/task/worker.py` | 异步 Worker（FOR UPDATE SKIP LOCKED 多实例互斥） | ✅ 同上 |
| `modules/task/service.py` | TaskService + Handler 注册表 | ✅ 同上 |
| `modules/task/repository.py` | 认领、回写、租约回收 | ✅ 同上 |

### 已实现能力

- **PostgreSQL 任务队列**：job_queue 表，支持延迟执行（run_at）
- **多实例互斥**：FOR UPDATE SKIP LOCKED 认领
- **租约回收**：RUNNING 超时后可被其他 Worker 接管
- **重试机制**：attempts 计数 + max_attempts 上限 → DEAD
- **Handler 注册**：7 种任务类型（续费预警、卡激活、卡过期、卡解冻、卡作废、幂等键清理等）
- **优雅退出**：stop_event + asyncio.wait_for

### 缺口

- **无 Agent 任务调度**：JobQueue 处理的是业务定时任务（卡过期、通知），不是 Agent 对话任务。
- **无任务优先级**：所有任务按 run_at 排序，没有优先级队列。
- **无任务依赖**：不支持任务间的依赖关系（DAG）。
- **无任务取消**：任务一旦入队，无法手动取消。

---

## 7. 执行链路追踪

**状态：部分实现**

### 证据

| 文件 | 职责 | 测试覆盖 |
|---|---|---|
| `ai/agent/runtime.py` | trace dict → JSON 日志 | ✅ `test_ai_trace_stats.py` |
| `modules/ai/router.py` | 请求级 latency_ms | ✅ 隐含 |

### 已实现能力

- **请求级 trace**：每次 `/ai/chat` 调用记录 session_id、intent、tools、step_ms、latency_ms、status、error
- **LLM 分支 trace**：mode（rule/llm/llm_fallback）、llm_calls、fallback_reason
- **日志脱敏**：不记录消息正文，只记录长度；system prompt 只记录指纹

### 缺口

- **无分布式追踪**：没有 OpenTelemetry / Jaeger / Zipkin 集成。
- **无 trace 持久化**：trace 只写日志，不落库，无法查询历史 trace。
- **无前端 trace 展示**：前端看不到工具调用链路、耗时分布。
- **无 trace 关联**：没有 request_id / trace_id 贯穿全链路（API → Service → DB → Redis）。

---

## 8. 权限治理

**状态：已实现**

### 证据

| 文件 | 职责 | 测试覆盖 |
|---|---|---|
| `core/rbac/checker.py` | RBAC 权限检查（Redis 缓存 + DB 降级） | ✅ `test_rbac.py`、`test_rbac_real_redis.py`、`test_rbac_enforcement.py` |
| `ai/mcp_server.py` | Tool 四关校验（含角色检查） | ✅ `test_ai_p1_tool_platform.py` |
| `ai/agent/action_token.py` | 写操作确认令牌（HMAC 签名 + 过期） | ✅ `test_ai_action_confirm.py` |
| `modules/ai/router.py` | 确认接口幂等（Redis SET NX EX） | ✅ 同上 |

### 已实现能力

- **RBAC 权限体系**：user_roles → role_permissions → permissions，Redis 缓存 300s
- **Tool 角色检查**：required_roles 与当前用户角色交集
- **两阶段写确认**：LLM 产出拟执行 → 前端确认卡片 → action_token 验证 → execute_tool
- **确认幂等**：24h 内同参数指纹只执行一次
- **审计日志**：确认接口写 audit_logs 表

### 缺口

- **PERMISSION_CHECK_BYPASS**：存在全局权限跳过开关（技术债务，新代码不得依赖）。
- **无细粒度数据权限**：只有角色级权限，没有「只能看自己部门的数据」这类行级权限。

---

## 汇总

| 能力 | 状态 | 测试覆盖 | 关键缺口 |
|---|---|---|---|
| Agent Runtime | ✅ 已实现 | 136 tests passed | 无流式、无跨会话持久化 |
| 上下文管理 | ✅ 已实现 | 有 | 无压缩/摘要 |
| 记忆机制 | ❌ 未实现 | — | RAG 是 stub，无向量库 |
| MCP Server | ✅ 已实现 | 有 | 无客户端、无执行记录持久化 |
| Skill 管理 | ❌ 未实现 | — | 完全不存在 |
| 任务调度 | ✅ 已实现 | 17 tests passed | 非 Agent 任务、无优先级/DAG |
| 执行链路追踪 | ⚠️ 部分实现 | 有 | 无分布式追踪、无持久化 |
| 权限治理 | ✅ 已实现 | 有 | 存在 bypass 开关（债务） |

### 测试结果

```
AI 单元测试：136 passed（0.36s）
Task 单元测试：17 passed（5.40s）
RBAC 集成测试：有（test_rbac_real_redis.py / test_rbac_enforcement.py）
```

### 与 Day07-Day12 训练目标的对照

| 训练主题 | 项目已有 | 需要补充 |
|---|---|---|
| Day07 并发与幂等 | booking 幂等键、SKIP LOCKED、事务回滚 | 无 |
| Day08 工具状态 | Tool 四关校验、ToolOutcome、action_token | Tool 执行记录持久化 |
| Day09 任务状态机 | JobQueue PENDING/RUNNING/DONE/FAILED/DEAD | Agent 对话任务的状态机 |
| Day10 超时与重试 | AgentLoop 预算、只读重试、LLM 异常回退 | 指数退避（当前立即重试） |
| Day11 Worker 调度 | FOR UPDATE SKIP LOCKED、租约回收 | Fencing Token、用户级并发限制 |
| Day12 Outbox | 无 | 需要从头实现 |
