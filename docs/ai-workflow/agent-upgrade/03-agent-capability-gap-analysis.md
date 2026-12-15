# 03 · Agent 能力差距分析与升级建议

> 标记：[事实] 代码追踪确认 ｜ [推测] ｜ [待确认]。编号 A=必须修复、B=优先优化、C=新增能力、D=暂缓。
> 依赖的平台级修复见 `docs/ai-workflow/project-audit/05-trae-implementation-tasks.md`（TASK-P0-01 token 类型隔离为所有 Agent 工作的前置）。

## 1. Runtime 工程能力逐项判定

| # | 能力 | 判定 | 证据 / 差距 |
|---|------|------|------------|
| 1 | AgentLoop 多轮工具调用 | ✅ | `ai/agent/loop.py:97-230`，≤4 轮 |
| 2 | 参数校验 | 🟡 | 仅键白名单 + handler 手写校验；无 Schema 级 required/type（`mcp_server.py:941`）→ B-01 |
| 3 | 工具白名单与权限 | 🟡 | 按角色过滤清单（`:355`）与 `_gate`；非 RBAC 权限码（`:397-410`）→ A-04 |
| 4 | 最大调用次数/超时 | ✅ | `loop.py:35,115-155`；6s/15s |
| 5 | 失败重试策略 | ✅ | provider 指数退避（`openai_compat.py:119-142`）；只读工具重试 1 次，写不重试（`loop.py:189,227`） |
| 6 | 工具结果标准化 | 🟡 | `ToolOutcome` 三态 + `_safe_cell`；无统一行数上限/截断标识 → B-05 |
| 7 | 多轮上下文管理 | ✅ | Redis 20 条/1h，LLM 6 条/2000 字（`session.py`、`prompts.py:157`）；待确认续接回合不写历史（`runtime.py:162`）→ B-06 |
| 8 | 会话记忆与业务数据分离 | ✅ | 业务数据只经工具；会话只存消息与状态 |
| 9 | ActionToken 确认 | ✅ | `action_token.py:39-92`；未跟踪 jti、复用 JWT_SECRET → A-02 |
| 10 | 高风险写二次确认 | 🟡 | LLM 链 ✅；规则链预约无确认（`runtime.py:670-694`）→ A-03 |
| 11 | 多租户隔离 | ✅（依赖平台修复） | `_gate` 校验 ContextVar 租户与用户归属（`mcp_server.py:425-449`）；平台层 token 类型漏洞见 project-audit S-1 |
| 12 | RBAC 工具级授权 | 🟡 | 角色码 → A-04 |
| 13 | 工具执行审计 | 🟡 | `tool_executions` 全量；`audit_logs` 仅 confirm 写入（`modules/ai/router.py:142`）→ A-03 |
| 14 | Token/成本统计 | 🟡 | 仅日志（`openai_compat.py:147-152`）→ B-02 |
| 15 | 流式输出 | ❌ | `stream: False`（`openai_compat.py:94`）→ C-07（暂不优先） |
| 16 | 执行过程可观测 | 🟡 | `ai_chat_trace` 日志 + `tool_executions`；无 request_id 关联、无 LLM 调用表 → B-02/B-07 |

## 2. 组件职责是否清晰

| 组件 | 实际职责 | 判定 |
|------|---------|------|
| AgentRuntime | 会话锁、分流、规则链、待确认态、trace（1058 行，职责偏多） | 🟡 规则链可拆为 `rule_chain.py`，非必须 |
| AgentLoop | LLM 多轮工具循环 | ✅ 清晰 |
| Harness（`ai/harness`） | 工具执行记录与结果复用 | ✅ 清晰 |
| `ai/reliability/*` | outbox / retry_policy / task_state / tool_execution（学习代码） | ❌ **与 Harness、job_queue 职责重叠**；模型 `ai_outbox_event`/`ai_processed_event`/`ai_tool_execution_record` 无 Alembic 迁移 → B-08 删除 |
| Task（`modules/task` job_queue + JobWorker） | 持久化异步任务 | ✅ 清晰；应作为唯一异步执行设施 |
| Workflow | 不存在 | ✅ 不需要独立引擎；用 job 类型 + insight 状态表达（07 TD-04） |
| APScheduler | 周期触发 | ✅ |

**结论**：单 Agent + 工具体系 + job_queue 足以覆盖六个场景；不需要多 Agent。

---

## 3. A 类 · 必须修复

### A-01 批量排课并发冲突检测失效（智能排课前置）
- **现状/证据** [事实]：`ScheduleService.batch_create_schedules`（`modules/schedule/service.py:809` 起）在默认隔离级别下以 `find_conflicts(use_lock=True)`（:883-889）检测冲突，`use_lock=True` 即 `FOR UPDATE SKIP LOCKED`（`schedule/repository.py:201-212`）。同文件 `create_schedule` 的注释（:182-189）明确指出该写法会跳过被预约/取消事务锁住的真实冲突行、且对并发插入无谓词保护，“将静默插入重叠排期”。
- **问题**：并发批量建排期（或批量与单建并发、与预约并发）可产生教师/教室时间重叠。
- **业务价值**：排课 Agent 的执行阶段必然调用批量接口；不修复则 Agent 放大现有缺陷。
- **方案**：复用 `create_schedule` 的 SERIALIZABLE + 40001 重试模式包装整个批量；冲突查询 `use_lock=False`。长期可评估 `btree_gist` EXCLUDE 约束（07 TD-07）。
- **涉及**：`modules/schedule/service.py`、`tests/integration/test_schedule_create_concurrency.py`（扩展批量用例）。
- **DB 变更**：无（长期方案需迁移）。
- **测试**：两个并发批量请求包含同教师重叠时段 → 只有一个成功；批量与预约并发时冲突仍被检出。
- **成本**：低｜**风险**：SERIALIZABLE 重试提高失败率，需限制重试次数并返回友好错误｜**优先级**：P0（Agent 4 前置）

### A-02 AI 确认幂等：失败不释放、jti 未跟踪
- **证据**：`modules/ai/router.py:124-156`（执行前 NX 24h，失败不删）；`action_token.py` 无 jti 存储。
- **方案**：幂等键改为 `ai:confirm:{jti}`，状态 `pending→done/failed`；失败删除允许重试；成功重放返回缓存结果；`jti` 透传为业务 `idempotency_key`。ActionToken 改用独立密钥 `AI_ACTION_TOKEN_SECRET`（缺省回退并告警）。
- **测试**：失败后重试成功；成功后重放不重复创建；不同用户重放 403。
- **成本**：低｜**优先级**：P1

### A-03 规则链写操作无确认、写操作审计不全
- **证据**：`runtime.py:670-694` 选择序号即 `create_booking`；规则链与 `_call_tool` 写路径不调 `record_audit`。
- **方案**：增加 `confirming_booking` 状态（复用取消的确认模式 :620-625）；在 `execute_tool` 统一对 `is_write=True` 成功结果写 `audit_logs`（一处收口，覆盖规则链、LLM 确认、未来写工具）。
- **测试**：规则链“1”后不写库，“确认”后写库且有审计；LLM 确认路径审计不重复。
- **成本**：低｜**优先级**：P1

### A-04 工具授权改为 RBAC 权限码 + 数据范围 + PII
- **证据**：`_authorize` 比较角色码（`mcp_server.py:397-410`）；`query_expiring_cards` 教师可查全租户（:343-348, 889-925）；结果原文入 `tool_executions.result_text`（`harness/recorder.py:139`）。
- **方案**：`ToolSpec` 增加 `permission`（复用现有权限码 `stats:view`、`schedule:create`、`booking:view`、`user:read`）与 `result_pii`；`_gate` 调用 `core/rbac` checker；教师范围工具强制 `teacher_id=ctx.user_id`；`result_pii=True` 时只存摘要与行数。
- **DB**：无（如需新权限码如 `ai:analytics`，走种子/迁移，[待确认]）。
- **测试**：无权限码 → business_error 403；教师查他人数据被过滤；PII 工具结果不落原文。
- **成本**：中｜**风险**：权限码映射错误导致功能不可用，需矩阵测试｜**优先级**：P1

### A-05 会话锁 fail-open、锁值恒定
- **证据**：`runtime.py:872-910`。
- **方案**：锁值 uuid，Lua 比对释放；Redis 异常时只读场景放行、写/确认路径拒绝。
- **成本**：低｜**优先级**：P2

## 4. B 类 · 优先优化（已有能力工程化）

| ID | 现状 → 问题 | 方案 | 涉及文件 | DB | 测试 | 成本 | 优先级 |
|----|------------|------|---------|----|------|------|-------|
| B-01 | 键白名单，缺参 TypeError 记 system_error | 每个工具入参定义为 Pydantic v2 模型（已是直接依赖），`parameters` 由 `model_json_schema()` 生成（单一事实源，替代手写 Schema + `_validate_*`）；`execute_tool` 前 `model_validate`，失败返回 business_error 400。不新增 `jsonschema` 直接依赖（目前仅为间接依赖） | `ai/mcp_server.py`、`ai/agent/tool_schema.py` | 无 | 每工具缺参/错类型用例 | 低 | P1 |
| B-02 | token 只打日志 | 新表 `ai_llm_calls`；provider 返回 usage 后由 Runtime 写入；按租户/日聚合查询（admin 只读端点） | `ai/llm/openai_compat.py`、`ai/agent/runtime.py`、新 `ai/harness/llm_calls.py`、迁移 | 新表 | LLM 调用后行数+1、字段正确；失败调用也记录 | 低 | P1 |
| B-03 | 提示词常量、写开关不一致（`prompts.py:20,40,102`） | `ai/agent/prompts/` 按场景拆文件，带 `PROMPT_VERSION`；安全后缀按 `allow_write` 选择；版本写入 trace/ai_llm_calls | `ai/agent/prompts.py` | 无 | 快照测试 | 低 | P1 |
| B-04 | 工具无场景/风险元数据 | `ToolSpec` 增加 `permission/scenes/risk/result_pii`；新增 `ai/agent/scenes.py` SceneProfile；`/ai/chat` 增加可选 `scene`（缺省 student，兼容） | `ai/mcp_server.py`、`ai/agent/runtime.py`、`modules/ai/schemas.py` | 无 | 场景越权 403；缺省行为不变 | 中 | P1 |
| B-05 | 无统一截断 | 工具返回 `{items,total,truncated}`，上限 50 行 | `ai/mcp_server.py` | 无 | 超限截断 | 低 | P1 |
| B-06 | 续接回合不写历史；会话未区分场景 | `runtime.py:162` 前写历史；session key 加 scene | `ai/agent/runtime.py`、`session.py` | 无 | 多轮回放 | 低 | P2 |
| B-07 | trace 无 request_id | 依赖 project-audit O-1；`tool_executions` 加 `scene/request_id` | `ai/harness/*`、迁移 | 加列 | — | 低 | P2 |
| B-08 | `ai/reliability` 与 Harness/job_queue 重叠且无迁移；空目录；RAG stub | 删除 reliability（测试同步移除或迁到 docs 练习目录）；删空目录；RAG 保留 stub 但标注 | `ai/reliability/`、`tests/` | 无 | 全量测试通过 | 低 | P2 |
| B-09 | confirm 无 HTTP 测试；无 Agent 回归评估 | 8765 集成测试；新增 `tests/ai_eval/` 黄金对话集（意图→期望工具与参数），LLM 关闭时用 fake provider 回放 | `tests/` | 无 | CI 运行 | 中 | P1 |

## 5. C 类 · 新增 Agent 场景

### C-01 智能教务（Scene `academic`）— **数据完全具备**

| 工具 | 权限码 | 参数 Schema（要点） | 数据来源 | 结果解释 |
|------|--------|--------------------|---------|---------|
| `list_schedules_admin` | `schedule:read`¹ | `date_from`、`date_to`（≤31 天）、`teacher_id?`、`classroom_id?`、`course_id?`、`status?` enum | `ScheduleService.list_schedules`（:655） | 按日分组，含已约/容量 |
| `find_free_teachers` | `schedule:read` | `start_at`、`end_at`（≤12h）、`specialty?` | 教师列表 − `find_conflicts` 命中 | 明示“空闲=无排期，非可用时段” |
| `find_room_conflicts` | `schedule:read` | `date_from`、`date_to`（≤31 天）、`classroom_id?` | 新增 `ScheduleRepository.find_overlaps`（自连接，tenant 显式条件） | 冲突对列表；正常应为空，非空即数据异常 |
| `teacher_workload` | `schedule:read`；教师仅本人 | `teacher_id?`、`period` enum(this_week/last_week/this_month/custom)、`date_from/to?` | 聚合排期数、课时分钟、取消数 | 与平均值对比 |
| `underbooked_schedules` | `schedule:read` | `date_from`、`date_to`、`threshold_ratio?`(0-1) 或使用课程类型 `min_students` | 排期 booked_count vs min_students/capacity | 标注距开课时间与自动取消截止 |

¹ `schedule:read` 当前不存在（现有 `schedule:create/update/cancel/delete`），[待确认] 新增或复用 `booking:view`。
- 涉及：新 `ai/tools/academic.py`（handler，经 Service）、`modules/schedule/service.py`（新增只读方法）、`ai/mcp_server.py` 注册。
- 测试：每工具单测 + 跨租户隔离 + 教师范围；黄金对话 5 条（对应需求列出的 5 个问题）。
- 成本：中｜优先级：**第二阶段首个**

### C-02 经营分析（Scene `analytics`）— 指标注册表
- 设计见 04 §4.1。工具：`list_metrics()`、`query_metric(metric, group_by?, period, date_from?, date_to?, filters?, limit≤50)`。
- 安全：LLM 不接触 SQL；只读事务 + `statement_timeout`；时间跨度 ≤366 天；`tenant_id` 显式条件（不依赖事件注入）；权限 `stats:view`。
- 首批 8 个指标（04 §4.1）；营收估算标注口径；**校区对比不提供**（无模型）。
- 涉及：新 `modules/analytics/{service.py,metrics.py,schemas.py}`（Service 层，供 Agent 与未来报表页复用）、`ai/tools/analytics.py`。
- 测试：每指标用构造数据断言数值；跨租户；超时与跨度限制；注入尝试（非法 metric/group_by）被拒。
- 成本：中｜优先级：第二阶段

### C-03 会员运营（Scene `member_ops`）
| 规则（确定性） | 数据 | 现状 |
|---------------|------|------|
| 即将到期（N 天） | `membership_cards.expire_at` | ✅ 已有 `list_renewal_alerts` |
| 课时不足（剩余 ≤ N） | `total_credits-used_credits` | ✅ 同上 |
| 沉睡会员（有效卡但 N 天无 COMPLETED/CHECKED_IN） | bookings + cards | 新增查询 |
| 连续缺席（最近 K 次 NO_SHOW ≥ M） | bookings.status=5 | 新增查询 |
| 活跃度分层（近 30 天出勤次数分档） | bookings | 新增查询 |
| 续费机会 = 到期/余额不足 ∧ 近 30 天活跃 | 组合 | 新增 |
- 工具：`list_member_risks(type, days?, limit)`、`member_activity_summary(student_id)`、`draft_member_message(student_id, purpose)`（只生成草稿）、`send_member_message`（写，确认后经 `notification` 站内信）。
- “流失风险”采用**可解释规则评分**（缺席、间隔、余额、到期加权），不训练模型（07 TD-06）。
- 成本：中｜优先级：第二阶段

### C-04 智能排课（Scene `scheduling`）
- 链路与一致性见 04 §4.2；前置 A-01。
- 约束：教师/教室时间不重叠（硬）；排期在未来；时长 15–240 分钟；课程存在且启用；教室容量 ≥ 课程默认容量（硬，若有字段 [待确认]）；优先教师（软）；教师专长匹配课程类别（软，`teacher_profiles.specialties`）；教师工作时段（无数据，暂不支持）。
- 工具：`propose_schedule_plan`（只读，生成 ≤3 方案存 Redis 10min）、`apply_schedule_plan`（写，high 风险，必须确认，调用 `batch_create_schedules` 原子执行，`idempotency_key=jti`）。
- 失败处理：执行时冲突 → 事务回滚（无需补偿）→ 返回冲突明细并允许重新生成方案。
- 成本：中高｜优先级：第二阶段末

### C-05 主动运营（Insights + 周报）
- 设计见 04 §4.3；新表 `ai_insights`；新 `modules/insight/`（service/repository/router）。
- 首批检测：会员风险（C-03 规则）、低预约排期（C-01）、教师排课异常（周课时 0 或超阈值）、预约率环比下降 >X%（C-02 指标）。
- 周报：每周一按租户 `query_metric` 组合 → LLM 叙述（失败退模板）→ insight(type=weekly_report) + 站内信。
- 端点：`GET /ai/insights`、`PATCH /ai/insights/{id}`（ack/done/dismiss），权限 `stats:view`。
- 成本：中｜优先级：第三阶段（会员风险检测可提前到第二阶段）

### C-06 教学服务（Scene `teaching`）
| 能力 | 现在可做 | 需新增数据 | 需视觉模型 |
|------|---------|-----------|-----------|
| 出勤分析 / 历史记录查询 | ✅（bookings 状态） | — | — |
| 学习进度总结 | 🟡 仅出勤与课程类型维度 | 课程大纲/阶段 | — |
| 教师教学反馈 | — | `student_learning_notes`（教师文字/语音转写，复用 ASR） | — |
| 课后学习建议 | LLM 基于反馈记录生成，需人工审阅 | 同上 | — |
| 动作分析/陪练 | — | 视频存储、样本库 | ✅ 姿态估计 + 序列比对（暂缓，D 类） |
- 成本：出勤分析低；反馈记录中；视觉高｜优先级：出勤分析第二阶段附带，其余第三阶段

### C-07 流式输出
- 管理端分析类回答较长时有价值；需 `/ai/chat/stream` SSE + 前端渲染。当前 Capability Gate 明确非流式，**待 C-02 上线并收集延迟数据后决定**。优先级 P3。

## 6. D 类 · 暂缓

| 能力 | 理由 | 重新评估条件 |
|------|------|-------------|
| 多 Agent 协作框架 | 场景配置即可隔离工具与提示词；多 Agent 增加延迟与调试成本 | 单场景工具 >20 且需要跨域规划 |
| Text-to-SQL | 无法保证租户隔离与性能 | 不建议 |
| 向量数据库 / RAG | 静态知识量小；租户规则可通过 `get_tenant_rules` 工具读取配置 | 有帮助文档/FAQ 内容积累 |
| 长期记忆 | 业务事实已在 PG；偏好数据少 | 有明确个性化需求 |
| 工作流引擎（Temporal 等）/ MQ | 流程 ≤3 步，量小；job_queue 已有重试与幂等 | 跨服务长事务出现 |
| AI 舞蹈动作识别陪练 | 需视频管线、模型、样本库、算力，竞品依赖硬件 | 有少儿/考级客户明确付费意愿 |
| 约束求解器自动排课（OR-Tools） | 目标是辅助排课而非全局排课；规则枚举候选足够 | 排课规模 >200 节/周且有教师时段数据 |
| 全自动营销发券 | 无营销模块；自动发送有误发风险 | 营销模块建成后 |
| 校区对比分析 | 无门店模型 | 多门店模型落地 |
| 精确营收分析 | 卡无实付金额，订单未接入 | 订单/价格快照落地 |
