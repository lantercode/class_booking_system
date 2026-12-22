# 07 · Trae 可执行任务清单

> 每个任务可独立交给 Trae 执行，完成后必须：① 运行指定测试；② 检查 `git diff` 改动 ⊆ 本任务文件清单；③ 未完成不得标记"已实现"。
> 全局约束：只走 Router→Service→Repository；不改 `.trae/rules/`；不执行生产迁移；不引入新三方依赖；集成测试用真实 Uvicorn:8765 + PG + Redis。

---

## T-MT-001 · 存量数据基线核查（只读）

| 字段 | 内容 |
|------|------|
| **背景** | 迁移前必须知道数据真实归属，不能假设都属于 `tenant_id=1` |
| **代码位置** | 无（新增脚本）；参考 `apps/api/scripts/seed.py:32-40` |
| **当前问题** | 种子只建 `dance-school`，生产可能有其他租户或 NULL |
| **预期实现** | 只读 SQL 脚本 + 生成报告 |
| **修改文件** | 无 |
| **新增文件** | `apps/api/scripts/mt_baseline.py`（只读）、`docs/ai-workflow/multi-tenant-upgrade/baseline-report.md` |
| **DB 变更** | 无（仅 SELECT） |
| **步骤** | 1) 实现 04 §0.1 全部查询；2) 输出 Markdown 表格；3) 标注异常行 |
| **依赖** | 无 |
| **验收** | 每表 tenant 分布有结论；异常行清单完整 |
| **测试命令** | `cd apps/api && uv run python scripts/mt_baseline.py --out docs/ai-workflow/multi-tenant-upgrade/baseline-report.md` |
| **回滚** | 无（只读） |
| **风险** | 误写 DDL → 脚本内只允许 `text("SELECT ...")`，代码评审强制 |
| **Trae 提示词** | 「实现只读脚本 `scripts/mt_baseline.py`，执行 04 文档 §0.1 的查询并输出 Markdown。禁止任何 INSERT/UPDATE/DELETE/DDL。完成后运行一次并把结果写入 baseline-report.md。」 |

---

## T-MT-002 · tenant_users 表与回填

| 字段 | 内容 |
|------|------|
| **背景** | 现有 `users.tenant_id NOT NULL` 只能表达一人一租户 |
| **代码位置** | `modules/user/models.py:30-32`、`shared/base_model.py:22-27` |
| **当前问题** | 无成员表，无法表达多机构 |
| **预期实现** | 新表 + 迁移 + 回填 + 只读 Service |
| **修改文件** | `apps/api/src/app/modules/tenant/models.py`（新增 `TenantUser`） |
| **新增文件** | `alembic/versions/<rev>_add_tenant_users.py`、`modules/tenant/service.py`（`list_tenants(user_id)`）、`tests/integration/test_tenant_users_backfill.py` |
| **DB 变更** | `tenant_users(id, tenant_id, user_id, status, is_primary, joined_at, removed_at, created_at)`；`UNIQUE(tenant_id,user_id)`；索引 `(user_id)`、`(tenant_id,status)` |
| **步骤** | 1) 模型；2) 迁移（upgrade/downgrade）；3) 回填 `INSERT ... ON CONFLICT DO NOTHING`；4) Service；5) 测试 |
| **依赖** | T-MT-001 |
| **验收** | 行数等于 users；重复执行不报错；现有测试全绿 |
| **测试命令** | `uv run alembic upgrade head && uv run pytest tests/integration/test_tenant_users_backfill.py -q` |
| **回滚** | `alembic downgrade -1`（删表，users 未改） |
| **风险** | 大表回填锁 → 分批；先 staging |
| **Trae 提示词** | 「新增 TenantUser 模型与 Alembic 迁移，字段与索引严格按 07 文档；回填 SQL 必须 ON CONFLICT DO NOTHING；不改 users 表；补集成测试验证行数与幂等。」 |

---

## T-MT-003 · Token 类型隔离与租户声明

| 字段 | 内容 |
|------|------|
| **背景** | refresh token 无 tenant_id，可绕过租户过滤 |
| **代码位置** | `core/security.py:74-105`、`deps/auth.py:54-64`、`modules/auth/service.py:184,241,388`、`modules/notify/router.py:79`、`modules/asr/router.py` |
| **当前问题** | 不校验 `type`；`payload.get("tenant_id")` 可为 None |
| **预期实现** | `type=access/refresh`；新增 `decode_access_token`；notify/asr 同步 |
| **修改文件** | 上述 5 个文件 |
| **新增文件** | `tests/unit/test_security_token_type.py`、`tests/integration/test_token_type_isolation.py` |
| **DB 变更** | 无 |
| **步骤** | 1) `create_access_token` 写 `type`；2) `decode_access_token` 校验类型与 tenant_id；3) 依赖替换；4) 兼容无 type 旧 token（120 分钟内）；5) 测试 |
| **依赖** | 无（可与 T-MT-002 并行） |
| **验收** | refresh 访问业务端点 401；旧 access 仍可用；正常链路通过 |
| **测试命令** | `uv run pytest tests/unit/test_security_token_type.py tests/integration/test_token_type_isolation.py -q` |
| **回滚** | revert 单提交 |
| **风险** | 兼容分支写错导致全员掉线 → 先 staging 用旧 token 验证 |
| **Trae 提示词** | 「按 07 文档实现 token 类型隔离：access 写 type=access，refresh 写 type=refresh；新增 decode_access_token 并替换 get_current_user/get_optional_user/notify/asr；无 type 的旧 token 仅在含 tenant_id 时放行并注释 120 天后删除。补两组测试。」 |

---

## T-MT-004 · 可信租户上下文与成员校验

| 字段 | 内容 |
|------|------|
| **背景** | header 可指定租户但不校验成员；上下文被写两次 |
| **代码位置** | `middleware/tenant_middleware.py:24-150`、`deps/auth.py:40-66`、`modules/auth/router.py`、`modules/tenant/service.py` |
| **当前问题** | header 决定未认证路由的数据范围；无成员校验；禁用租户未拦截 |
| **预期实现** | header 仅提示；`verify_membership`；`POST /auth/switch-tenant`；租户禁用拒绝 |
| **修改文件** | 中间件、`deps/auth.py`、`auth/router.py`、`auth/service.py`、`tenant/service.py` |
| **新增文件** | `tests/integration/test_membership_and_switch.py` |
| **DB 变更** | 读 `tenant_users`、`tenants.status` |
| **步骤** | 1) 中间件只 `request.state.tenant_hint`；2) 认证依赖校验 `type`、`tenant_id`、成员、租户状态；3) 切换接口签发新 token 并拉黑旧；4) 测试 |
| **依赖** | T-MT-002、T-MT-003 |
| **验收** | 非成员 403；禁用租户 403；切换后旧 token 401；单租户用户无感 |
| **测试命令** | `uv run pytest tests/integration/test_membership_and_switch.py -q` |
| **回滚** | 开关 `MT_ENFORCE_MEMBERSHIP=false` 降级为只校验 tenant_id |
| **风险** | 老用户无 tenant_users 行 → 回填必须先完成 |
| **Trae 提示词** | 「改造租户上下文：中间件只记录 header 提示，不写 ContextVar；认证依赖校验 access 类型、tenant_id、tenant_users 成员、tenant.status；新增 switch-tenant 接口并拉黑旧 access。提供 MT_ENFORCE_MEMBERSHIP 开关，默认 false，测试时开启。」 |

---

## T-MT-005 · 数据访问层 fail-closed

| 字段 | 内容 |
|------|------|
| **背景** | 空租户时全局过滤与 45 处 `if tenant_id:` 都跳过 |
| **代码位置** | `core/tenant_query.py:40-45`、`core/base_repository.py:396-417`、12 文件（`schedule/repository.py:124-127` 等） |
| **当前问题** | 单点遗漏即全表读取 |
| **预期实现** | 新增 `require_tenant_id()`、`apply_tenant_scope(query, tenant_id)`；ORM 事件在已认证请求中空租户抛错 |
| **修改文件** | 上述 14 个文件 |
| **新增文件** | `tests/unit/test_tenant_guard.py`、`tests/integration/test_cross_tenant_reads.py` |
| **DB 变更** | 无 |
| **步骤** | 1) 新增 helper；2) 逐文件替换 `if tenant_id:`；3) 事件拦截；4) 测试 |
| **依赖** | T-MT-003、T-MT-004 |
| **验收** | 未设置租户调用抛错；A 租户读不到 B 数据；全部测试绿 |
| **测试命令** | `uv run pytest tests/unit/test_tenant_guard.py tests/integration/test_cross_tenant_reads.py -q` |
| **回滚** | 按文件分批 revert |
| **风险** | 定时任务/脚本未设置上下文会报错 → 同步 T-MT-009 |
| **Trae 提示词** | 「新增 require_tenant_id/apply_tenant_scope；把 12 个文件 45 处 if tenant_id: 改为 fail-closed；ORM 事件在已认证请求（ContextVar 标记）空租户时抛 TenantContextError。分批提交，每批跑测试。」 |

---

## T-MT-006 · user_roles / roles 租户作用域

| 字段 | 内容 |
|------|------|
| **背景** | 可把 A 租户角色分配给 B 租户用户 |
| **代码位置** | `modules/auth/models.py:13-56`、`modules/role/service.py`、`modules/admin/service.py` |
| **当前问题** | `user_roles` 无 tenant；无 `role.tenant_id` 校验 |
| **预期实现** | `user_roles.tenant_id` 回填；Service 校验 `role.tenant_id IS NULL OR = 目标` |
| **修改文件** | 模型、迁移、role/admin Service |
| **新增文件** | `tests/integration/test_role_tenant_scope.py` |
| **DB 变更** | `user_roles.tenant_id`（可空→回填） |
| **步骤** | 1) 加列；2) 回填 `COALESCE(role.tenant_id, user.tenant_id)`；3) Service 校验；4) 测试 |
| **依赖** | T-MT-002 |
| **验收** | 跨租户分配 403；系统角色仅平台管理员可分配 |
| **测试命令** | `uv run pytest tests/integration/test_role_tenant_scope.py -q` |
| **回滚** | 删列 |
| **风险** | 存量跨租户分配 → 先跑 04 §0.1 第 4 条 |
| **Trae 提示词** | 「为 user_roles 增加 tenant_id 并回填；在角色分配入口校验 role.tenant_id 属于 NULL 或目标租户；补跨租户分配失败用例。」 |

---

## T-MT-007 · 执行记录与审计租户化

| 字段 | 内容 |
|------|------|
| **背景** | `tool_executions` 无 tenant；`audit_logs.tenant_id` 可空 |
| **代码位置** | `ai/harness/models.py:30-46`、`modules/notification/models.py:14` |
| **当前问题** | 无法按租户审计 Agent 行为 |
| **预期实现** | 两表加/回填 tenant_id 并收紧 NOT NULL |
| **修改文件** | 模型、`ai/harness/recorder.py`、`modules/notification/service.py` |
| **新增文件** | 迁移、`tests/integration/test_audit_tenant_scope.py` |
| **DB 变更** | 见 04 M2/M3 |
| **步骤** | 1) 加列；2) 回填 from users；3) 写入处赋当前租户；4) 索引；5) 测试 |
| **依赖** | T-MT-002 |
| **验收** | 每条记录 tenant_id 非空且与执行上下文一致 |
| **测试命令** | `uv run pytest tests/integration/test_audit_tenant_scope.py -q` |
| **回滚** | 保留新列（可空） |
| **风险** | 无 user_id 的历史行 → 留 NULL 并报告 |
| **Trae 提示词** | 「给 tool_executions 与 audit_logs 增加 tenant_id 并回填（来源 users.tenant_id）；写入点使用当前上下文租户；加 (tenant_id, created_at) 索引；无法回填的行输出清单，暂不收紧 NOT NULL。」 |

---

## T-MT-008 · Agent 会话与工具参数隔离

| 字段 | 内容 |
|------|------|
| **背景** | Redis 会话键无租户；工具参数可带 tenant_id |
| **代码位置** | `ai/agent/session.py:39-47`、`ai/agent/loop.py:37,271`、`ai/mcp_server.py:413-449,941` |
| **当前问题** | 同一用户跨机构串会话；参数剥离无测试 |
| **预期实现** | 新 key 含 tenant；硬校验工具参数不含身份字段；`_gate` 校验 ContextVar 与 ToolContext 一致 |
| **修改文件** | `session.py`、`runtime.py`、`mcp_server.py` |
| **新增文件** | `tests/unit/test_agent_tenant_isolation.py` |
| **DB 变更** | 无（依赖 T-MT-007） |
| **步骤** | 1) key 双写兼容；2) 参数断言；3) gate 校验；4) 测试 |
| **依赖** | T-MT-003、T-MT-007 |
| **验收** | 跨租户历史不互通；传 tenant_id 被剥离并记 blocked_argument |
| **测试命令** | `uv run pytest tests/unit/test_agent_tenant_isolation.py -q` |
| **回滚** | 保留旧 key 读取 |
| **风险** | 双写期间旧会话丢失 → TTL 1h 自然过渡 |
| **Trae 提示词** | 「会话/状态/锁 key 改为 ai:{kind}:t:{tenant}:u:{user}:{sid}，读取兼容旧 key；工具参数出现 user_id/tenant_id/roles 时剥离并在 tool_executions 记 blocked_argument；_gate 校验 ContextVar 与 ToolContext 租户一致。」 |

---

## T-MT-009 · Worker 与定时任务租户上下文

| 字段 | 内容 |
|------|------|
| **背景** | Worker 只显式传参，未设置 ContextVar；调度依赖手动设置 |
| **代码位置** | `modules/task/worker.py:209-210`、`modules/schedule/scheduler.py:68,124`、`modules/membership/scheduler.py` |
| **当前问题** | fail-closed 后会在 Worker 内抛错；上下文可能残留 |
| **预期实现** | 新增 `core/tenant_scope.py`；Worker/调度统一使用 |
| **修改文件** | worker、两个 scheduler |
| **新增文件** | `core/tenant_scope.py`、`tests/unit/test_tenant_scope.py` |
| **DB 变更** | 无 |
| **步骤** | 1) 实现 `tenant_scope`（恢复原值而非 None）；2) 接入；3) 测试 |
| **依赖** | T-MT-005 |
| **验收** | 连续跨租户 job 无残留；任务内 Repository 正常 |
| **测试命令** | `uv run pytest tests/unit/test_tenant_scope.py tests/integration/test_worker_claim_and_stale_write.py -q` |
| **回滚** | revert |
| **风险** | 嵌套 scope 恢复错误 → 用 ContextVar token 机制 |
| **Trae 提示词** | 「新增 tenant_scope 异步上下文管理器（set/reset token），Worker 与两个 scheduler 统一使用；补跨租户连续执行测试。」 |

---

## T-MT-010 · 前端机构选择与切换

| 字段 | 内容 |
|------|------|
| **背景** | 构建期写死 `dance-school`；无切换 |
| **代码位置** | `apps/student-web/src/config/tenant.ts:8`、`apps/admin-web/src/config/tenant.ts:8`、`packages/api-client/src/index.ts`（拦截器）、各端 stores |
| **当前问题** | 多机构需分别构建；无法切换 |
| **预期实现** | 登录后按成员关系选择；切换调用后端；清除业务缓存 |
| **修改文件** | 三端 + 小程序登录页/路由/store/api-client |
| **新增文件** | 机构选择组件、`switchTenant` action |
| **DB 变更** | 无 |
| **步骤** | 1) 登录响应带 tenants；2) 多租户时跳选择页；3) 切换接口；4) 清缓存重载；5) 单机构无感 |
| **依赖** | T-MT-004 |
| **验收** | 单机构无感；多机构可选可切；切换后无旧数据残留 |
| **测试命令** | `pnpm --filter ./apps/student-web build && pnpm --filter ./apps/miniapp type-check` |
| **回滚** | 保留 `VITE_TENANT_SLUG` 兜底 |
| **风险** | 4 端回归量大 → 先 student-web + 小程序 |
| **Trae 提示词** | 「登录响应增加 tenants；多机构时展示选择页；实现 switchTenant 调用后端并清理 Pinia/缓存后重载；保留 VITE_TENANT_SLUG 作为单机构兜底。四端均需 vue-tsc/build 通过。」 |

---

## T-MT-011 · 租户内唯一约束与索引

| 字段 | 内容 |
|------|------|
| **背景** | courses/classrooms 可同租户重名 |
| **代码位置** | `modules/course/models.py` |
| **当前问题** | 无租户内唯一 |
| **预期实现** | 查重后建部分唯一索引 |
| **修改文件** | 模型、迁移 |
| **新增文件** | `tests/integration/test_tenant_unique_constraints.py` |
| **DB 变更** | `uq_courses_tenant_name`、`uq_classrooms_tenant_name` |
| **步骤** | 1) 查重 SQL；2) 迁移；3) 冲突返回 409；4) 测试 |
| **依赖** | T-MT-005 |
| **验收** | 同租户重名 409；跨租户同名成功 |
| **测试命令** | `uv run pytest tests/integration/test_tenant_unique_constraints.py -q` |
| **回滚** | DROP INDEX |
| **风险** | 存量重名 → 必须先人工清理 |
| **Trae 提示词** | 「先输出 courses/classrooms 重名清单；确认后添加部分唯一索引 (tenant_id,name) WHERE deleted_at IS NULL；Service 捕获 IntegrityError 返回 409。」 |

---

## T-MT-012 · 双租户测试套件

| 字段 | 内容 |
|------|------|
| **背景** | conftest 只建一个租户，跨租户问题无法被发现 |
| **代码位置** | `tests/conftest.py:126-138` |
| **当前问题** | 无隔离回归 |
| **预期实现** | 双租户 fixture + 读写/越权/Agent 用例 |
| **修改文件** | `tests/conftest.py`、`tests/membership_support.py` |
| **新增文件** | `tests/integration/test_cross_tenant_reads.py`（扩充）、`test_cross_tenant_writes.py`、`test_agent_cross_tenant.py` |
| **DB 变更** | 无 |
| **步骤** | 见 08 测试矩阵 |
| **依赖** | T-MT-003–T-MT-009 |
| **验收** | 08 中 H 级用例 100% 自动化通过 |
| **测试命令** | `uv run pytest tests/integration -q -k "cross_tenant"` |
| **回滚** | 测试不影响生产 |
| **风险** | 测试数据污染 → 每用例独立租户 |
| **Trae 提示词** | 「扩展 conftest 支持双租户（tenant-a/tenant-b）与各自用户；按 08 矩阵实现跨租户读写与 Agent 用例；断言必须检查响应为空或 403，不能只看状态码。」 |

---

## T-MT-013 · 生产迁移演练与执行

| 字段 | 内容 |
|------|------|
| **背景** | 04 的迁移必须可恢复、可重复 |
| **代码位置** | `alembic/versions/`、`.github/workflows/deploy.yml:158-205` |
| **当前问题** | 部署先起容器后迁移 |
| **预期实现** | staging 演练 + 迁移前置 + 回滚 tag |
| **修改文件** | `deploy.yml`（迁移顺序） |
| **新增文件** | `docs/ai-workflow/multi-tenant-upgrade/runbook.md` |
| **DB 变更** | 执行 04 M1–M4 |
| **步骤** | 1) 备份；2) staging 演练；3) 迁移前置；4) 生产执行；5) 验证 SQL；6) 回归 |
| **依赖** | T-MT-001–T-MT-011 |
| **验收** | 演练一次通过；生产迁移后单租户链路正常 |
| **测试命令** | `alembic upgrade head && uv run pytest tests/integration -q` |
| **回滚** | 代码回滚到上一 tag；数据层仅增 |
| **风险** | 大表锁 → lock_timeout + 分批 |
| **Trae 提示词** | 「编写 runbook（备份/演练/执行/验证/回滚），并调整 deploy 为先迁移后切换容器；不要执行生产迁移，只改流程与文档。」 |
