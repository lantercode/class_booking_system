# 02 · 八大维度技术体检报告

> 基线：`56b8a69`（2026-12-15）｜ 标记：**[事实]** 代码追踪确认 ｜ **[推测]** 推断未运行 ｜ **[待确认]** 需运行时/外部信息。
> 问题编号与 `03-optimization-backlog.md` 对应。

---

## 维度一：系统架构

**结论：分层清晰、模块边界基本合理，无需架构级重构。**

| 项 | 判断 | 证据 |
|----|------|------|
| 分层 | ✅ Router→Service→Repository 基本遵守；历史 Router 直写 DB 已由 F2.5 收口 | `schedule/router.py:203` 走 Service |
| AI/MCP 分层 | ✅ Tool 只调 Service，单一 `TOOL_SPECS` 注册表 | `ai/mcp_server.py:946-1013` |
| 多租户 | ⚠️ 三层隔离设计合理，但**第二/三层均为 fail-open**（tenant 为空时不过滤） | `core/tenant_query.py:43`；12 个文件 38 处 `if tenant_id:`（如 `schedule/repository.py:124-127`） |
| 重复实现 | ⚠️ 两条上传入口：旧 `common/router.py:49` 与新 `modules/upload/`（后者有内容嗅探） | 见 S-4 |
| 死代码 | ⚠️ `ai/reliability/*` 仅被测试引用；`ai/tools/`、`ai/auth/` 空目录；`student-web/src/mock/*` 无引用 | grep 结果 |
| 过度设计 | 无明显过度设计；`job_queue` 灰度机制合理 | — |
| 扩展性 | ⚠️ 定时任务嵌在 API 进程，水平扩容会重复执行（当前单进程，暂不触发） | `main.py:97-200`、`Dockerfile:31` |

## 维度二：Python 后端工程

| 项 | 判断 | 证据 |
|----|------|------|
| async | ✅ 全 async；未发现阻塞 HTTP 调用（OSS/ASR/Ark SDK 未逐一排查）[待确认] | — |
| Session/事务 | ✅ 核心写路径单事务、`auto_commit=False`；❌ 一处定时任务共享 session 吞异常后继续提交（**C-1**） | `schedule/scheduler.py:225-254` |
| 异常 | ⚠️ `membership/service.py` 仍有 `HTTPException`（如 `restore_credit`），由上层转换但风格不统一；`cancel_schedule` 将内部异常文本拼入用户消息 | `schedule/service.py:449-452` |
| Redis 依赖 | ❌ `get_redis_client` 连接失败抛 `AuthException` → **Redis 抖动时所有登录态请求 401，前端清登录态**，且消息带异常详情（**O-3**） | `deps/auth.py:32-35` |
| 日志 | ❌ 无任何 logging 配置（无 `basicConfig`/`dictConfig`），应用 `logger.info` 在生产大概率被丢弃 [推测：root 默认 WARNING]；44 处 `print`，其中 refresh 流程打印 user_id | `main.py`（25 处）、`auth/service.py:331-380` |
| request_id | ❌ 每次响应随机生成，未取自请求头、未写入日志，无法关联 | `core/response.py:15,23,32` |
| 类型 | ⚠️ mypy 为基线棘轮（非全量阻塞），可接受 | `ci.yml:57` |
| DB 连接池 | ⚠️ 仅 `pool_pre_ping`，无 `pool_size` / `statement_timeout` | `core/database.py:11` |

## 维度三：数据库与业务一致性（重点）

### 已由数据库/代码正确保障 [事实]
| 风险 | 保障 | 证据 |
|------|------|------|
| 超卖 | `chk_schedule_capacity` + 条件锁行递增 | `schedule/models.py:71`、`schedule/repository.py:255-281` |
| 重复预约 | 部分唯一索引 `status IN (1,3,4)` + IntegrityError 映射 | `booking/models.py:81-87`、`booking/service.py:295-308` |
| 并发取消双退 | booking `FOR UPDATE` + 状态重检；退次幂等键 `booking_{id}_restore` | `booking/service.py:471-526` |
| 卡次数越界 | `chk_credits_range` | `membership/models.py:246` |
| 改期原子性 | 两排期批量锁 + 卡锁 + 单事务 + 改期幂等 | `booking/service.py:625-830` |
| 同用户并发请求 | 学员级 advisory lock（预约与改期共用） | `booking/service.py:245,578` |
| 卡并发 | `get_card_with_lock`（FOR NO KEY UPDATE），解冻冲突卡锁排序（F4.3） | `membership/service.py:594-612` |
| 请求幂等 | PG 表 `idempotency_keys` + 请求 hash 比对 + 唯一约束 | `booking/service.py:162-211,364-392` |
| 推送与事务 | `publish_change` 在 commit **之后**，回滚不会误推 | `booking/service.py:393-415` |
| Worker | `FOR UPDATE SKIP LOCKED` + lease 过期回收 + DEAD 状态 | `task/repository.py:145-200,275` |

### 存在真实风险
- **C-1 [事实] 自动取消人数不足排期：失败项部分写入被后续 commit 落库** —— `auto_cancel_underbooked_schedules` 在同一 session 循环调用 `cancel_schedule`；`cancel_schedule` 依赖"raise 后由 FastAPI 依赖被动回滚"（`schedule/service.py:424-425` 注释），但定时任务里异常被 `except` 吞掉（`schedule/scheduler.py:248-252`）**且未 rollback**，下一次 `cancel_schedule` 或循环末尾 `db.commit()`（:254）会把失败排期中**已改为 CANCELLED、已扣 booked_count、但未退次**的预约一起提交。触发条件：`restore_credit` 抛业务异常（如 `used_credits==0`）。后果：学员课时丢失、排期仍为 NORMAL、重跑也不会再退该预约。对比：同文件 `auto_finish` 每排期独立 session（:99），membership 定时任务用 savepoint —— 这是唯一遗漏点。
- **C-2 [事实] `increment_booked_count` 使用 `SKIP LOCKED` 造成"假满员"** —— 行被并发预约/取消持锁时直接返回 False（`schedule/repository.py:272`），用户收到"预约失败，排期可能已满或已取消"，即使余位充足。锁持有时间覆盖整个预约事务（含扣卡）。现有并发测试只覆盖"最后一个名额"（`test_booking_last_seat_concurrency.py`），恰好掩盖此问题。**该写法源自规则"抢名额 FOR UPDATE SKIP LOCKED"，属规则对单行计数器场景不适用**（见 06 K-1 / D-02）。
- **A-01 [事实] 批量建排期并发冲突检测失效** —— `batch_create_schedules` 用 `use_lock=True`（SKIP LOCKED）且非 SERIALIZABLE（`schedule/service.py:883-889`），与 `create_schedule` 注释（:182-189）指出的风险一致，可静默插入教师/教室重叠排期。
- **C-3 [推测] 定时任务多实例重复执行** —— APScheduler 在每个 API 进程启动；当前单进程不触发，扩 `--workers` 或多副本即重复（幂等键可兜住大部分，auto_cancel 会并发竞争）。
- **C-4 [推测] auto_cancel 无 `start_at` 下界** —— 条件仅 `start_at - cancel_minutes <= now`（`schedule/scheduler.py:204-206`），若 `AUTO_FINISH_ENABLED=False` 或 auto_finish 长期失败，已上完的课也可能被"人数不足"回溯取消并退次 [待确认 生产开关]。

### Outbox / processed_events
- [事实] 生产路径**不存在** Outbox / Consumer / processed_events；`ai/reliability/outbox.py` 为学习代码，仅测试引用。
- 判断：推送为通知类事件，前端会重新拉取，commit 后发布丢失可接受；会员卡流水与业务同事务写入。**当前无引入 Outbox 的业务必要**（03 D 类）。

## 维度四：AI Agent 工程（重点）

| 能力 | 现状 | 证据 |
|------|------|------|
| 循环上限/超时/重试 | ✅ ≤4 轮、≤5 tool、单次 6s、总 15s；provider 2 次指数退避；写 tool 不重试 | `ai/agent/loop.py:35,115-155,189,227`、`openai_compat.py:119-142` |
| 身份与租户 | ✅ 身份只取 `ToolContext`，参数剥离身份字段；四关 `_gate` | `loop.py:37,271`、`mcp_server.py:413-449` |
| 写确认（LLM 链） | ✅ 服务端 HMAC token，LLM 无法绕过 | `ai/agent/action_token.py:39-92` |
| 执行记录 | ✅ `tool_executions` 表（含租户）；`ai_chat_trace` 仅日志 | `ai/harness/recorder.py:40-140` |
| 上下文 | ✅ Redis 20 条/1h，LLM 取 6 条/2000 字；DB 内容 `_safe_cell` 清洗、tool 结果标注为数据 | `ai/agent/session.py:36-131`、`prompts.py:101,157` |

问题：
- **A-1 [事实] confirm 幂等键失败不释放**：`ai:idem:{t}:{u}:{action}:{sha(payload)}` 以 NX/EX=86400 在执行前写入，业务失败不删除（`modules/ai/router.py:124-156`）→ 首次因满员失败后 24h 内同一操作永远 409；"取消后再约同一节"同样被拦。
- **A-2 [事实] 规则链（生产默认路径）预约无显式确认、写操作无审计**：回复序号直接 `create_booking`（`runtime.py:670-694`）；取消有确认态（:620-625）。两条路径均未调 `record_audit`。与 `.trae/rules/ai/mcp.md` 冲突。
- **A-3 [事实] 工具入参未按 schema 校验**：缺必填参数抛 `TypeError` → 记为 `system_error`（`mcp_server.py:941,1033`）。
- **A-4 [事实] 工具授权用角色码而非 RBAC 权限码**；`query_expiring_cards` 教师可查全租户学员卡，结果原文（含姓名）落 `tool_executions.result_text`（`mcp_server.py:343-348,889-925`、`recorder.py:139`）。
- **A-5 [事实] 会话锁 fail-open 且锁值恒为 "1"**，可能误释放他人锁（`runtime.py:872-910`）。
- **A-6 [事实] 提示词与写工具开关不一致**：prompt 宣称"写操作不由你执行"（`prompts.py:20,40,102`），开启 `AI_LLM_WRITE_TOOLS` 后矛盾。
- **A-7 [事实]** 待确认态续接回合未写历史（`runtime.py:162`）；`action_token` 复用 `JWT_SECRET`（密钥复用）。
- 缺测试：`/ai/actions/confirm` HTTP 流程无测试；AI 端点无 8765 集成测试。

## 维度五：稳定性与可观测性

| 能力 | 状态 |
|------|------|
| 结构化日志 | ❌ 缺失（无日志配置，print 混用） |
| Request/Trace ID 贯穿 | ❌ 缺失（仅响应体随机 id） |
| OpenTelemetry / Prometheus / Grafana / Sentry | ❌ 均无（`pyproject.toml` 无相关依赖） |
| 接口耗时 / 慢查询 | ❌ 无（仅 `echo=APP_DEBUG`） |
| Agent / Tool 追踪 | ✅ `tool_executions` + `ai_chat_trace` 日志 |
| 健康检查 | ⚠️ `/api/v1/common/health` 只查 Redis、不查 DB（`common/router.py:29-40`）；api 容器无 healthcheck |
| SSE/WS 断线恢复 | ⚠️ 前端有重连（`admin-web/src/utils/notify.ts`、`miniapp/src/api/notify.ts`）；服务端无事件重放（可接受，前端重拉） |
| 后台任务恢复 | ✅ job_queue lease + attempts + DEAD；⚠️ APScheduler 任务失败仅日志 |
| 备份恢复 | ❌ 无（`docs/deployment.md:250` 自列） |

## 维度六：安全体系

- **S-1 [事实·静态追踪，需集成测试复现] Refresh Token 可当 Access Token 使用 → 跨租户读取**
  - `decode_token` 不区分类型（`core/security.py:74-92`）；`get_current_user` 不校验 `type`（`deps/auth.py:54-62`）。
  - refresh token payload 无 `tenant_id`（`auth/service.py` `create_refresh_token({"user_id": ...})`），于是 `set_tenant_id(None)` **覆盖**中间件按 header 设置的租户。
  - 全局过滤 `tenant_query.py:43` 遇空租户跳过；Repository 手写查询 `if tenant_id:` 同样跳过（如 `schedule/repository.py:124-127`）。
  - 带 `@require_permissions/@require_roles` 的端点会因缺 tenant_id 拒绝（`core/rbac/decorator.py:110`）—— **写/管理端点不受影响**；仅依赖 `get_current_user` 的读端点受影响，例如 `GET /api/v1/schedules`（`schedule/router.py:91-115` → `service.list_schedules` :655 → `repo.search`）将返回**所有租户**排期。
  - 利用门槛：任意注册用户用自己 localStorage 中的 refresh token（7 天有效）即可。notify/asr 握手同样直接 `decode_token`（`notify/router.py:79`）。
- **S-2 [事实] `JWT_SECRET` 无生产防呆**：默认 `"change_me"`（`core/config.py:129`），`validate_*` 未校验；`sync-env.sh` 对缺失密钥"写空值"，compose 原样透传 `${JWT_SECRET}`（`docker-compose.prod.yml:51`，不同于 Redis 用 `:?` 强制）。生产实际值 [待确认]；一旦为默认/空值，任意 token 可伪造。
- **S-3 [事实] 登录无暴力破解防护**：限流仅配置 `/api/v1/ai/chat`（`main.py:330-342`），`/auth/login`、`/auth/register`、`/auth/wechat-*` 无限流/失败锁定。
- **S-4 [事实] 旧上传端点校验薄弱**：`POST /api/v1/common/upload/image` 仅在 `content_type` 存在时校验（`common/router.py:62`），扩展名取自客户端文件名（`core/oss/service.py:80-81`），无内容嗅探；新端点 `modules/upload` 有 `probe_image`。前端已全部改用新端点（`packages/api-client/src/common.ts:22`、`miniapp/src/api/index.ts:468`）→ 旧端点可下线。可被上传 `.html/.svg` 到存储域 [待确认 OSS 是否按扩展名回写 Content-Type]。
- **S-5 [事实] refresh 轮换"先查后拉黑"非原子**（`auth/service.py:345-380`），并发可让同一 refresh token 换出两套 token（重放窗口）。
- ✅ 已核实：写端点 RBAC 全覆盖（自动扫描 `modules/*/router.py`，未加装饰器的 13 个写端点均为自身作用域：登录/登出/改密/已读/AI chat，且 AI 有 tool 四关）；无 `v-html`；未发现 SQL 拼接；`PERMISSION_CHECK_BYPASS` 默认 False；Redis 生产强制密码。
- ⚠️ token 存 `localStorage`（XSS 后可被窃取），当前无 v-html，风险可控，暂不改造（03 D 类）。
- ⚠️ 管理操作审计：除 AI `record_audit` 与卡流水外无通用后台操作审计 [P2]。

## 维度七：测试与工程交付

| 项 | 判断 |
|----|------|
| 核心业务正确性证明 | ✅ 最强的一环：并发/幂等/改期/卡推荐均有真实 PG 集成测试 |
| 缺口 | ❌ 无跨租户读取测试（S-1 未被发现即证明）；❌ 定时任务失败路径测试缺（C-1）；❌ 批量排课并发（A-01）；❌ AI confirm HTTP 流程；❌ 非最后名额的并发预约（C-2）；❌ 前端零自动化测试 |
| CI | ⚠️ integration 存量 4 项 deselect（`ci.yml:70-90`）；部署前无"CI 通过"门控 [待确认] |
| 部署 | ⚠️ 先起新容器再 `alembic upgrade`（`deploy.yml:158-205`）→ 新代码短暂跑在旧 schema；`pnpm install --no-frozen-lockfile`（:125）构建不可复现 |
| Docker | ⚠️ 单阶段、root 用户、含 build-essential、无 HEALTHCHECK（`apps/api/Dockerfile`） |
| 备份 | ❌ 无 |

## 维度八：前端与业务体验

| 项 | 判断 | 证据 |
|----|------|------|
| API 规范 | ✅ 统一走 api-client / `src/api/index.ts`；唯一 `fetch` 为 SSE 流（有注释说明原因） | `admin-web/src/utils/notify.ts:9-212` |
| 小程序兼容 | ✅ 未发现 localStorage/window/EventSource | grep 结果 |
| **刷新并发** | ❌ web 端无 single-flight：多个请求同时 401 → 并发 refresh；后端轮换拉黑旧 refresh → 第二个失败 → `clearAuth()` 跳登录 | `packages/api-client/src/index.ts:63-88` |
| 权限控制 | ⚠️ admin-web 未发现按钮级/路由级权限指令，依赖后端 403 [待确认 是否有意] | `admin-web/src/router` |
| WS token | ⚠️ 小程序 WS token 走 query string（平台限制），需确保 nginx 不记录 query | `miniapp/src/api/notify.ts:116` |
| 可维护性 | ⚠️ 11 个文件 >1000 行（`admin-web/views/membership/index.vue` 1957 等） | `wc -l` |
| 残留 | ⚠️ `student-web/src/mock/*` 无引用；2 处 TODO | grep |
| 产品缺口 | 订单/支付未接入（已知，CLAUDE.md §10.1）；教师课时费/多门店/候补等传统能力缺失（竞品高频） | 见 agent-upgrade/02 |
