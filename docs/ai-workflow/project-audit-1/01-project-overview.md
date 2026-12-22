# 01 · 项目现状与整体架构

> 审计日期：2026-12-15 ｜ 基线提交：`origin/main` ｜ 方式：只读代码审查

> **勘误（2026-12-15 复核）**
> 1. 原文称 `SKIP_TENANT_PATHS` 含 `/api/v1/courses` 通配 → **不成立**：该白名单硬编码在 `tenant_middleware.py:24-37`，不含 courses；`core/config.py` 无此配置项。真实残留风险是「租户过滤 fail-open」（tenant 为空时跳过注入），已在 02 维度一记录。
> 2. 原文把「支付/订单未完成」列为 P0 → **降级为产品缺口**，不计入技术 P0/P1。
> 3. 本份审计遗漏了 refresh token 类型混淆导致的跨租户读取（Claude 版 S-1）等 4 个 P0，问题清单请以 `docs/ai-workflow/project-audit/` 为准，本文仅作补充。

## 1. 一句话现状

多租户舞蹈约课 SaaS，**核心约课域（预约/会员卡/排期）工程质量明显高于一般开发项目**：DB 约束、行锁、幂等、并发集成测试大多已到位（94 测试文件、37 集成测试、预约并发/幂等/回滚 20+ 用例）。AI Agent Runtime 有完整 Provider 抽象、SessionManager 记忆、FastMCP 四关校验。**但可观测性几乎空白（无 OTel / Prometheus / trace_id）、安全中间件只有 CORS、Agent RAG Retriever 是 stub（已标记 deprecated）**；支付/订单属产品缺口，不计入技术风险。属于"内核稳、外围薄"的状态。

## 2. 仓库形态

| 层 | 内容 | 证据 |
|----|------|------|
| Monorepo | pnpm + turbo；`apps/*` + `packages/*` | `pnpm-workspace.yaml` |
| 后端 | FastAPI 单体，18 router，`/api/v1` | `apps/api/src/app/main.py` |
| 前端（Web × 3） | admin-web / student-web / teacher-web（Vue3 + Element Plus + Pinia） | `apps/*/src/` |
| 前端（小程序） | miniapp（uni-app → 微信小程序） | `apps/miniapp/src/` |
| 共享包 | `api-client`（axios 封装）、`api-types`（OpenAPI 生成） | `packages/` |
| 部署 | 单台 ECS + docker compose（api/postgres/redis/nginx） | `infra/docker/docker-compose.prod.yml` |
| 进程模型 | **单 uvicorn 进程**（无 `--workers`），APScheduler + JobWorker 在 API lifespan 内启动 | `apps/api/Dockerfile` |
| 迁移 | Alembic 43 版本，单 head | `alembic heads` → `f1a2b3c4d5e6` |

## 3. 后端模块完整性

18 个模块按四件套统计：

| 模块 | router | service | repository | models | 备注 |
|------|:------:|:-------:|:----------:|:------:|------|
| **auth** | ✅ | ✅ | ✅ | ✅ | 认证/登出/刷新/黑名单 |
| **booking** | ✅ | ✅ | ✅ | ✅ | **核心** — FOR UPDATE + 幂等同事务 |
| **membership** | ✅ | ✅ | ✅ | ✅ | 会员卡/课时/冻结/核销 |
| **schedule** | ✅ | ✅ | ✅ | ✅ | 排期/容量/状态 |
| **course** | ✅ | ✅ | ✅ | ✅ | 课程/课型/取消规则 |
| **classroom** | ✅ | ✅ | ✅ | ✅ | 教室/容量 |
| **teacher** | ✅ | ✅ | — | ✅ | 无 repository（简单 CRUD 直接走 service） |
| **user** | ✅ | ✅ | ✅ | ✅ | 用户/资料 |
| **admin** | ✅ | ✅ | — | — | 管理后台路由，复用其他 service |
| **role** | ✅ | ✅ | ✅ | — | RBAC 角色/权限 |
| **tenant** | ✅ | ✅ | — | ✅ | 租户配置 |
| **upload** | ✅ | ✅ | ✅ | ✅ | 文件上传/OSS |
| **home_config** | ✅ | ✅ | ✅ | ✅ | 首页配置 |
| **notification** | ✅ | ✅ | ✅ | ✅ | 站内消息 |
| **notify** | ✅ | — | — | — | SSE/WebSocket 实时推送 |
| **asr** | ✅ | ✅ | — | — | 语音识别 WebSocket |
| **common** | ✅ | — | — | — | health/版本 |
| **task** | — | ✅ | ✅ | ✅ | 后台任务队列（无 router） |
| **payment** | — | ✅ | — | ✅ | **未完成** — 只有支付回调 service |
| **order** | — | — | — | ✅ | **未完成** — 只有模型，无 service/router |

结论：**router 18 / service 17 / repository 12 / models 16**。完整四件套 11 个模块，部分缺失 7 个，完全空白（只有 models）2 个（payment + order）。

## 4. AI Agent Runtime 真实能力

```
apps/api/src/app/ai/
├── llm/                     LLM 接入层
│   ├── base.py              LLMProvider Protocol + 统一异常族
│   ├── openai_compat.py     OpenAICompatProvider（httpx 直连 /chat/completions）
│   └── factory.py           get_llm_provider(name) 注册表，多 Provider 切换
├── agent/                   Agent Runtime
│   ├── runtime.py           AgentRuntime.chat() 主入口，SessionManager + 并发锁
│   ├── loop.py              AgentLoop while 循环，max_loops + max_tool_calls_per_loop
│   ├── intent.py            意图识别（规则链 + LLM fallback）
│   ├── mcp_server.py        FastMCP 注册工具 + 四关校验（auth→authz→tenant→input）
│   ├── prompts.py           SYSTEM_PROMPT + build_llm_messages + _trim_history
│   ├── session.py           Redis SessionManager：contextvars key, TTL 1h, 自动截断
│   ├── action_token.py      写工具 action_token（用户确认 + 5min 过期）
│   └── tool_schema.py       Pydantic schema 定义工具参数
├── reliability/             Day08-12 训练原型（非生产）
│   ├── task_state.py        状态机迁移表 + next_action 决策矩阵
│   ├── retry_policy.py      异常分类 + 指数退避 + 四道闸
│   ├── tool_execution.py    执行记录 + 幂等重放
│   └── outbox.py            SKIP LOCKED 认领 + 幂等消费
├── harness/                 工具执行记录（生产）
│   ├── recorder.py          start_or_reuse → finish 完整链路
│   ├── repository.py        ai_tool_execution_record 查询
│   └── models.py            ToolExecution ORM（UUID execution_id）
├── rag/                     **stub** — Retriever.search() 返回硬编码
│   ├── retriever.py         TODO: 接入 Milvus
│   └── embedder.py          TODO: 接入 OpenAI Embedding
└── mcp_server.py            FastMCP 入口 + 四关校验完整实现
```

关键实现证据：
- **Provider 抽象**：`base.py` LLMProvider Protocol + OpenAICompatProvider 走 httpx 直连，零 openai SDK 依赖
- **四关校验**：`mcp_server.py` `_gate` 方法依次做 Authentication（ContextVar）→ Authorization（角色 ∩ Tool.required_roles）→ Tenant → Input Validation
- **写工具不直接执行**：`loop.py:171-185` 写工具只产出 `proposed_action`，等前端确认
- **会话隔离**：`session.py:23-25` Redis key 含 user_id，双层隔离物理防串台
- **并发锁**：`runtime.py:131-199` Session 粒度快失败锁

## 5. 测试覆盖真实情况

```
apps/api/tests/
├── unit/          39 files    — Provider / Loop / Prompts / 状态机 / 重试 / 幂等
├── integration/   37 files    — 预约并发 last_seat / 幂等回滚 / 取消 / Worker stale write / Outbox
├── rebuild/        7 files    — Day07-12 影子重建（闭卷实现 vs 真实代码）
└── [顶层]         11 files    — RBAC / 调度器租户隔离 / MCP 协议
```

亮点：
- **`test_booking_last_seat_concurrency.py`** — 并发 50 压测最后 1 个名额，无超卖
- **`test_worker_claim_and_stale_write.py`** — 双 Worker 互斥认领 + stale write 修复验证（之前 pytest.fail，修复后 pass）
- **`test_outbox.py`** — 业务失败回滚 → outbox 消失、同一 event_id 消费两次 → 副作用只执行一次
- **`test_rbac_real_redis.py`** — 真 Redis 权限缓存 + 刷新验证

空白：
- Agent 回复质量评测集（无 golden dataset + LLM-as-Judge 打分）
- SSE / WebSocket 断线恢复集成测试

## 6. 可观测性现状（**D 级**）

| 能力 | 现状 | 证据 |
|------|------|------|
| OpenTelemetry | **无** | `pip list | grep opentelemetry` → 空 |
| Prometheus metrics | **无** | `pip list | grep prometheus` → 空 |
| Trace ID | **无** | middleware/trace.py 不存在，日志无 trace_id 字段 |
| Request ID | **无** | 同上 |
| 结构化日志 | 半 | 用标准 logging，78 处分布在 10 个文件，无统一 JSON formatter |
| Agent 执行追踪 | 有 | `ai/harness/recorder.py` + ai_tool_execution_record 表 + `runtime.py` trace 字段 |
| 慢查询 | **无** | SQLAlchemy 没开 event listen for before_cursor_execute |
| 错误监控 | **无** | 无 Sentry / Bugsnag |

middleware 目录只有 2 个文件：`error_handler.py` + `rate_limiter.py`。无 trace / metrics / security headers。

## 7. 安全中间件现状（**B 级**）

`main.py:318` 只注册了 `CORSMiddleware`：
- CORS 白名单硬编码 `"http://localhost:5173,http://localhost:5174,http://localhost:5175"`（config 里有 CORS_ORIGINS 但 main.py 没用）
- **无 TrustedHostMiddleware** → DNS rebinding 风险
- **无 SecurityHeadersMiddleware** → CSP / X-Frame-Options 缺失
- **无 GZIPMiddleware** → 大响应无压缩
- CSRF 不需要（纯 JSON API）

## 8. 配置默认值（**安全基线**）

```python
PERMISSION_CHECK_BYPASS: bool = False       # ✅ 默认 False，真权限校验
ENABLE_TOKEN_BLACKLIST: bool = True         # ✅ 默认开
JWT_SECRET: str = "change_me"               # ⚠️ 占位符，生产必须覆盖
REDIS_URL: str = "redis://localhost:6379/0" # 合理默认
CORS_ORIGINS: str = "http://localhost:5173,..." # main.py 硬编码了 localhost
```

## 9. 已知技术债（project_rules.md）

| # | 债务 | 状态 |
|---|------|------|
| 1 | `PERMISSION_CHECK_BYPASS` — 默认 False，已无问题 | ✅ 已关闭 |
| 2 | `SKIP_TENANT_PATHS` 含 `/api/v1/courses` 通配 | ✅ **勘误：不存在**。`tenant_middleware.py:24-37` 为硬编码白名单，不含 courses；`config.py` 无此配置项。真实残留风险转为「租户过滤 fail-open」（见 02 §维度一） |
| ~~3~~ | ~~`get_current_user` 未集成黑名单检查~~ | ✅ 已核实：auth.py:59 已调 |
| 4 | `ai/rag/retriever.py` 是 stub | ✅ 已标记 deprecated |

## 10. 已定决策（本次审计锁定）

| 决策 | 选项 | 理由 |
|------|------|------|
| 支付/订单（**产品缺口，非技术 P0**） | **B 保持轻量** | 机构直收会员费，系统只做课时管理。payment 模块留 callback，order 模块纯模型。不计入技术 P0/P1 优先级 |
| P1-3 RAG Retriever | **A 标记 deprecated** | 静态知识拼 system prompt 够用，当前不需要向量检索。等真正有 FAQ 海量场景再接入 |
