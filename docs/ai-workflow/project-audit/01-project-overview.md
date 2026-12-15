# 01 · 项目现状与整体架构

> 审计日期：2026-12-15 ｜ 基线提交：`56b8a69` ｜ 方式：只读代码审查 + 静态命令（未启动服务、未改业务代码）
> 复核说明：上一版（基线 `0e1d447`）于提交 `56b8a69` 被移除；本次按 HEAD 重建。`0e1d447..56b8a69` 业务代码无变更（仅 `tests/unit/test_ai_llm_provider.py` 的 import 顺序），P0 结论已逐条复验仍然成立。
> 标记：**[事实]** 已在代码中追踪确认；**[推测]** 基于代码推断、未运行验证；**[待确认]** 需额外信息或运行时验证。

## 1. 一句话现状

多租户舞蹈约课 SaaS，**核心约课域（预约/会员卡/排期）工程质量明显高于一般开发项目**：DB 约束、行锁、幂等、并发集成测试大多已到位（F1–F6 系列交付）。剩余风险集中在：**认证 token 类型边界 + 租户过滤 fail-open 的组合漏洞**、两个并发/隔离缺陷、可观测性基线几乎空白、AI 规则链与写操作规范不一致。

## 2. 仓库与运行形态 [事实]

| 层 | 内容 | 证据 |
|----|------|------|
| Monorepo | pnpm + turbo；`apps/*` + `packages/*` | `pnpm-workspace.yaml` |
| 后端 | FastAPI 单体，148 个 `.py`，接口前缀 `/api/v1` | `apps/api/src/app/main.py` |
| 前端 | admin-web / student-web / teacher-web（Vue3+Element Plus+Pinia）、miniapp（uni-app） | `apps/*` |
| 共享包 | `api-client`（axios 封装）、`api-types`（OpenAPI 生成） | `packages/` |
| 部署 | 单台 ECS + Docker Compose（api/postgres/redis/nginx），GitHub Actions SSH 部署 | `.github/workflows/deploy.yml`、`infra/docker/docker-compose.prod.yml` |
| 进程模型 | **单 uvicorn 进程**（未设 `--workers`），APScheduler 与 JobWorker 在 API 进程 lifespan 内运行 | `apps/api/Dockerfile:31`、`main.py:75-270` |
| 迁移 | Alembic 44 个版本，**单 head** `f1a2b3c4d5e6` | `uv run alembic heads` |

## 3. 后端分层与关键调用链 [事实]

```
HTTP → TenantASGIMiddleware(header→ContextVar) → RateLimiterMiddleware(仅 /ai/chat)
     → Router(@require_permissions / Depends(get_current_user) 覆盖 ContextVar 为 JWT.tenant_id)
     → Service(业务规则+事务 commit) → Repository(TenantAwareRepository / 手写 select)
     → SQLAlchemy do_orm_execute 事件自动注入 tenant 过滤(core/tenant_query.py)
```

| 关键点 | 位置 |
|--------|------|
| 租户识别 | `middleware/tenant_middleware.py:24-104`（`x-tenant-id` / `x-tenant-slug`） |
| 认证依赖 | `deps/auth.py:40-66` `get_current_user`（解码 → 黑名单 → `set_tenant_id(payload.tenant_id)`） |
| RBAC | `core/rbac/decorator.py:108-125`（要求 token 含 user_id + tenant_id）；`core/config.py:139` `PERMISSION_CHECK_BYPASS=False` |
| 租户过滤 | `core/tenant_query.py:29-84`（**tenant 为空时跳过注入**）；`core/base_repository.py:396-470` `TenantAwareRepository`（为空时 raise） |
| 实时推送 | `modules/notify/bus.py` `publish_change`（commit 后发布 Redis Pub/Sub）→ SSE / WS |
| 持久化任务 | `modules/task/repository.py:145-200` `FOR UPDATE SKIP LOCKED` + lease；`TASK_WORKER_ENABLED=False` 默认（`core/config.py:174`） |

## 4. 核心业务实现

### 4.1 预约 `modules/booking/service.py`
- `create_booking_with_outcome`（:135-415）：幂等键（PG 表 `idempotency_keys`）→ 校验 → `schedule_repo.increment_booked_count`（`FOR UPDATE SKIP LOCKED` + `booked_count < capacity`）→ `repo.create(auto_commit=False)` → `deduct_credit(idempotency_key=booking_{id}_deduct)` → 单次 `commit` → commit 后 `publish_change`。
- `_do_cancel_booking`（:471-548）：booking `FOR UPDATE` + 状态重检 → `decrement_booked_count`（FOR UPDATE）→ `restore_credit` → commit。
- `reschedule_booking`（:550-830）：`get_schedules_for_update` 批量锁两排期 → `lock_student_cards_for_booking_change` → 单事务。
- 学员级串行化：`booking/service.py:245,578` 使用 `advisory` 锁，与改期共用。
- DB 兜底：`uq_bookings_schedule_student_active`（部分唯一索引，`booking/models.py:81-87`）、`chk_schedule_capacity`（`schedule/models.py:71-74`）、`chk_credits_range`（`membership/models.py:246-249`）、各 status CHECK。

### 4.2 会员卡 `modules/membership/service.py`（2500+ 行）
- `get_card_with_lock`（:594-612，`FOR NO KEY UPDATE`）统一入口；freeze / unfreeze / expire / void 均先锁后改。
- 定时任务 `membership/scheduler.py` 使用 `begin_nested()` savepoint 隔离单卡失败（:84,170,273）。

### 4.3 定时任务（`main.py` lifespan）
| 任务 | 文件 | 事务隔离 |
|------|------|---------|
| auto_finish_expired_schedules | `schedule/scheduler.py:45` | 每排期独立 session ✅ |
| auto_cancel_underbooked_schedules | `schedule/scheduler.py:127` | **共享 session、无 savepoint ❌**（见 02 §3 C-1） |
| auto_activate / auto_expire cards | `membership/scheduler.py:100,200` | savepoint ✅ |
| cleanup_expired_idempotency_keys | `booking/scheduler.py:38` | 分批 commit ✅ |

### 4.4 批量排课 `batch_create_schedules`
- `modules/schedule/service.py:809` 起；冲突检测 `find_conflicts(use_lock=True)`（:883-889）即 `FOR UPDATE SKIP LOCKED`（`schedule/repository.py:201-212`）。
- 同文件 `create_schedule`（:182-189）注释已指出该写法会跳过并发持锁的冲突行、且无谓词保护，"将静默插入重叠排期" —— 两处实现不一致（见 02 §3 A-01）。

## 5. AI Agent 链路 [事实]

```
POST /api/v1/ai/chat (modules/ai/router.py:75)
 → AgentRuntime.chat (ai/agent/runtime.py:112)  Redis 会话锁
   ├─ 规则链（默认；AI_LLM_ENABLED=False, config.py:73）
   │   IntentRecognizer.recognize (ai/agent/intent.py:80) → _execute_intent (runtime.py:509)
   └─ LLM 链（按租户白名单开启）
       AgentLoop.run (ai/agent/loop.py:97, ≤4 轮/≤5 tool/15s 预算)
       → OpenAICompatProvider.chat (ai/llm/openai_compat.py:82, 非流式, 2 次指数退避)
 → _call_tool (runtime.py:427) → ToolExecutionRecorder (ai/harness/recorder.py:40, 表 tool_executions)
 → execute_tool (ai/mcp_server.py:946) → _gate 四关 (:413-449) → Service
写操作(LLM 链)：返回 proposed_action → POST /ai/actions/confirm (router.py:101)
   HMAC action token(5min, 绑定 user/tenant/action/payload) → Redis 幂等 → execute_tool → record_audit
```
- MCP stdio（`mcp_server.py:1045 __main__`）仅供外部客户端；生产路径为进程内调用，无重复实现。
- 无流式、无多 Agent、RAG 为 stub（`ai/rag/retriever.py`，未被引用）。

## 6. 测试与交付现状 [事实]

| 项 | 现状 |
|----|------|
| 测试文件 | unit 37 / integration 36 / rebuild 6 / 根目录 8 |
| 集成测试方式 | 真实 Uvicorn:8765 + PG + Redis（`tests/conftest.py:320-327`），符合 `testing.md` |
| 并发测试 | 最后名额、卡并发、改期并发、排期创建并发、Worker claim |
| CI | ruff + mypy 基线棘轮 + alembic upgrade + unit + integration（**4 项存量用例被 deselect**）+ 前端 lint/build + miniapp type-check（`.github/workflows/ci.yml`） |
| 前端测试 | 无（无 vitest / playwright 配置） |
| 部署 | SSH → `docker compose up` → 容器启动**之后**执行 `alembic upgrade head`（`deploy.yml:158-205`）→ 按 commit SHA 打 tag 便于回滚 |
| 备份 | 无脚本；`docs/deployment.md:250` 自列为未完成项 |

## 7. 已有文档复核结论

| 文档 | 结论 |
|------|------|
| `docs/delivery/product-gap-analysis.md` | P0 全部、P1 大部分已由 F1–F6 修复；**作为历史基线保留，不再作为当前问题清单** |
| `docs/delivery/release-roadmap.md` | Phase 1–3 基本完成；Phase 4–7 仍有效，本次路线图在其基础上**重排优先级**而非重建 |
| `project_rules.md` | **#1 过期**：`PERMISSION_CHECK_BYPASS` 现默认 `False`（`core/config.py:139`）；**#2 过期**：`SKIP_TENANT_PATHS` 已不含 `/api/v1/courses`（`tenant_middleware.py:24-38`） |
| `CLAUDE.md §10.2` | 同上两条已过期 |
| `docs/ai-agent-engineering-practice/08-capability-audit.md` | 部分过期：称"无 tool 执行持久化"（实有 `tool_executions`）、"无指数退避"（provider 已有） |
| `docs/ai-agent-engineering-practice/03-task-state-machine.md` | "Tool Call 状态未实现"已部分过期（`tool_executions.status`） |
| `docs/ai-workflow/agent-upgrade/` | Agent 能力与升级规划另行维护，本文只引用不复述 |

上述冲突均记录于 `06-decision-record.md`，本次不修改原文档。
