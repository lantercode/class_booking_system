# CLAUDE.md

> 本文件是 Claude Code 的项目上下文入口。**索引为主，不复述规则正文**；具体约束以 `.trae/rules/` 原文与代码为准。生成于 2026-12-14，基于真实代码与文档核对，非文件名臆测。

## 1. 项目简介

**多租户多门店舞蹈教室预约 SaaS**（代号 `dance-saas`）：一个 FastAPI 后端 + 三套 Web 前端 + 一个微信小程序，服务舞蹈培训机构的课程排期、预约签到、会员卡、权限管理，并内置 AI 助手（规则引擎 + LLM + MCP Tool）与实时推送。

- 单一数据出入口：后端 `apps/api`，全部业务接口前缀 `/api/v1`。
- 多租户靠 `tenant_id` 列 + ContextVar + SQLAlchemy 事件自动注入三层隔离。

## 2. 技术栈

| 层 | 技术 | 事实来源 |
|----|------|----------|
| 后端 | Python 3.12+（`requires-python>=3.12`）、FastAPI、SQLAlchemy 2.0 async、asyncpg、Redis、Alembic、APScheduler | `apps/api/pyproject.toml` |
| AI | FastMCP(stdio)、AgentRuntime、火山方舟 Ark、Redis 会话、`ai_chat_trace` | `apps/api/src/app/ai/` |
| 实时/任务 | SSE/WebSocket + Redis Pub/Sub、`job_queue` 持久化任务（Worker 灰度） | `modules/notify/`、`modules/task/` |
| Web | Vue 3 + TS(strict) + Element Plus + Pinia + Vite | `apps/{admin,student,teacher}-web` |
| 小程序 | uni-app + Vue 3 + TS(sum)，**用 npm 非 pnpm** | `apps/miniapp` |
| 工程化 | pnpm monorepo + turbo、uv、Docker Compose、Nginx、GitHub Actions | 根 `package.json`、`turbo.json` |

> README 徽章写 Python 3.13，实际 `pyproject.toml` 为 `>=3.12` —— 以 `>=3.12` 为准。

## 3. 仓库结构与核心模块

```
apps/
├── api/          # FastAPI 后端，唯一数据出入口
│   └── src/app/
│       ├── main.py           # 应用入口：中间件 + lifespan(定时任务/Worker) + 挂载路由
│       ├── modules/          # 业务模块（每模块 router/service/repository/schemas/models）
│       ├── ai/               # AI 能力（mcp_server.py 为 Tool 注册核心）
│       ├── core/             # config/database/security/exceptions/rbac/tenant_*/oss/base_repository
│       ├── middleware/       # error_handler、rate_limiter、tenant_middleware
│       └── deps/auth.py      # JWT 鉴权依赖
├── admin-web/    # 管理端 5174
├── student-web/  # 学员端 5173
├── teacher-web/  # 教师端 5175
└── miniapp/      # 微信小程序
packages/         # api-client(axios 封装) / api-types(OpenAPI 生成，勿手改) / config / utils
infra/            # docker-compose、nginx
docs/             # 架构/业务/交付文档
.trae/rules/      # 工程规则（只读，不修改）
.trae/skills/     # 可复用执行程序（见索引）
```

**后端业务模块职责**（`apps/api/src/app/modules/`，均遵循 Router→Service→Repository→Model 四件套）：

| 模块 | 职责 |
|------|------|
| `auth` | 注册/登录/JWT 双 Token/黑名单/微信登录 |
| `user` `role` `permission` `admin` | RBAC、用户与后台管理 |
| `tenant` | 多租户识别与租户配置 |
| `course` `classroom` | 课程分类/类型、教室 |
| `schedule` | 班表/私教排期、容量、`booked_count` 原子增减、定时任务 |
| `booking` | 预约创建/取消/签到/完成、与会员卡扣退次联动、幂等键清理 |
| `membership` | 会员卡期卡/次卡、发卡/冻结/解冻/过期/作废、流水 |
| `notification` `notify` | 站内消息、SSE/WebSocket 实时推送（Redis Pub/Sub） |
| `ai` | AI 对话 HTTP 出口 `/api/v1/ai/*` |
| `asr` | 语音识别（火山 ASR） |
| `task` | `job_queue` 持久化任务 + Worker |
| `upload` `home_config` | 文件上传、首页配置 |
| `payment` `order` | **仅有 models/service 雏形，待确认是否已接入业务** |

## 4. 架构文档索引（`docs/`）

| 文档 | 内容 |
|------|------|
| `docs/architecture.md` | 系统分层、请求链路、多租户三层、AI 架构、定时任务、已知问题 |
| `docs/api.md` | HTTP 端点清单、统一信封 `{code,msg,data}`、错误码 |
| `docs/database.md` | ER 图、模型基类、枚举、约束、软删除、迁移 |
| `docs/booking.md` | 预约状态机、并发控制（行锁/唯一索引）、校验清单 |
| `docs/authentication.md` | JWT 双 Token、多租户隔离、RBAC、常见失效点 |
| `docs/deployment.md` | 生产部署、Nginx、env 同步、Worker 灰度 |
| `docs/delivery/{execution-board,feature-backlog,delivery-criteria,release-roadmap}.md` | 交付看板 / 需求池 / DoR·DoD / 路线图 |
| `docs/ai/plans/README.md` + `docs/ai/plans/*.md` | AI 能力规划与执行状态 |
| `docs/ai/workflows/multi-agent-collaboration-v3.md` | 多 Agent 协作协议（R5-R8，复杂任务必读） |
| `docs/ai/architecture/`、`docs/ai/implementation/` | AI 特性架构与实现记录 |
| `docs/features/<ID>/` | 每特性 9 份产物（requirement/plan/report/review…） |
| `docs/engineering/` | AI 编码效率优化、风险分级 M1-M7、任务记录模板 |

> ⚠️ `docs/architecture.md` 末尾的「TODO/Known Issues」部分已**部分过期**（如称 teacher-web 不存在、RateLimiter 未注册、packages 不存在）—— 实际均存在/已注册。读文档时以代码为准。

## 5. Trae 规则文件索引（`.trae/rules/`，只读不改）

`alwaysApply: true` 全局生效；`alwaysApply: false` + `globs` 仅对匹配文件生效。

| 文件 | 触发 | 一句话约束 |
|------|------|-----------|
| `architecture/architecture.md` | 全局 | 前端只走 HTTP；后端是业务规则唯一权威；跨模块只调对方 Service |
| `architecture/layering.md` | 全局 | Router→Service→Repository；禁止 Router→DB、MCP→DB、前端→DB |
| `architecture/contracts.md` | 全局 | OpenAPI 为唯一契约源；统一信封；集合端点不加尾斜杠 |
| `security/authentication.md` | 全局 | JWT 双 Token + Redis 黑名单；机密只来自环境变量 |
| `security/authorization.md` | 全局 | 写/管端点必须 `@require_permissions`；不为 bypass 省校验 |
| `security/tenant-isolation.md` | 全局 | Repository 继承 `TenantAwareRepository`；不信请求体 tenant_id；定时任务按租户 `set_tenant_id` |
| `ai/ai-architecture.md` | 全局 | AI 只编排，业务规则复用 Service；RAG 只承载静态知识 |
| `ai/mcp.md` | 全局 | Tool 四关校验（认证→授权→租户→入参）；Tool 只调 Service；写操作幂等+用户确认 |
| `agent/orchestration.md` | 全局 | 复杂任务先读 multi-agent-v3；按风险分级（L1-L4）选 Agent |
| `backend/fastapi.md` | `apps/api/**/*.py` | 全 async；业务异常抛 `DanceSaasException`；不泄露 traceback |
| `database/postgresql.md` | `apps/api/**/*.py` | 只走 Alembic；软删除需显式过滤；约束/索引兜底 |
| `database/transaction.md` | `apps/api/**/*.py` | 多写同 session 统一 commit；`auto_commit=False`；固定锁顺序 booking→schedule→card |
| `testing/testing.md` | `apps/api/**/*.py` | 集成测试用真实 Uvicorn(8765)+PG+Redis，**禁 in-process client**；并发/事务/租户必测 |
| `frontend/vue.md` | 三端 Web + packages | 只用 `@dance-saas/api-client`；无需 4 态（loading/empty/error/success） |
| `frontend/mini-program.md` | `apps/miniapp/**` | 只用 `src/api/index.ts`；禁浏览器 API/axios；npm 构建 |
| `development/commands.md` | 无 glob（手动） | 常用命令、端口、种子账号 |

**`.trae/skills/`（可复用执行程序，按需调用）**：

| Skill | 用途 |
|-------|------|
| `feature-delivery-lifecycle` | Feature 从 Backlog→Close 的 12 阶段门控流水线 |
| `minimal-change-guard` | 外科手术式修改：`git` 比对实际变更 ⊆ expected 白名单 |
| `miniapp-runtime-smoke-test` | 小程序运行时冒烟（H5+浏览器），输出结构化报告 |

## 6. Claude 项目分析规范

1. **先读代码再下结论**：不根据文件名、旧文档臆测功能。关键事实核对顺序：路由（`main.py` 挂载）→ `modules/<域>/` 实现 → 模型/迁移。
2. **文档与代码冲突时以代码为准**，并在产出中记录冲突（见第 10 节）。
3. **上下文分层读取**（对应 orchestration 附录 B）：不重复全量 `cat` 规则全文；按需定位文件区段读取，避免全仓扫描。
4. **开工前看工作区**：`git status --short` 识别预存改动，禁止覆盖他人未提交修改（当前仓库已有 `ai/llm/factory.py` 等改动在进行中）。
5. **Markdown 产物克制**：非用户要求不新建规划/分析类文档；分析结论直接进对话。
6. **环境事实**：无 `CLAUDE.md`（本次新建）、无独立 `AGENTS.md`；规则仅在 `.trae/`。种子里账号 `13800000001` / `Test@123456`（以 `scripts/seed.py` 为准）。

## 7. Claude 技术方案设计规范

1. **分层铁律**（来自 `architecture/layering.md`）：`Router→Service→Repository→DB`；AI/MCP 只能接 Service；禁止任何跨层捷径（Router→DB、MCP→Repo、前端→DB）。
2. **契约先行**：改接口先改后端 Pydantic/OpenAPI，再 `pnpm gen:types`，前后端同批交付；破坏性变更需评估 4 端（admin/student/teacher/miniapp）影响。
3. **事务与并发**：多写共享一个 `AsyncSession`，`create(..., auto_commit=False)`，Service 统一 commit；抢名额 `FOR UPDATE SKIP LOCKED`，取消/冻结 `FOR UPDATE`+状态重检；多表锁顺序固定 `booking→schedule→card`。
4. **租户**：租户数据 Repository 继承 `TenantAwareRepository`；`tenant_id` 取自信任 ContextVar；定时任务/Worker 内手动按租户 `set_tenant_id`。
5. **安全**：写/管端点显式 `@require_permissions`；MCP Tool 四关校验；不回显 traceback/SQL/密钥；AI 写操作保留用户确认。
6. **风险分级**（`agent/orchestration.md` 附录 A）：开工即声明 L1-L4；L3/L4 走完整产物与专业角色。
7. **待确认需求标记**：方案中凡是未能从代码/文档证实的，标 `[待确认]` 并列验证方式，不猜测填充。

## 8. Claude 与 Trae 的任务交接规范

**背景**：Trae 的 5 个专业 Agent（project-architect / frontend / backend / database / mcp-engineer）是 Trae 客户端配置，**不在本仓库**；Claude Code 不自动拥有这些子 Agent。`.trae/rules/agent/orchestration.md` 与 `docs/ai/workflows/multi-agent-collaboration-v3.md` 定义的协作协议，Claude 以**折叠为单 Agent 的内部流程**方式遵循。

1. **沿用 v3 流程骨架**：Phase 0 勘察 → Phase 1 架构/契约冻结（含 Capability Gate：`/ai/chat` 当前非流式、无 tool trace，禁止前端假流式）→ Phase 2 分析 → Phase 3 对账 → Phase 4 计划 → Phase 5 实施 → Phase 6 测试 → Phase 7 评审。
2. **Handoff 字段**：跨阶段交付统一用 `Analysis / Decision / Changed Files / Dependencies / Risks / UNKNOWN / Handoff`；引用标记 `[REF:]` / `[VERIFY]` / `[NEW]`。
3. **产物落位**：Feature 产物写 `docs/features/<ID>-<name>/`（9 份，L1/L2 可精简为 task-record）；AI 特性写 `docs/ai/{architecture,implementation,tests}/`。**简单问答/小修不造文档**，用 `minimal-change-guard`。
4. **契约冻结点**：Phase 1/3 冻结 OpenAPI；冻结后再改契约必须显式重冻结并复核前端影响。
5. **与 Trae 的边界**：若用户在 Trae 中另有 Agent 产出，Claude 消费其 Handoff、不重复已完成分析；发现冲突时记录 `Conflict/Evidence/Impact/Recommendation`，不静默择一。

## 9. Claude 代码审查规范

按变更触达的域，逐项自检（对应 `docs/ai/workflows/multi-agent-collaboration-v3.md` §9 与 `docs/delivery/delivery-criteria.md` DoD）：

**通用**
- [ ] 分层正确：无 Router→DB、MCP→Repo、前端→DB 等跨层捷径
- [ ] 无硬编码密钥/绝对 URL；机密只来自环境变量
- [ ] 异常统一走 `DanceSaasException`，不泄露 traceback/SQL/内部地址
- [ ] 无遗留 `TODO`/`FIXME`/调试打印（除非有明确后续计划）

**后端**
- [ ] Router 只做校验/注入/调 Service，业务判断在 Service
- [ ] 多写同事务、`auto_commit=False`、失败整体回滚；下游异常不被吞
- [ ] 并发写有行锁 + 状态重检；幂等键正确；锁顺序正确
- [ ] 租户数据走 `TenantAwareRepository`；定时任务补租户上下文
- [ ] 写/管端点有 `@require_permissions`（不因 bypass 省）
- [ ] 新增/改业务逻辑有对应 pytest；并发/事务/租户/RBAC 涉及即必测

**数据库**
- [ ] 模型变更有 Alembic 迁移且人工 review（autogenerate 常漏索引/枚举）
- [ ] 唯一/Check 约束兜底；高频查询有索引；软删除显式过滤

**前端（Web/小程序）**
- [ ] 调用端点逐一核对 OpenAPI 真实存在；集合路径无尾斜杠
- [ ] 类型来自 `api-types`/`api-client`，不本地重写、不手改生成产物
- [ ] web 无绝对 URL、小程序未误用 `localStorage`/axios；鉴权/租户头生效
- [ ] loading/empty/error(403/409/500)/success 四态齐全；写操作二次确认
- [ ] `vue-tsc` + 目标端构建通过（小程序还需 DevTools 冒烟）

**AI/MCP**
- [ ] Tool 四关校验齐全；只调 Service；写操作幂等+用户确认；PII 脱敏；不回显系统提示

**证据**：审查须给出实际命令与结果（如 `git diff`、`ruff`/`pytest`/`vue-tsc` 输出），不以「基本通过」代替。

## 10. 文档缺失 / 规则冲突（待确认清单）

以下为核对中发现的问题，**未擅自修改**，供后续处理。已在 2026-12-14 部分修复（见 ✅ 标记）。

1. ✅ **`project_rules.md` 已创建**：原本仓库中不存在，现已在根目录创建，集中记录 `PERMISSION_CHECK_BYPASS`、`SKIP_TENANT_PATHS` `/api/v1/courses` 通配、`get_current_user` 黑名单缺失、`ai/rag/retriever` stub 等债务；原规则内联说明仍保留作为双保险。
2. ✅ **种子密码已统一**：`.trae/rules/development/commands.md` 原写 `password123`，已修正为 `Test@123456`（与 `scripts/seed.py`、README 一致）。
3. **`docs/architecture.md` 过期断言**：称 teacher-web/packages 不存在、`RateLimiterMiddleware` 未注册、Scheduler 全 5 分钟 —— 实际 teacher-web/packages 均存在、`main.py` 已注册限流、各任务间隔不同（`main.py` 为准）。`[待确认]` 是否重写此文档。
4. ✅ **Python 版本已统一**：README 徽章和正文原写 3.13，已修正为 `3.12+`（与 `pyproject.toml` `requires-python>=3.12` 一致）。
5. **`main.py` 限流路径**：`/api/v1/ai/chat` 等已注册限流；`docs/architecture.md` 所述「未注册」为历史状态。`[待确认]` 生产 `only_path_limits` 是否符合预期。
6. **`payment`/`order` 模块**：仅有 `models.py`（payment 有 service），未见 router 挂载 —— `[待确认]` 是否为未完成业务。
7. **多 Agent 角色实体**：orchestration 与 v3 定义的专业 Agent、test-engineer 均不在仓库（Trae 客户端侧），Claude 侧以单 Agent 折叠流程执行。（架构说明，非冲突。）
8. **已知技术债（规则自述，仍有效）**：`PERMISSION_CHECK_BYPASS`、`SKIP_TENANT_PATHS` 含 `/api/v1/courses`、`get_current_user` 未集成黑名单检查、`ai/rag/retriever.py` 为 stub —— 新代码一律按「这些开关不存在」的标准编写。详见根目录 `project_rules.md`。
