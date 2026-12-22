# 05 · Agent / MCP / Redis / RAG / Worker / SSE 多租户隔离方案

> 目标：Agent **不允许自行决定或伪造 tenant_id**；租户身份只来自可信认证上下文；所有工具执行经统一四关；RAG 不得依赖 Prompt 约束租户。

## 1. 现状与缺口

| 组件 | 现状 | 缺口 | 证据 |
|------|------|------|------|
| ToolContext | 来自 `current_user`（JWT） | 依赖上游 token 修复（H1） | `modules/ai/router.py:63`、`runtime.py:112-136` |
| 工具参数 | 身份字段被剥离 | 无权限码；角色码放行 | `loop.py:37,271`、`mcp_server.py:397-449` |
| 执行记录 | 落 `tool_executions` | **无 tenant_id** | `ai/harness/models.py:30-46` |
| Redis 会话 | `ai:session:{user_id}:{sid}` | **无租户维度** | `ai/agent/session.py:39-47` |
| RAG | stub | **无 tenant 参数/过滤** | `ai/rag/retriever.py` |
| Worker | job 携带 tenant_id，显式传参 | **未设置 ContextVar** | `task/worker.py:209-210` |
| SSE/WS | 订阅键 `(tenant_id,user_id)`，token 取租户 | 未校验成员关系 | `notify/router.py:37-115` |
| MCP stdio | 无上下文时拒绝所有调用 | 需补 tenant 声明 | `mcp_server.py:1045` |

## 2. 目标设计

### 2.1 身份链（唯一可信来源）

```
access token(type=access, user_id, tenant_id, member_id)
  → get_current_user 校验 type + tenant_id 存在
  → verify_membership(user_id, tenant_id)（tenant_users.status=1 且 tenant.status=ACTIVE）
  → set_tenant_id / set_user_id
  → ToolContext(tenant_id, user_id, roles, member_id)  ← 只读副本
  → 工具入参剥离 user_id/tenant_id/roles（禁止覆盖）
```

**硬规则**：
1. 工具 schema 不包含 `tenant_id`；若模型传入，直接剥离并记 `blocked_argument`。
2. `_gate` 四关顺序：认证 → 权限码 → 租户（ContextVar 与 ToolContext 一致）→ 入参 Schema。
3. 任一关失败返回 `business_error`，不落到 Service。

### 2.2 工具授权：角色码 → 权限码

| 工具 | 权限码 | 数据范围 |
|------|-------|---------|
| `query_courses` / `query_schedules` | 无（租户内公开数据） | 当前租户 |
| `get_my_bookings` / `get_my_balance` | 无（本人） | `student_id = ctx.user_id` |
| `create_booking` / `cancel_booking` | 无（本人） | 本人 |
| `query_expiring_cards` | `user:read` | 教师强制 `teacher_id=ctx.user_id` |
| 新增教务/分析工具 | `schedule:read` / `stats:view` | 见 agent-upgrade/03 |

### 2.3 Redis Key 规范

| 用途 | 现状 Key | 目标 Key | 兼容策略 |
|------|---------|---------|---------|
| 会话历史 | `ai:session:{user_id}:{sid}` | `ai:session:t:{tenant_id}:u:{user_id}:{sid}` | 双读一段时间，新写新键；1h TTL 自然淘汰 |
| 待确认状态 | `ai:state:{user_id}:{sid}` | `ai:state:t:{tenant_id}:u:{user_id}:{sid}` | 同上 |
| 会话锁 | `ai:lock:{user_id}:{sid}` | `ai:lock:t:{tenant_id}:u:{user_id}:{sid}` | 直接切换（锁生命周期秒级） |
| 工具结果复用 | 由 `tool_executions` 派生 | 增加 tenant 维度 | 与表改造同步 |
| notify | `(tenant_id, user_id)` | 已正确 | — |

### 2.4 RAG 租户过滤（接入时强制）

- 检索请求必须携带 `tenant_id`，并在向量库层做**标量过滤**：`expr=f"tenant_id == {tid}"`；禁止只靠 collection 命名或 prompt。
- 每条文档入库时写入 `tenant_id` + `visibility`（tenant/global）；`global` 仅限平台通用 FAQ。
- 若使用 Milvus：按 `tenant_id` 建 partition 或标量字段 + 索引；检索 `top_k` 后再次在应用层过滤校验（防索引失效）。
- **兜底**：返回前逐条校验 `doc.tenant_id in (tid, None global)`，不匹配则丢弃并记审计。

### 2.5 Worker 与定时任务

```python
# 统一上下文管理器（新增 core/tenant_scope.py）
@asynccontextmanager
async def tenant_scope(tenant_id: int):
    token = set_tenant_id(tenant_id)
    try:
        yield
    finally:
        set_tenant_id(token)  # 恢复到上一个值，而非 None
```

- Worker：`async with tenant_scope(job["tenant_id"]): await handler(...)`。
- APScheduler：每个租户循环体使用 `tenant_scope`。
- **禁止**在 handler 内部再读 `get_tenant_id()` 之外的方式推断租户。

### 2.6 SSE / WebSocket

- 握手：`decode_access_token` → 校验 `type=access` → `verify_membership` → 订阅键 `(tenant_id, user_id)`。
- 禁止从 query 接收 `tenant_id`/`tenant_slug`；现有 ws 只传 token（`notify/router.py:74-79`），保持。
- 断线重连复用同一 token；切换机构后前端必须重连。

### 2.7 MCP stdio

- 外部客户端调用必须提供 access token（或本地可信配置）；无上下文继续拒绝全部工具（现状）。
- 工具输出增加 `tenant_id` 字段供调用方审计，但不允许调用方指定。

## 3. 风险与验证

| 风险 | 验证方式 |
|------|---------|
| 模型伪造 tenant_id | 构造 tool_call 带 `tenant_id=其他`，断言被剥离且结果不变 |
| 会话串台 | 同一 user_id 在两个租户各开对话，断言历史不互通 |
| RAG 跨租户 | 两租户各插入不同文档，检索只返回本租户 |
| Worker 上下文残留 | 连续执行两个不同租户 job，断言第二次上下文正确、结束后为空 |
| SSE 跨租户 | A 租户 token 订阅后，向 B 租户发布事件，断言收不到 |
| 执行记录 | 每工具执行后 `tool_executions.tenant_id` 与当前租户一致 |

## 4. 实施顺序

1. token 类型 + 成员校验（依赖 03 认证改造）。
2. `tool_executions` 加列 + 回填（04 M2）。
3. `_gate` 权限码化 + 参数剥离断言。
4. Redis key 租户化（双读兼容）。
5. Worker / 调度 `tenant_scope`。
6. RAG 租户过滤（在真实接入前完成）。
7. 全链路测试（08）。
