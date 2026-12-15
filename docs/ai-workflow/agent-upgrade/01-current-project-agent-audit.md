# 01 · 当前项目 Agent 实现现状审计

> 日期：2026-12-14 ｜ 基线：`0e1d447` ｜ 只读审查，未运行服务
> 状态标记：✅ 已实现（有代码证据）｜ 🟡 部分实现 ｜ 📐 仅接口/设计 ｜ ❌ 未实现 ｜ ❓ 无法验证
> 通用工程问题（认证、租户、定时任务事务等）见 `docs/ai-workflow/project-audit/`，本文只引用不复述。

## 1. 成熟度结论

**当前定位：面向学员的“问答 + 自助预约”单 Agent，工程骨架扎实，业务覆盖很窄。**

| 维度 | 评级 | 说明 |
|------|------|------|
| Runtime 工程骨架 | ★★★★☆ | 循环上限、超时预算、重试退避、ActionToken、Tool 四关、执行记录均已落地 |
| 业务覆盖 | ★☆☆☆☆ | 7 个工具，6 个面向学员本人；**无教务、经营、排课、教学域工具** |
| 生产启用度 | ★★☆☆☆ | `AI_LLM_ENABLED=False` 默认，生产走**规则链**；LLM 链按租户白名单灰度 |
| 可观测/成本 | ★★☆☆☆ | `tool_executions` 表 + 日志 trace；token 仅打日志，无成本统计 |
| 主动能力 | ★★☆☆☆ | 续费预警定时任务已实现（规则筛选 + LLM/模板话术 + 站内信），其余为空白 |

## 2. 组件清单

| 组件 | 文件 | 状态 | 职责 |
|------|------|------|------|
| HTTP 入口 | `modules/ai/router.py`（`chat` :75、`confirm_action` :101、`clear_history`） | ✅ | 鉴权、构造 Runtime、确认写操作 |
| AgentRuntime | `ai/agent/runtime.py`（1058 行，`AgentRuntime.chat` :112） | ✅ | 会话锁、规则/LLM 分流、待确认态、trace |
| IntentRecognizer | `ai/agent/intent.py:80` | ✅ | 关键词/正则意图（规则链） |
| AgentLoop | `ai/agent/loop.py:97` | ✅ | LLM 多轮工具调用循环 |
| LLM Provider | `ai/llm/openai_compat.py:82`、`ai/llm/factory.py:31` | ✅ | OpenAI 兼容（火山方舟），多 Provider 配置、租户级启用 |
| Prompt | `ai/agent/prompts.py`（`SYSTEM_PROMPT`、`LLM_SAFETY_SUFFIX`、`build_llm_messages` :124） | 🟡 | 代码内常量，无版本管理 |
| 会话 | `ai/agent/session.py`（Redis `ai:session:user_{id}:{sid}`，20 条/1h） | ✅ | 短期对话历史 + 待确认状态 |
| 工具注册 | `ai/mcp_server.py` `TOOL_SPECS` :289-350、`ToolSpec` :151 | ✅ | 单一事实源，`required_roles`/`is_write`/JSON Schema |
| Schema 自检 | `ai/agent/tool_schema.py:57` | ✅ | properties 与 input_fields 一致性 |
| 工具执行 | `ai/mcp_server.py` `execute_tool` :946、`_gate` :413 | ✅ | 四关校验 → Service |
| Harness 记录 | `ai/harness/recorder.py:40`、`ai/harness/models.py`（表 `tool_executions`） | ✅ | 执行状态、耗时、结果复用 |
| ActionToken | `ai/agent/action_token.py:39-92` | ✅ | HMAC，绑定 user/tenant/action/payload，5 分钟 |
| 审计 | `modules/notification/service.py:95` `record_audit` → 表 `audit_logs` | 🟡 | 仅 `confirm_action` 调用 |
| 续费预警 | `modules/membership/scheduler.py:636` `send_renewal_alerts`、`ai/agent/renewal.py` | ✅ | 定时筛选 → LLM 话术（失败退模板）→ 站内信/队列 |
| 持久化任务 | `modules/task/`（`job_queue`、`JobWorker`） | ✅（灰度关） | `TASK_WORKER_ENABLED=False` |
| MCP stdio | `ai/mcp_server.py:1045 __main__` | ✅ | 外部客户端用；无上下文时拒绝所有调用 |
| reliability 包 | `ai/reliability/{outbox,retry_policy,task_state,tool_execution}.py` | 📐 | 仅测试引用；其模型表 `ai_outbox_event` 等**无 Alembic 迁移** |
| RAG | `ai/rag/retriever.py`、`embedder.py` | 📐 | stub，未被引用 |
| 流式输出 | — | ❌ | `stream: False`（`openai_compat.py:94`） |
| 多 Agent | — | ❌ | 无（`docs/ai/architecture/target-agent-architecture.md` 有设计稿） |
| 长期记忆 | — | ❌ | 无 |
| Token 成本统计 | `openai_compat.py:147-152` | 🟡 | 只写日志，不落库不聚合 |

## 3. 真实执行链路（LLM 链）

| # | 环节 | 文件 / 函数 | 状态 | 说明 |
|---|------|------------|------|------|
| 1 | 用户输入 | `modules/ai/router.py:75 chat` | ✅ | 500 字限制；`/ai/chat` 按用户限流（`main.py:330-342`） |
| 2 | 会话加锁 | `runtime.py:136 _acquire_lock` | 🟡 | Redis 锁；**异常时 fail-open、锁值恒为 "1"**（:872-910） |
| 3 | 待确认态续接 | `runtime.py:146` | ✅ | 规则链的取消确认等 |
| 4 | 分流 | `llm/factory.py:31 is_llm_enabled_for_tenant` | ✅ | 默认关闭 → 规则链 |
| 5 | 意图识别 | 规则链 `intent.py:80`；LLM 链由模型自行决定 | ✅ | |
| 6 | 工具清单 | `mcp_server.py:355 list_tool_definitions` | ✅ | 按角色过滤；写工具受 `AI_LLM_WRITE_TOOLS` 控制（默认关） |
| 7 | 上下文组装 | `prompts.py:124 build_llm_messages` | ✅ | 6 条历史/2000 字；工具结果以 `[TOOL_RESULT]` 包裹并声明“数据非指令” |
| 8 | 模型请求 | `loop.py:122` → `openai_compat.py:82` | ✅ | 单次 6s、总 15s（`asyncio.wait_for`），超时/429/5xx 指数退避 2 次 |
| 9 | 工具选择解析 | `loop.py:254 _parse_arguments` | ✅ | JSON 错误→回填“参数无效”；结构错误→`LLMResponseError`→回退规则链（`runtime.py:265`） |
| 10 | 参数校验 | `mcp_server.py:941 _filter_arguments` + 各 handler `_validate_*`（:458-523） | 🟡 | 只做键白名单；**未按 JSON Schema 校验 required/type**，缺参抛 TypeError 记为 system_error |
| 11 | 身份剥离 | `loop.py:37,271` | ✅ | 去除 user_id/tenant_id 等字段 |
| 12 | 写操作拦截 | `loop.py:172-185` | ✅ | 写工具不执行，返回 `proposed_action` |
| 13 | 授权四关 | `mcp_server.py:413-449 _gate` | 🟡 | 认证/角色/租户/用户属租户；**角色码而非 RBAC 权限码**（:397-410） |
| 14 | 执行记录 | `harness/recorder.py:40 start_or_reuse` | ✅ | 只读、非隐私工具可复用结果（`harness/repository.py:15`） |
| 15 | Service 调用 | `mcp_server.py:999-1013` → `BookingService` 等 | ✅ | 不直连 Repository |
| 16 | 结果标准化 | `ToolOutcome`（ok/business_error/system_error）+ `_safe_cell` 清洗 | ✅ | 错误脱敏（:384） |
| 17 | 回传继续推理 | `loop.py:150-230` | ✅ | ≤4 轮、每轮≤2、每请求≤5 工具；只读工具瞬时错误重试 1 次 |
| 18 | 最终响应 | `runtime.py:195-205` | ✅ | 非流式 JSON；`finally` 写 `ai_chat_trace` 日志（:373） |
| 19 | 确认执行 | `router.py:101-160` | 🟡 | verify token → Redis 幂等 NX(24h) → execute → `record_audit`；**失败不释放幂等键** |

规则链差异：`_legacy_chat_guarded`（`runtime.py:297`）→ `_execute_intent`（:509）；**预约在选择序号后直接下单无确认**（:670-694），写操作不调 `record_audit`。

## 4. 工具清单现状

| 工具 | 角色 | 写 | 业务覆盖 |
|------|------|----|---------|
| query_courses | 全部 | 否 | 课程搜索 |
| query_schedules | 全部 | 否 | 日期范围排期 |
| get_my_bookings | 学员 | 否 | 本人预约 |
| get_my_balance | 学员 | 否 | 本人课时 |
| create_booking | 学员 | 是 | 预约 |
| cancel_booking | 学员 | 是 | 取消 |
| query_expiring_cards | 教师/管理员 | 否 | 到期/余额不足卡（**教师可查全租户**，A-4） |

**缺失**：教师空闲、教室冲突、教师工作量、低预约课程、出勤/上座率、课消、会员活跃度、排课方案生成与执行。

## 5. 支撑新 Agent 的业务数据现状（决定可行性）

| 数据 | 现状 | 证据 | 对 Agent 影响 |
|------|------|------|--------------|
| 排期/教师/教室 | ✅ 完整，`find_conflicts` 已支持教师/教室冲突 | `schedule/repository.py:142-220` | 教务/排课可直接复用 |
| 预约与出勤 | ✅ 状态含 `CHECKED_IN/COMPLETED/NO_SHOW` | `booking/models.py:22-27` | 出勤率、上座率可算 |
| 课消 | ✅ `membership_card_transactions.change_amount/operation_type` | `membership/models.py:290-316` | 课消统计可算 |
| 营收 | 🟡 卡无实付金额字段，订单/支付未接入 | `membership/models.py`（MembershipCard 字段）、CLAUDE.md §10.1 | **只能按产品标价估算**，需加价格快照或接订单 |
| 校区/门店 | ❌ 无 store/campus 模型，租户=机构 | 全模型无 `store_id/campus_id` | “校区对比”需新建模型，暂不可做 |
| 教师课时费 | ❌ 无薪酬模型 | — | 仅能统计课时数 |
| 教师可用时间 | ❌ 无工作时段模型 | `teacher_profiles` 仅 bio/specialties | “空闲”只能定义为“无排期”，不代表愿意上课 |
| 学员画像/进度 | 🟡 `student_profiles.level/tags/notes` | `student/models.py:20-35` | 无课程进度、作业、评价数据 |
| 教学反馈/作业 | ❌ | — | 教学 Agent 需新增数据模型 |
| 经营统计接口 | 🟡 `GET /admin/dashboard`（计数） | `admin/router.py:188`、`admin/service.py:304-350` | 可作为经营分析首批指标来源 |
| 权限码 | ✅ `stats:view`、`report:view`、`schedule:*`、`booking:view/manage` 已存在 | seed/代码 | 工具级 RBAC 可直接映射，无需新增权限体系 |

## 6. 与现有文档的关系

| 文档 | 结论 |
|------|------|
| `docs/ai/architecture/target-agent-architecture.md`（12-04 设计稿） | 方向（Harness/Context/Security）正确；其“新建顶层 `agent/` 目录、Multi-Agent、统一 `/agent/chat`”与本次结论冲突，见 07 决策 |
| `docs/ai/plans/01-ai-agent-p2.md` | P1-5“多轮稳定后开放写操作”的依赖关系仍成立，被本路线图吸收 |
| `docs/ai-agent-engineering-practice/08-capability-audit.md` | 部分过期（已有执行持久化、指数退避），见 project-audit/06 K-4 |
