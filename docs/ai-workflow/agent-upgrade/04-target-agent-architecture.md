# 04 · 目标 Agent 架构

> 核心立场：**单 Agent Runtime + 按场景/权限装配的工具域（Toolset）+ 确定性业务服务 + 轻量任务流**。
> “六个 Agent”在实现上是**六个场景配置（Scene Profile）**——同一 Runtime、不同工具集与提示词，不是六个独立进程或多 Agent 协作。
> 所有新增组件均落在现有 `apps/api/src/app/ai/` 与 `modules/` 下，不新建顶层目录、不引入新中间件。

## 1. 整体架构图

```mermaid
flowchart TB
  subgraph FE["前端交互层"]
    MINI["miniapp 学员/教师<br/>AiChatPanel"]
    ADMIN["admin-web 运营控制台<br/>AI 助手 + 待办中心"]
    TEACH["teacher-web"]
  end

  subgraph API["API 接入层 FastAPI /api/v1"]
    CHAT["POST /ai/chat<br/>（P2: /ai/chat/stream SSE）"]
    CONFIRM["POST /ai/actions/confirm"]
    INSIGHT["GET/PATCH /ai/insights<br/>（运营待办）"]
  end

  subgraph SEC["身份认证与 RBAC"]
    AUTH["get_current_user<br/>access token + tenant_id 必填"]
    RBAC["core/rbac 权限码<br/>stats:view / schedule:create ..."]
  end

  subgraph RT["Agent Runtime（ai/agent）"]
    RUNTIME["AgentRuntime<br/>会话锁 · 场景路由 · trace"]
    SCENE["SceneProfile 注册表<br/>student / academic / analytics<br/>member_ops / scheduling / teaching"]
    LOOP["AgentLoop<br/>≤N 轮 · 预算 · 重试"]
    RULE["规则链 IntentRecognizer<br/>（LLM 不可用时降级）"]
    PROMPT["Prompt 管理<br/>prompts/ 版本化 + version_id 入 trace"]
    CTX["上下文管理<br/>Redis 会话(短期) · 业务数据只经工具"]
    RAG["静态知识检索（P3）<br/>租户规则/FAQ"]
  end

  subgraph LLM["LLM Provider（ai/llm）"]
    PROV["OpenAICompatProvider<br/>多 Provider · 租户灰度 · usage 回传"]
  end

  subgraph TOOLS["Function Calling / 工具层（ai/mcp_server + ai/tools 域文件）"]
    REG["TOOL_SPECS 单一注册表<br/>schema · permission · is_write · risk"]
    GATE["execute_tool 四关<br/>认证→权限码→租户→Schema 校验"]
    PLAN["Plan/Propose 工具<br/>只生成方案，不落库"]
    HARN["Harness 记录<br/>tool_executions + ai_llm_calls"]
    MCP["MCP stdio 适配（外部客户端）"]
  end

  subgraph BIZ["业务服务层（modules/*/service.py）"]
    SCH["ScheduleService"]
    BKG["BookingService"]
    MEM["MembershipCardService"]
    ANA["AnalyticsService（新）<br/>指标注册表 · 只读"]
    OPS["InsightService（新）<br/>规则检测 · 待办"]
  end

  subgraph INFRA["基础设施"]
    PG[("PostgreSQL<br/>业务表 · audit_logs · tool_executions<br/>ai_llm_calls · ai_insights")]
    REDIS[("Redis（已有）<br/>会话 · 锁 · 黑名单 · 限流 · Pub/Sub")]
    APS["APScheduler（已有）<br/>定时检测"]
    JOBQ["job_queue + JobWorker（已有）<br/>异步执行/重试/DEAD"]
    NOTIFY["notify Pub/Sub → SSE/WS（已有）"]
    OBS["结构化日志 + request_id<br/>审计 audit_logs"]
  end

  MINI & ADMIN & TEACH --> CHAT & CONFIRM & INSIGHT
  CHAT --> AUTH --> RUNTIME
  CONFIRM --> AUTH
  RUNTIME --> SCENE --> LOOP
  RUNTIME --> RULE
  LOOP --> PROMPT & CTX
  LOOP --> PROV
  LOOP --> REG --> GATE
  GATE --> RBAC
  GATE --> PLAN
  GATE --> SCH & BKG & MEM & ANA & OPS
  CONFIRM --> GATE
  GATE --> HARN --> PG
  SCH & BKG & MEM & ANA & OPS --> PG
  CTX --> REDIS
  APS --> OPS --> JOBQ
  JOBQ --> RUNTIME
  OPS --> NOTIFY
  RUNTIME --> OBS
  MCP --> GATE
  RAG -.P3.-> PG
```

## 2. 分层职责与边界

| 层 | 职责 | 不做什么 | 现有基础 → 变化 |
|----|------|---------|----------------|
| 前端交互 | 对话、确认卡片、待办中心、结果图表渲染 | 不做业务判断、不伪造流式 | miniapp 已有 AiChatPanel；**admin-web 新增运营 AI 面板** |
| API 接入 | 鉴权、限流、信封、确认端点 | 不含 Agent 逻辑 | 复用 `modules/ai/router.py`，新增 insights 端点 |
| 认证/RBAC | 用户、租户、权限码 | — | 依赖 project-audit TASK-P0-01 先完成 |
| Agent Runtime | 场景路由、会话锁、规则降级、trace | 不直接查库 | `AgentRuntime` 增加 `scene` 参数 |
| SceneProfile | 场景 = 工具子集 + 提示词 + 预算 + 允许角色 | 不是独立 Agent | **新增** `ai/agent/scenes.py` |
| AgentLoop | 多轮工具调用、预算、重试 | 不执行写操作 | 已有；预算改为按场景配置 |
| LLM Provider | 调用模型、返回 usage | 不感知业务 | 已有；usage 写入 `ai_llm_calls` |
| Prompt 管理 | 版本化提示词、安全后缀按写开关切换 | 不放 DB、不让租户自定义系统提示 | `prompts.py` → `ai/agent/prompts/` 目录 + 版本号 |
| 上下文与记忆 | 短期会话（Redis 已有）；业务事实**只经工具实时获取** | 不做长期记忆、不缓存业务数据于会话 | 已有 |
| RAG | 仅静态知识（租户规则、FAQ） | 不承载余额/排期等实时数据 | stub → P3 再定 |
| 工具层 | 注册、Schema 校验、权限码、风险等级、执行记录 | 不写业务规则 | `ToolSpec` 增加 `permission`、`risk`、`scenes` |
| 业务服务 | 唯一业务规则权威；事务与锁 | — | 新增 `AnalyticsService`、`InsightService` |
| PostgreSQL | 业务真相、审计、执行记录 | 不开放给 LLM 生成 SQL | 新表：`ai_llm_calls`、`ai_insights`（见 §6） |
| Redis | 会话/锁/黑名单/限流/PubSub | **不新增职责** | 已有 |
| 定时任务 | 周期检测（确定性规则） | 不调用 LLM 做判断 | APScheduler 已有 |
| 任务队列/“工作流” | 异步执行、重试、幂等 | 不引入工作流引擎 | `job_queue` 已有；工作流 = job 类型 + 状态字段 |
| 日志/监控/审计 | request_id、tool/LLM 调用、写操作审计 | — | 依赖 project-audit O-1 |

## 3. 场景配置（替代“多 Agent”）

| Scene | 允许角色 | 工具域 | 写能力 | 入口 |
|-------|---------|--------|--------|------|
| `student`（已有） | student | 课程/排期/我的预约/余额/预约/取消 | 预约、取消（确认） | miniapp |
| `academic` 智能教务 | admin、teacher(本人范围) | 排期查询、教师空闲、教室冲突、教师工作量、低预约课程 | 无 | admin-web、teacher-web |
| `analytics` 经营分析 | admin（`stats:view`） | `query_metric`、`list_metrics` | 无 | admin-web |
| `member_ops` 会员运营 | admin（`user:read`+`stats:view`） | 到期卡、低余额、沉睡会员、活跃度、续费机会 | 生成提醒草稿（确认后发送） | admin-web |
| `scheduling` 智能排课 | admin（`schedule:create`） | 资源空闲、约束校验、`propose_schedule_plan`、`apply_schedule_plan` | 批量建排期（确认） | admin-web |
| `teaching` 教学服务 | teacher（本人学员）、student（本人） | 出勤历史、学习记录摘要 | P3：反馈记录 | teacher-web、miniapp |

场景路由：前端显式传 `scene`，Runtime 校验角色/权限后装配；**未授权场景直接 403，不降级**。同一会话不跨场景（会话 key 增加 scene）。

## 4. 关键机制设计

### 4.1 安全只读分析（Agent 2）——指标注册表，而非 Text-to-SQL

```mermaid
sequenceDiagram
  participant U as 管理员
  participant L as AgentLoop
  participant T as query_metric 工具
  participant A as AnalyticsService
  participant DB as PostgreSQL(只读事务)
  U->>L: 本月各课程上座率排名
  L->>T: {metric:"seat_fill_rate", group_by:"course", period:"this_month", limit:10}
  T->>T: Schema 校验 · metric/维度白名单 · 时间跨度≤366天
  T->>A: run(metric, dims, filters, tenant_id from ContextVar)
  A->>DB: SET TRANSACTION READ ONLY; SET LOCAL statement_timeout='3s'<br/>预编写 SQLAlchemy 查询 + tenant_id 显式条件
  DB-->>A: 聚合行(≤limit)
  A-->>T: {columns, rows, definition, period}
  T-->>L: 标准化结果 + 指标口径说明
  L-->>U: 解读 + 口径 + 数据范围
```

- LLM 只能选择 `metric`（枚举）+ `group_by`（每指标白名单）+ `filters`（类型化）+ 时间范围；**不接触 SQL 文本**。
- 每个指标在代码中定义：口径说明、所需权限、允许维度、SQL 构造函数、单测。
- 首批指标（数据已具备）：`bookings_count`、`attendance_rate`（CHECKED_IN+COMPLETED / 非取消预约）、`no_show_rate`、`seat_fill_rate`（booked/capacity）、`course_popularity`、`teacher_class_count`、`credits_consumed`（卡流水）、`cancellation_rate`。
- 营收类 `revenue_estimated` 需标注“按产品标价估算”，直到卡增加实付快照或订单接入（07 TD-08）。
- 校区对比：**无校区模型，暂不提供**。

### 4.2 写操作：Propose → Confirm → Apply（Agent 4 及所有写工具）

```mermaid
sequenceDiagram
  participant U as 管理员
  participant L as AgentLoop
  participant P as propose_schedule_plan
  participant S as ScheduleService
  participant C as /ai/actions/confirm
  U->>L: 下周三晚上两节街舞，优先张老师，不冲突
  L->>L: 缺字段→追问（时长？教室？）
  L->>P: {course_id, date, time_window, count:2, preferred_teacher_id, duration_min}
  P->>S: 查询资源空闲 + find_conflicts（只读）
  S-->>P: 候选方案 ≤3 个（含冲突说明）
  P-->>L: plan_id + 方案明细（Redis 存储 10min，绑定 user/tenant）
  L-->>U: 方案卡片（课程/时间/老师/教室）+ ActionToken(jti, plan_hash)
  U->>C: 确认方案 A
  C->>C: 校验 token · jti 一次性 · plan_hash 一致
  C->>S: batch_create_schedules(items, idempotency_key=jti)<br/>SERIALIZABLE + 冲突重检，全成全败
  S-->>C: 创建结果
  C->>C: record_audit + tool_executions
  C-->>U: 成功/冲突（附最新替代方案入口）
```

- **一致性**：执行阶段在事务内重新检测冲突（方案生成到确认之间资源可能被占）；批量建排期整体原子，失败无需补偿（数据库回滚即补偿）。
- **前置修复**：`batch_create_schedules` 当前在 READ COMMITTED 下用 `SKIP LOCKED` 查冲突（`schedule/service.py:883-889`），与 `create_schedule` 注释（:182-189）指出的“静默插入重叠排期”问题相同 —— 必须先改为与 `create_schedule` 一致的 SERIALIZABLE+重试（见 03 A-01）。
- **多轮补全**：缺失必填字段由 LLM 追问；规则链不支持排课场景（复杂度高、收益低）。

### 4.3 主动运营（Agent 3、6）——规则检测为主，LLM 只做表述

```mermaid
flowchart LR
  CRON["APScheduler<br/>每日/每小时"] --> DET["InsightService.detect_*<br/>确定性 SQL 规则（按租户）"]
  DET -->|去重键 type+target+period| INS[("ai_insights<br/>状态: open/ack/done/dismissed")]
  DET --> Q["job_queue: compose_insight"]
  Q --> W["JobWorker → LLM 生成摘要/话术<br/>失败退模板"]
  W --> INS
  INS --> NTF["notifications + notify 推送"]
  INS --> UI["admin-web 待办中心"]
  UI -->|一键执行(如发送提醒)| CONF["Propose→Confirm→Apply"]
```

职责边界：
- **定时任务**：触发周期；**规则检测**：判断“是否异常”（可测试、可解释）；**job_queue**：异步、重试、幂等；**Agent/LLM**：把结构化发现写成人话、生成提醒草稿；**人**：确认后执行。
- 不引入 MQ：事件量小（每租户每日数十条），`job_queue` + PG 足够；不引入工作流引擎：流程最多 3 步（检测→表述→确认执行），用 insight 状态字段表达。
- 已有 `send_renewal_alerts`（`membership/scheduler.py:636`）就是该模式的样板，新规则按此扩展。

### 4.4 工具规范（所有新工具）

```python
ToolSpec(
    name="find_free_teachers",
    handler_name="find_free_teachers",
    permission="schedule:read",        # 新增：RBAC 权限码（替代 required_roles）
    scenes=frozenset({"academic", "scheduling"}),
    is_write=False,
    risk="low",                        # low / medium(写本人) / high(写他人/批量)
    input_fields=frozenset({"start_at", "end_at", "specialty"}),
    parameters={...JSON Schema, required/type/enum/maxLength...},
    result_pii=False,                  # True 时 tool_executions 不存 result_text
)
```

统一返回：`{ok, data:{columns?, rows|items, total, truncated}, definition?, error?:{type, message}}`；行数上限 50，超出 `truncated=true` 并提示缩小范围。

## 5. 上下文与记忆

| 层 | 存储 | 内容 | 生命周期 |
|----|------|------|---------|
| 会话历史 | Redis（已有） | 最近 20 条消息，key 增加 scene | 1h |
| 待确认状态/方案 | Redis（已有模式） | plan、pending action | 10min |
| 业务事实 | PostgreSQL via 工具 | 排期、预约、卡、指标 | 实时，不缓存进会话 |
| 执行记录 | PostgreSQL | tool_executions、ai_llm_calls、audit_logs | 按保留策略 |
| 长期记忆 | — | 不建设（07 TD-05） | — |

## 6. 数据库变更（汇总，均需 Alembic + 人工 review）

| 表/字段 | 用途 | 阶段 |
|---------|------|------|
| `ai_llm_calls`（tenant_id, user_id, scene, provider, model, prompt_version, prompt_tokens, completion_tokens, latency_ms, status, request_id, created_at） | 成本与可观测 | 第一阶段 |
| `ai_insights`（tenant_id, type, target_type, target_id, severity, period_key, payload JSONB, summary, status, assignee_id, dedupe_key UNIQUE(tenant_id, dedupe_key)） | 主动运营待办 | 第三阶段（会员运营首批可在第二阶段） |
| `tool_executions` 增加 `scene`、`request_id` | 追踪 | 第一阶段 |
| 删除 `ai/reliability` 未迁移模型或补迁移（二选一，建议删除） | 清理 | 第一阶段 |
| `membership_cards.paid_amount` 或接入订单（产品决策） | 营收口径 | 待产品确认 |
| 教师可用时段 `teacher_availability` | 排课“愿意上课”约束 | 第三阶段，视需求 |
| 学习记录 `student_learning_notes` | 教学服务 | 第三阶段 |
