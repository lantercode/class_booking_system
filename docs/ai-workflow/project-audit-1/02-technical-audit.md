# 02 · 八大维度技术体检

> 审计日期：2026-12-15 ｜ 只读代码审查，不修改任何文件

---

## 维度一：系统架构 — **评级 B+**

### 已实现 ✅

| 能力 | 证据 |
|------|------|
| 清晰分层 | Router → Service → Repository → ORM → DB，代码无一跨层 |
| 模块化 | 18 模块，每个四件套完整度见 01 §3 |
| 多租户三层 | Middleware → ContextVar → ORM 事件 `do_orm_execute` |
| Agent 边界 | AgentRuntime → MCP Tool → Service（禁止直连 Repository） |
| 前端独立 | 三端 + 小程序只通过 HTTP API，禁止直连 DB/Redis |
| 共享能力集中 | core/config.py + core/response.py + core/exceptions.py + deps.py |

### 不完善 ⚠️

| 问题 | 证据 | 影响 |
|------|------|------|
| task、payment、order 无 router | main.py 未 include | 后台任务无外部触发、支付/订单链路断裂 |
| notify 无 service/repository | 纯路由层，Redis Pub/Sub 直接写在 notify.py | 复用性差、测试难 mock |
| asr 无 service | 同上 | Baillian SDK 调用散在路由 |
| upload 同时有 service 和 repository | 但 service 直接调 oss SDK，repository 是 DB 文件记录 | 边界模糊 |

### 缺失 ❌

| 能力 | 证据 |
|------|------|
| API Gateway / BFF | 没有，三端前端直连同一 API |
| feature flag | 没有，灰度靠手动 env 切换 |
| 配置分层 | dev/staging/prod 靠 env 文件，无严格 schema 校验 |

### 结论

架构整体稳定，分层清晰，无循环依赖，无过度耦合。**"模块"边界统一、命名一致**（18 个模块都在 `modules/<name>/` 下）。缺失的 router 属于业务未完成，不是架构问题。**Task / notify / asr 的 service/repository 缺失属于架构小瑕疵**，可以后续补。

---

## 维度二：Python 后端工程 — **评级 B+**

### 已实现 ✅

| 能力 | 证据 |
|------|------|
| FastAPI 依赖注入规范 | `db: AsyncSession = Depends(get_db)` 签名统一 |
| SQLAlchemy Async | 全部 async/await，无同步 session |
| Pydantic 校验 | Router 入参/出参全用 schemas.py |
| 事务边界 | Service 层统一 commit/rollback，Router 不碰 |
| 统一异常体系 | `core/exceptions.py` 继承链 + `error_handler.py` 映射 HTTP 状态码 |
| 依赖注入完整 | `get_current_user` / `get_tenant_id` / `get_redis_client` 作为标准 Depends |
| 类型提示 | 全项目 `from __future__ import annotations`，函数签名有完整类型 |

### 不完善 ⚠️

| 问题 | 证据 | 影响 |
|------|------|------|
| 部分 repository 写裸 SQL | 任务 claim 用 `_CLAIM_SQL = """..."""` | 可维护性差，但事务语义明确 |
| 部分 service 无 retry | `create_booking` 本身不重试，但 `booking_service` 外层调用可以重试（幂等保护前提下） | 网络抖动下用户体验差 |
| 日志无结构化 | 78 处 logger 调用分布在 10 个文件，无 JSON formatter | 采集困难 |
| 部分 service 跨模块耦合 | booking.service → membership_card_service + schedule_service（正常，Agent 规则里明确允许） | 依赖链变长但符合架构规范 |

### 缺失 ❌

| 能力 | 证据 |
|------|------|
| API 限流 per-route | 只有全局 rate_limiter middleware，无 per-endpoint |
| Request validation error 精细响应 | Pydantic ValidationError 默认 422 + body |
| 健康检查扩展 | `/health` 只返回 {"status":"ok"}，无 DB/Redis 依赖状态 |

### 结论

后端工程质量扎实。依赖注入、事务边界、异常体系都到位。**主要问题在可观测性（P0-1）和安全中间件（P1-1）**，不是后端工程本身的问题。

---

## 维度三：DB 与业务一致性 — **评级 A**

### 这是项目最强的维度，也是核心业务可靠性的基石。

### 已实现 ✅

| 能力 | 证据 | 覆盖 |
|------|------|------|
| FOR UPDATE 锁后重检 | `BookingService.create_booking_with_outcome` 先锁排期 → 检查 capacity - booked_count > 0 | 防超卖 |
| 同一事务多表写入 | INSERT booking + UPDATE booked_count + INSERT idempotency_key | 原子提交 |
| 幂等键同事务 | `IdempotencyKey` 与业务写入同 commit | 无"业务成功幂等没写"裂缝 |
| 唯一约束 | `(tenant_id, scope, key)` 防重复；`schedule_id + status + time_slot` 防时间冲突 | DB 层兜底 |
| CHECK 约束 | booking 表 status 枚举、membership_card_usages credit_delta ≠ 0 | DB 层数据合法性 |
| SKIP LOCKED 原子认领 | JobQueue claim CTE + FOR UPDATE SKIP LOCKED 同事务 | Worker 互斥 |
| 租约接管 | `locked_at + lease <= now()` WHERE 条件 | RUNNING 超时可被接管 |
| Fencing Token（已修复） | mark_done/mark_failed/mark_dead 加 `AND locked_by = :worker_id` | 防 stale write |
| Outbox 原型 | `reliability/outbox.py`：enqueue → claim(SKIP LOCKED) → dispatch → consume(先查 processed_event) | At-least-once + 幂等消费 |
| 取消预约锁后重检 | CANCELLED/CHECKED_IN/COMPLETED 直接拒绝 | 防并发取消 |
| 扣次回补幂等 | `restore_credit` 幂等键 `f"booking_{id}_restore"` | 防重复回补 |

### 不完善 ⚠️

| 问题 | 证据 | 影响 |
|------|------|------|
| mark_done/mark_failed 无退避 | mark_failed 后 attempts+1 + status=failed，下一 tick 所有 Worker 立即 claim | 惊群效应（P1-2） |
| Worker 长任务无心跳 | 租约 30s，执行超过 30s 会被误接管 | 长任务场景风险（P2-2） |
| Outbox 消费重试无退避 | attempt+1 保持 pending，Dispatcher 下轮立即重试 | 失败场景惊群 |
| Redis 无持久化 | 项目没开 Redis AOF/RDB | 进程 crash 丢锁 + 丢 session（但锁有租约兜底，session 有业务事实恢复） |

### 缺失 ❌

| 能力 | 证据 |
|------|------|
| 真正的 Outbox 表 + Dispatcher 进程 | reliability/outbox.py 是原型，没迁移、没注册 Dispatcher lifespan 任务 |
| Consumer 消费重试退避 | 同 Outbox 原型 |
| 死信队列处理 | mark_dead 转人工，但无自动化告警 |

### 结论

**预约/会员卡/排期核心业务的一致性是生产级的**——事务原子性、锁后重检、幂等同事务、唯一约束四层防线全部到位。这是整个项目最值得面试时强调的优势。剩下的问题（退避、心跳）属于"锦上添花"，不影响核心可靠性。

---

## 维度四：AI Agent 工程 — **评级 B**

### 已实现 ✅

| 能力 | 证据 |
|------|------|
| Provider 抽象 | `LLMProvider` Protocol + `OpenAICompatProvider` + `factory.get_llm_provider(name)` |
| 多轮对话 | `AgentLoop while llm_calls < max_loops`，max_loops=4，per_loop_max_tool_calls=5 |
| 四关校验 | `_gate`: Authentication → Authorization → Tenant → Input Validation |
| 写工具不直接执行 | `loop.py:171-185` 写工具只产出 `proposed_action`，等前端确认 |
| action_token | 写操作确认令牌，绑定 user_id + tenant_id + payload hash + 5min 过期 |
| 工具参数校验 | FastMCP Input Schema + Pydantic 双重校验 |
| 工具调用次数限制 | max_loops + per_loop_max_tool_calls 双闸门 |
| 会话隔离 | Redis key 含 user_id + session_id，双层隔离 |
| 上下文截断 | `_trim_history(max_messages=20, max_tokens=8000)` 自动 |
| 异常归一化 | `LLMError` → `LLMAuthError`/`LLMRateLimitError`/`LLMTimeoutError`/... |
| 工具执行记录 | `ai/harness/recorder.py` + `ai_tool_execution_record` 表（UUID execution_id） |
| 安全指令 | SYSTEM_PROMPT 明确防 prompt injection、不泄露内部 prompt |

### 不完善 ⚠️

| 问题 | 证据 | 影响 |
|------|------|------|
| RAG Retriever 是 stub | `retriever.py` search() 返回硬编码假数据 | 当前静态知识靠 system prompt 硬编码，不可动态更新 |
| Embedding 是 stub | `embedder.py` 只有 TODO 注释 | 无向量检索能力 |
| 无评测集 | tests/ 目录无 eval/ 子目录 | Agent 回复质量无量化保障 |
| SessionManager Redis 故障静默降级 | `session.py:61-62 if not self.redis: return []/{}` + Runtime 层不告知用户 | AI "失忆"但用户无感知 |
| 无 Heartbeat 续租 | Worker 长任务会被误接管 | 执行超过 30s 的任务风险 |
| 无指数退避重试 | Worker + Dispatcher 失败立即重试 | 惊群效应 |
| Retry policy 是原型 | `reliability/retry_policy.py` 是 Day08-12 训练内容，没接到 AgentLoop | AgentLoop 里 `_should_retry` 是简单判断，没走四道闸 |
| AgentLoop 无执行追踪输出 | 工具调用 trace 只存 DB，没 SSE 流式返回给前端 | 前端看不到 Agent 执行了哪些工具 |

### 缺失 ❌

| 能力 | 证据 |
|------|------|
| SSE 流式对话 | `/ai/chat` 是一次性 JSON 响应，非 StreamingResponse |
| 长期记忆（跨 session） | SessionManager 只存单次对话，无跨 session 用户画像 |
| Function Calling / JSON Mode | AgentLoop 靠 LLM 在 tool_calls 字段输出，没强制 JSON mode |
| 工具级退避 | 某工具调用失败后 loop 里不调该工具，重试要等下一轮用户请求 |

### 结论

Agent Runtime 骨架完整，四关校验、写工具不直接执行、会话隔离这些**生产级安全设计都到位**。**最大的缺口是评测集**（回复质量无量化）和**可观测性**（执行过程 trace 没输出到前端/监控）。RAG 标记 deprecated 是合理决策——当前静态知识规模拼 system prompt 够用。

---

## 维度五：稳定性与可观测性 — **评级 D**

### 已实现 ✅

| 能力 | 证据 |
|------|------|
| 结构化日志（基础） | 78 处 logger 调用，分布在 10 个关键模块 |
| Agent 执行追踪 | `ai/harness/recorder.py` 把工具调用写 DB |
| 错误处理 middleware | `middleware/error_handler.py`：统一异常 → HTTP 响应 |
| 限流 middleware | `middleware/rate_limiter.py`：全局滑动窗口 |
| 健康检查 | `/api/v1/health` |

### 不完善 ⚠️

| 问题 | 证据 | 影响 |
|------|------|------|
| 日志无 trace_id / request_id | middleware/trace.py 不存在 | 无法串联完整请求链路 |
| 日志无 JSON formatter | logging.basicConfig(format="%(asctime)s - %(name)s - %(message)s") | 采集困难 |
| SQLAlchemy 无慢查询监听 | 未开 `event.listen(Engine, "before_cursor_execute")` | 慢查询无法发现 |
| Agent 执行 trace 没输出到前端 | harness recorder 只写 DB，没 SSE streaming 返回给前端 | 用户看不到 Agent 执行了什么 |

### 缺失 ❌

| 能力 | 证据 |
|------|------|
| OpenTelemetry / OpenTelemetry SDK | pip list 无 opentelemetry 包 |
| Prometheus metrics | pip list 无 prometheus 包 |
| Grafana / 监控面板 | 无 |
| Sentry / Bugsnag | 无 |
| 数据库性能监控 | 无 pg_stat_statements 或 DataDog |
| APScheduler 任务监控 | 无 |
| JobQueue Worker 心跳 | 无 |
| SSE / WebSocket 断线恢复策略 | 未知（Notify/SSE + ASR/WebSocket 无客户端重连机制） |

### 结论

**这是项目最弱的维度**。没有 trace_id，生产"用户约课失败"无法从 API → Service → DB → Agent 工具串联；没有 metrics，不知道 API 耗时、DB 慢查询、Agent 工具调用耗时分布；没有错误监控，线上异常只能靠用户反馈。**这是 P0-1 的核心原因**。

---

## 维度六：安全体系 — **评级 B**

### 已实现 ✅

| 能力 | 证据 |
|------|------|
| JWT 双 Token | Access Token 2h + Refresh Token 7d（config 默认 15min 和 7d） |
| 黑名单机制 | `auth.py:59` + `security.py` + `ENABLE_TOKEN_BLACKLIST=True`（默认开） |
| RBAC 装饰器 | 106 处 `@require_permissions` / `@require_roles` 分布在 router 层 |
| 租户隔离三层 | Middleware → ContextVar → ORM 事件 |
| Agent 四关校验 | Auth → Authz → Tenant → Input |
| 写操作二次确认 | Agent action_token 机制 |
| 密钥管理 | 全部从 env 读，JWT_SECRET 默认值占位符 |
| Agent 安全 prompt | SYSTEM_PROMPT 明确防注入、不泄露内部 |

### 不完善 ⚠️

| 问题 | 证据 | 影响 |
|------|------|------|
| main.py CORS 硬编码 localhost | `CORSMiddleware(allow_origins="http://localhost:5173,...")` 没读 config.CORS_ORIGINS | 生产域名忘了加会被浏览器拦 |
| ~~SKIP_TENANT_PATHS 含 `/api/v1/courses` 通配~~ | **勘误：不成立**。`tenant_middleware.py:24-37` 白名单不含 courses | 真实风险为「租户过滤 fail-open」（详见 project-audit/02 §维度一 T-1 与 S-1） |
| JWT_SECRET 占位符 | config 默认 "change_me" | 生产部署必须改，但没强校验 |
| 只有 CORS 安全中间件 | TrustedHost/SecurityHeaders 缺失 | DNS rebinding / CSP 缺失风险 |
| payment callback 认证 | 微信回调签名验证已实现，但支付宝/抖音未实现 | 多支付渠道不统一 |
| Upload 没做病毒扫描 | 只校验文件扩展名和 MIME type | 上传恶意文件风险 |

### 缺失 ❌

| 能力 | 证据 |
|------|------|
| CSRF 保护 | 不需要（纯 JSON API） |
| XSS 防护（CSP） | SecurityHeadersMiddleware 缺失 |
| 操作审计日志 | 写操作（预约/取消/扣次/发卡）没单独审计表，混在业务日志里 |
| 登录失败锁定 | auth/service.py 无 failed attempts 计数 |

### 结论

安全中间件覆盖了**核心安全域**：认证（JWT + 黑名单）、授权（RBAC 装饰器）、租户隔离、Agent 四关校验。但**外围安全薄弱**（CORS 硬编码、无 CSP、无 TrustedHost）。**整体可接受，属于 P1 级优化优先级**。

---

## 维度七：测试与工程交付 — **评级 A-**

### 已实现 ✅

| 能力 | 证据 |
|------|------|
| 单元测试覆盖 | 39 unit 文件（Provider / Loop / Prompts / 状态机 / 重试） |
| 集成测试覆盖 | 37 integration 文件（预约并发/幂等/回滚/Worker stale write/Outbox） |
| 影子重建 | 7 rebuild 文件（Day07-12 闭卷实现 vs 真实代码对比） |
| 并发测试 | `test_booking_last_seat_concurrency.py` 并发 50 压测最后名额 |
| 幂等测试 | `test_booking_idempotency_replay.py` 超时重试不重复扣次 |
| 失败回滚测试 | `test_booking_rollback_http.py` / `test_booking_rollback_service_layer.py` 两种入口 |
| Worker 互斥 + stale write 测试 | `test_worker_claim_and_stale_write.py`（2 pass） |
| Alembic migration | 43 版本，单 head |
| Docker Compose | 一键启动 api/postgres/redis/nginx |
| CI | （待确认，没看到 GitHub Actions 文件） |

### 不完善 ⚠️

| 问题 | 证据 | 影响 |
|------|------|------|
| 全量测试有 4 个失败 | test_ai_agent_handler / test_status_check_constraints / test_user_api / 某个集成测试 | 种子数据问题 / 路由配置问题 |
| 测试种子数据硬编码 | conftest.py create_test_user 等 | 独立 run 可能冲突 |

### 缺失 ❌

| 能力 | 证据 |
|------|------|
| Agent 回复质量评测集 | 无 eval/ 目录 |
| 前端自动化测试 | 三端无 Playwright / Cypress |
| E2E 测试 | 无跨端完整链路测试 |
| CI 流水线 | 没看到 `.github/workflows/` 或 `gitlab-ci.yml` |
| 数据库备份策略 | 没看到 pg_dump / 定时备份配置 |

### 结论

**后端并发/幂等/事务集成测试体系扎实**——这是面试时值得骄傲的部分。但**缺 Agent 回复质量评测集**和**前端自动化测试**。CI 和备份是部署层问题，不属于代码审查范围。

---

## 维度八：前端与业务体验 — **评级 B+**

### 已实现 ✅

| 能力 | 证据 |
|------|------|
| Vue3 + Element Plus 三端 | admin-web / student-web / teacher-web |
| uni-app 小程序 | miniapp（学员/教师双角色） |
| Pinia 状态管理 | 各端 stores/ 目录 |
| axios 统一封装 | `packages/api-client`（自动 401 refresh + 重试） |
| 权限控制 | 路由守卫 + RBAC 权限点渲染 |
| AI Chat Panel | 小程序端 + admin-web 端有 |
| 实时消息 | SSE（Web 端） + WebSocket（小程序） |
| 语音输入 | 小程序端 WebSocket 实时 ASR |

### 不完善 ⚠️

| 问题 | 证据 | 影响 |
|------|------|------|
| mock 数据残留 | admin-web 有 `mockData.ts` | 生产构建可能混入 |
| 小程序 JWT 走 query | WebSocket 握手时 JWT 在 URL query 参数中（auth middleware 会手动 decode + 黑名单校验） | URL 日志会泄露 token |
| Nginx 配置没找到 | 没看到具体 Nginx 配置文件 | SSE/WebSocket upgrade 可能没正确配置 |

### 缺失 ❌

| 能力 | 证据 |
|------|------|
| 前端自动化测试 | 无 Playwright / Cypress |
| 错误上报 | 前端无 Sentry |
| A/B 测试 | 无 |

### 结论

三端前端工程化到位，API 统一封装（401 自动 refresh）、权限守卫、AI Chat Panel 已上线。mock 数据残留是小问题。整体**前端工程质量高于后端**。

---

## 八维度总评

| 维度 | 评级 | 一句话 |
|------|:----:|--------|
| 架构 | B+ | 分层清晰、无循环依赖、多租户三层防线 |
| Python 后端 | B+ | FastAPI 规范、事务边界清晰、依赖注入完整 |
| DB 与一致性 | **A** | FOR UPDATE + 幂等同事务 + SKIP LOCKED + Fencing Token 四层防线 |
| AI Agent 工程 | B | Provider 抽象 + 四关校验 + 写工具不直接执行；但 RAG stub、无评测集 |
| 可观测性 | **D** | 只有 error_handler + rate_limiter，无 trace_id / OTel / Prometheus |
| 安全体系 | B | 认证/RBAC/租户/Agent 四关到位；但 CORS 硬编码、无 SecurityHeaders |
| 测试交付 | **A-** | 94 files，并发/幂等/回滚 20+ 集成测试；但 Agent 评测集空白 |
| 前端体验 | B+ | Vue3/uni-app 三端，Pinia + axios 封装，AI Chat 已上线 |
