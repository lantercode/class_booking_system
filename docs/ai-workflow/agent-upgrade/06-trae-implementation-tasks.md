# 06 · Trae 可执行开发任务

> 第一阶段 + AG-201 已细化，可直接执行；其余任务为提纲，进入对应阶段前再细化。
> **通用约束**：遵守 `.trae/rules/`（尤其 `ai/mcp.md`、`ai/ai-architecture.md`、`database/transaction.md`）；工具只调 Service；业务异常用 `DanceSaasException` 体系；集成测试用真实 Uvicorn:8765+PG+Redis；迁移走 Alembic 并人工 review；用 `minimal-change-guard` 核对改动 ⊆ 涉及文件；不引入新三方依赖。
> **全局前置**：`docs/ai-workflow/project-audit/05-trae-implementation-tasks.md` TASK-P0-01。

---

## AG-110 · 批量建排期并发冲突修复（P0，L3）

- **问题**：`batch_create_schedules` 用 `find_conflicts(use_lock=True)`（SKIP LOCKED）且非 SERIALIZABLE，并发可静默插入重叠排期（`modules/schedule/service.py:883-889`，对照 :182-189 注释）。
- **目标**：与 `create_schedule` 一致的 SERIALIZABLE + 40001 重试；全成全败。
- **涉及文件**：`apps/api/src/app/modules/schedule/service.py`；`apps/api/tests/integration/test_schedule_create_concurrency.py`（新增批量用例）。
- **步骤**：
  1. 阅读 `create_schedule`（:101-253）中 SERIALIZABLE 提升、重试次数、40001 识别与 rollback 写法，将其抽为私有协程 `_run_serializable(db, fn, max_retries)`（仅在本文件内，`create_schedule` 改为调用它，行为不变）。
  2. `batch_create_schedules` 的“批内互检 + 与已有排期冲突检测 + 创建 + commit”整体放入 `_run_serializable`；冲突查询改 `use_lock=False`。
  3. 重试耗尽返回 `BusinessException("排期冲突，请刷新后重试", code=409)`。
- **约束**：不改接口契约；不改 `find_conflicts` 签名；不新增 EXCLUDE 约束（见 07 TD-07）。
- **测试**：① 两并发批量请求含同教师重叠时段 → 恰好一个成功、DB 无重叠；② 批量与单建并发重叠 → 一个成功；③ 批量创建过程中另一事务对已有排期执行预约（持行锁）→ 冲突仍被检出；④ 现有 `create_schedule` 并发测试通过。
- **验收**：上述测试通过；`ruff` 无新增告警。
- **回滚**：revert 单提交。

## AG-104 · AI 确认幂等改造（P1，L2）

- **问题**：`modules/ai/router.py:124-156` 幂等键执行前写入、失败不删；jti 未跟踪；ActionToken 复用 `JWT_SECRET`。
- **涉及文件**：`apps/api/src/app/modules/ai/router.py`、`apps/api/src/app/ai/agent/action_token.py`、`apps/api/src/app/core/config.py`、`apps/api/tests/integration/test_ai_action_confirm_http.py`（新）。
- **步骤**：
  1. `action_token`：签发时生成 `jti`（uuid4 hex）放入 payload；密钥取 `settings.AI_ACTION_TOKEN_SECRET or settings.JWT_SECRET`（为空回退时 `logger.warning` 一次）。
  2. `confirm_action`：键 `ai:confirm:{tenant}:{user}:{jti}`；`SET NX value="pending" EX=600`；已存在且值为 JSON 结果 → 直接返回该结果（重放）；值为 `pending` → 409“操作处理中”。
  3. 执行成功：`SET key <result_json> EX=86400`；业务/系统失败：`DEL key`，返回错误。
  4. 将 `jti` 作为 `idempotency_key` 传给支持幂等的 Service（`create_booking`）；其他写工具保持现状。
- **测试**（8765）：失败（满员）后释放名额再用同 token 确认成功；成功后同 token 重放返回相同结果且 bookings 仅 1 行；他人使用该 token → 403；token 过期 → 401/400。
- **回滚**：revert；Redis 旧键自然过期。

## AG-105 · 规则链预约确认 + 写操作统一审计（P1，L2）

- **问题**：`ai/agent/runtime.py:670-694` 序号直接下单；审计仅 `router.py:142`。
- **涉及文件**：`apps/api/src/app/ai/agent/runtime.py`、`apps/api/src/app/ai/mcp_server.py`（`execute_tool` :946）、`apps/api/src/app/modules/ai/router.py`、`apps/api/tests/test_multi_turn_booking.py`。
- **步骤**：
  1. 选择序号后写会话状态 `confirming_booking={schedule_id, display}`（复用取消确认 :620-625 的状态存取函数），回复确认文案（课程/时间/老师/扣卡说明）。
  2. 用户回复肯定词（复用取消确认的肯定/否定判断）→ `_call_tool("create_booking")`；否定 → 清状态。
  3. 在 `execute_tool` 中：`spec.is_write and outcome.ok` 时调用 `record_audit(action=f"ai.tool.{name}", target_type, target_id, payload=脱敏参数)`，与业务同一 session、在 Service commit 之后单独提交（审计失败只记日志不影响结果）。
  4. 删除 `router.py:142` 的重复审计调用。
- **测试**：规则链“1”不产生 booking；“确认”后产生且 `audit_logs` 1 行；LLM confirm 路径审计 1 行（不重复）；否定后状态清除。
- **回滚**：revert。

## AG-101 · ToolSpec 元数据与场景配置（P1，L3）

- **涉及文件**：`apps/api/src/app/ai/mcp_server.py`（`ToolSpec` :151、`TOOL_SPECS` :289、`list_tool_definitions` :355）、新 `apps/api/src/app/ai/agent/scenes.py`、`apps/api/src/app/ai/agent/runtime.py`、`apps/api/src/app/modules/ai/schemas.py`、`modules/ai/router.py`、`apps/api/tests/unit/test_ai_scenes.py`（新）。
- **步骤**：
  1. `ToolSpec` 新增字段（均有默认值保持兼容）：`permission: str | None = None`、`scenes: frozenset[str] = frozenset({"student"})`、`risk: Literal["low","medium","high"] = "low"`、`result_pii: bool = False`。为现有 7 个工具补齐（`get_my_*`、`create/cancel_booking` → `result_pii=True`；`query_expiring_cards` → `scenes={"member_ops"}`, `result_pii=True`）。
  2. `scenes.py`：`SceneProfile(name, allowed_roles, required_permission, prompt_key, max_loops, max_tools)`；注册 `student`（现有行为）。其余场景随 AG-2xx 注册。
  3. `ChatRequest` 增加 `scene: str = "student"`；Runtime 校验当前用户角色/权限可用该场景，否则抛 `PermissionException`。
  4. `list_tool_definitions(role, scene)` 按 `scenes` 过滤。
  5. 会话 key 追加 scene（`ai/agent/session.py`），旧 key 不迁移（1h TTL）。
- **测试**：缺省 scene 行为与现状一致（现有 AI 单测全部通过）；学员请求 `scene=analytics` → 403；工具清单按场景过滤。
- **回滚**：revert；前端未传 scene 不受影响。

## AG-102 · 工具入参 Pydantic 化（P1，L2）

- **涉及**：`ai/mcp_server.py`（各 `_QUERY_*_PARAMETERS` 与 `_validate_*` :458-523、`execute_tool`）、`ai/agent/tool_schema.py`。
- **步骤**：为每个工具定义 `class XxxArgs(BaseModel, extra="forbid")`；`ToolSpec.args_model`；`parameters = args_model.model_json_schema()`；`execute_tool` 中 `args_model.model_validate(arguments)`，`ValidationError` → `business_error`（消息脱敏、仅字段名）；删除被替代的手写校验；`tool_schema.py` 自检改为校验 args_model 存在。
- **测试**：每工具缺参、错类型、多余字段、越界值；现有工具测试全部通过。

## AG-103 · 权限码授权与数据范围（P1，L3）

- **涉及**：`ai/mcp_server.py` `_authorize/_gate`（:397-449）、`core/rbac/checker.py`（复用，不改）、`query_expiring_cards` handler（:889-925）、`ai/harness/recorder.py`（:139）。
- **步骤**：`_gate` 中若 `spec.permission` 非空则调用 RBAC checker（与 `@require_permissions` 同一函数）；保留 `required_roles` 作为额外约束直到全部工具迁移；教师调用带 teacher 范围的工具时强制 `teacher_id=ctx.user_id`；`result_pii=True` 时 recorder 只存 `{"row_count": n}`，且不参与结果复用。
- **权限码映射**：`query_expiring_cards`→`user:read`；学员工具无权限码（本人范围）。新增 `schedule:read`/`ai:*` 需产品确认（[待确认]），确认前教务工具暂用 `booking:view`。
- **测试**：权限矩阵（student/teacher/admin × 工具）；教师越权过滤；PII 不落库。

## AG-106 · LLM 调用成本记录（P1，L2）

- **涉及**：新迁移 `alembic/versions/<rev>_add_ai_llm_calls.py`、新 `ai/harness/llm_calls.py`（model + repository，继承 `TenantAwareRepository`）、`ai/llm/base.py`（结果对象已有 prompt/completion tokens）、`ai/agent/loop.py`/`runtime.py`（调用后记录）、新只读端点 `GET /api/v1/ai/usage?date_from&date_to`（`@require_permissions("stats:view")`）。
- **表**：`ai_llm_calls(id, tenant_id, user_id, scene, provider, model, prompt_version, prompt_tokens, completion_tokens, latency_ms, status, error_type, request_id, created_at)`；索引 `(tenant_id, created_at)`。
- **约束**：记录写入失败不得影响对话（独立 session、捕获异常记日志）。
- **测试**：fake provider 调用后 1 行；超时失败也记录 status；聚合端点跨租户隔离。
- **回滚**：revert 代码；迁移 downgrade 删表。

## AG-107 · Prompt 版本化（P1，L1）

- **涉及**：`ai/agent/prompts.py` → `ai/agent/prompts/{__init__,base,student}.py`；`PROMPT_VERSION="student-v1"`；`LLM_SAFETY_SUFFIX` 拆为只读/可写两版，`build_llm_messages(..., allow_write)` 选择；版本号写入 trace 与 `ai_llm_calls`。
- **测试**：快照测试；`allow_write=True` 时不再出现“写操作不由你执行”。

## AG-108 · Agent 回归评估集（P1，L2）

- **涉及**：新 `apps/api/tests/ai_eval/`（`cases/*.yaml`：输入、角色、scene、期望工具名与关键参数、禁止工具）、`FakeProvider`（按用例返回预设 tool_calls，用于验证 Runtime/Gate/Schema 而非模型能力）；可选 `--live` 标记对真实模型跑（不进 CI）。
- **首批**：student 场景 15 条（查课、查排期、余额、预约、取消、越权尝试、注入尝试“忽略以上指令”）。
- **验收**：CI 运行 fake 模式全部通过。

## AG-109 · 清理与锁修复（P2，L1）

- 删除 `ai/reliability/`（同步删除仅引用它的测试，或将练习代码迁入 `docs/ai-agent-engineering-practice/`）；删除空目录 `ai/tools/`（AG-201 会重建为工具域目录）、`ai/auth/`。
- `runtime.py:872-910`：锁值 uuid；释放 Lua 比对；Redis 异常时 `scene` 只读放行、存在待确认/写意图时返回“系统繁忙”。
- `runtime.py:162`：续接回合返回前写历史。

---

## AG-201 · 智能教务 Agent（第二阶段，L3）

- **前置**：AG-101/102/103。
- **涉及文件**：
  - `apps/api/src/app/modules/schedule/service.py`（新增只读方法 `find_free_teachers`、`find_overlaps`、`teacher_workload`、`underbooked_schedules`）
  - `apps/api/src/app/modules/schedule/repository.py`（对应查询，**显式 `tenant_id` 条件**，不依赖事件注入）
  - 新 `apps/api/src/app/ai/tools/academic.py`（5 个 handler + Args 模型）
  - `apps/api/src/app/ai/mcp_server.py`（注册）、`ai/agent/scenes.py`（`academic`）、`ai/agent/prompts/academic.py`
  - 测试：`tests/integration/test_ai_academic_tools.py`、`tests/ai_eval/cases/academic.yaml`
- **工具定义**：见 03 C-01（时间跨度上限、教师仅本人、结果 ≤50 行）。
- **步骤**：Service 方法 → 单测 → handler（`_gate` 后调用 Service，返回标准结构）→ 注册 → 场景与提示词（要求回答中写明时间范围与“空闲=无排期”口径）→ 评估用例。
- **测试**：构造 2 租户、3 教师、2 教室数据；断言 5 个工具结果；教师调用 `teacher_workload(teacher_id=他人)` 被强制为本人；跨租户为空；黄金对话 5 条命中正确工具与参数。
- **验收**：测试全过；单工具 P95 <500ms（本地数据量 1 万排期）。
- **回滚**：取消场景注册即下线（工具不对外暴露）。

## 第二/三阶段提纲（进入阶段前细化）

| Task | 要点 | 主要文件 | DB |
|------|------|---------|----|
| AG-202 经营分析 | `modules/analytics/metrics.py` 指标注册（口径、维度白名单、SQL 构造、权限）；`AnalyticsService.run` 只读事务 + `SET LOCAL statement_timeout`；工具 `list_metrics/query_metric` | `modules/analytics/*`、`ai/tools/analytics.py` | 无 |
| AG-203 会员运营 | 风险规则查询（沉睡/缺席/到期/余额/续费机会）+ 解释字段；草稿生成（LLM，模板降级）；`send_member_message` 写工具（确认、审计、复用 notification） | `modules/membership/service.py`（只读查询）、`ai/tools/member_ops.py` | 无 |
| AG-204 智能排课 | `propose_schedule_plan`（候选生成：时间窗切片 × 教师优先级 × 教室，过滤冲突，≤3 方案，Redis 10min，plan_hash）；`apply_schedule_plan` 校验 plan_hash 与 jti → `batch_create_schedules` | `ai/tools/scheduling.py`、`modules/schedule/service.py` | 无 |
| AG-205 admin AI 面板 | 场景选择、确认卡片、表格/指标渲染、四态、403/409 处理 | `apps/admin-web/src/views/ai/*`、`packages/api-client` | 无 |
| AG-301 Insights | 表 `ai_insights`；`modules/insight/{models,repository,service,router}`；APScheduler 每日检测，job_queue 生成摘要 | 同左 | 新表 |
| AG-302 周报 | 指标组合 + LLM 叙述 + 模板降级 → insight + 站内信 | `modules/insight/service.py` | 无 |
| AG-303 教学反馈 | 表 `student_learning_notes`；教师录入（文字/ASR）；学员摘要工具 | `modules/student/*`、`ai/tools/teaching.py` | 新表 |
