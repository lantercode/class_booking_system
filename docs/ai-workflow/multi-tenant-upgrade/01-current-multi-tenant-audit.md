# 01 · 现有系统多租户实现审计

> 审计日期：2026-12-15 ｜ 基线：`56b8a69` ｜ 方式：只读代码审查，未运行服务、未改代码/数据库
> 标记：**已实现** / **部分实现** / **未实现** / **待验证**
> 所有结论均附真实路径与行号；无法从代码确定的标「待人工确认」。

## 0. 一句话结论

**当前系统是"带租户字段的单租户应用"，不是多租户 SaaS。**

租户基础设施（Tenant 表、`tenant_id` 列、中间件、ContextVar、ORM 自动过滤）**已经存在且大部分正确**，但身份模型是"一个用户属于且仅属于一个租户"（`users.tenant_id NOT NULL`，无成员表），登录必须指定 `tenant_slug`，前端把 `dance-school` 写死为默认值，种子数据只有一个租户。**因此第二个机构接入时，系统在身份层就无法表达"同一人属于多个机构"，在数据层则存在多条 fail-open 路径。**

## 1. 数据库模型审计

### 1.1 租户基类

| 项 | 现状 | 证据 |
|----|------|------|
| `Tenant` 表 | 已实现：`id/public_id/name/slug/logo_url/contact_phone/contact_email/status/plan/settings` | `modules/tenant/models.py:13-37` |
| `slug` 唯一 | 已实现 | `modules/tenant/models.py:22` |
| `TenantMixin` | 已实现：`tenant_id BIGINT NOT NULL, FK tenants.id ON DELETE CASCADE, index=True` | `shared/base_model.py:22-27` |

### 1.2 各业务表 `tenant_id` 覆盖

| 表 | tenant_id | 可空 | 租户内唯一约束 | 含 tenant 的索引 | 证据 |
|----|----------|------|---------------|-----------------|------|
| `tenants` | 自身 | — | `slug` 全局唯一 | `idx_tenants_status` | `tenant/models.py:13-37` |
| `users` | ✅ NOT NULL | 否 | `uq_users_tenant_phone`、`uq_users_tenant_email`（部分索引，`deleted_at IS NULL`） | `idx_users_tenant_status` | `user/models.py:30-64` |
| `roles` | ✅ **可空**（支持全局角色） | 是 | `(COALESCE(tenant_id,0), code)` 唯一 | 有 | `auth/models.py:13-26` |
| `user_roles` | ❌ 无 | — | 未约束重复分配以外 | 无 | `auth/models.py:41-56` |
| `permissions` / `role_permissions` | ❌ 无（全局） | — | code 全局唯一 | — | `auth/models.py:31-74` |
| `courses` | ✅（TenantMixin） | 否 | 无租户内 code 唯一 | `idx_schedules_*` 见下 | `course/models.py` |
| `course_types` / `course_categories` | ✅（TenantMixin） | 否 | — | — | `course/models.py` |
| `classrooms` | ✅（TenantMixin） | 否 | 无租户内名称唯一 | — | `course/models.py` |
| `course_schedules` | ✅ NOT NULL | 否 | — | `idx_schedules_tenant_start`、`_teacher_start`、`_classroom_start` | `schedule/models.py:75-77` |
| `bookings` | ✅ NOT NULL | 否 | `uq_bookings_schedule_student_active`（**不含 tenant_id**，靠 schedule_id 全局唯一保证） | `idx_bookings_student/schedule` 含 tenant | `booking/models.py:81-89` |
| `booking_reschedules` | ✅ | 否 | — | 含 tenant | `booking/models.py:129-143` |
| `idempotency_keys` | ✅ | 否 | `(tenant_id, scope, key)` 唯一 | 含 tenant | `booking/models.py:150-181` |
| `membership_card_products` | ✅ | 否 | — | `idx_products_tenant_*` | `membership/models.py:83-142` |
| `membership_cards` | ✅ | 否 | — | `idx_cards_*` 含 tenant | `membership/models.py:146-245` |
| `membership_card_transactions` | ✅ | 否 | 含幂等键部分唯一 | `idx_transactions_*` 含 tenant | `membership/models.py:268-320` |
| `membership_card_freezes` | ✅ | 否 | — | 含 tenant | `membership/models.py:326-361` |
| `teacher_profiles` / `student_profiles` | ✅ | 否 | — | — | `teacher/models.py`、`student/models.py` |
| `notifications` | ✅（TenantMixin） | 否 | — | — | `notification/models.py` |
| `audit_logs` | ⚠️ **可空** | 是 | — | 无 | `notification/models.py:14` |
| `orders` | ✅ | 否 | — | `idx_orders_*` 含 tenant | `order/models.py:66-67`（模块未接线） |
| `payments` | ✅（TenantMixin） | 否 | — | — | `payment/models.py:24`（模块未接线） |
| `file_objects` | ✅ | 否 | — | — | `upload/models.py:29` |
| `home_configs` | ✅ | 否 | — | — | `home_config/models.py` |
| `job_queue` | ✅ | 否 | `uq_job_queue_tenant_idempotency` | `idx_job_queue_tenant_status` | `task/models.py:50-56` |
| `tool_executions` | ❌ **无 tenant_id** | — | — | 仅 session/tool/status | `ai/harness/models.py:30-46` |
| `tenants` | — | — | — | — | — |

### 1.3 重点问题回答

| # | 问题 | 结论 | 证据 |
|---|------|------|------|
| 1 | Tenant 表是否真实存在 | 已实现 | `tenant/models.py:13` |
| 2 | tenant_id 是否覆盖业务表 | 大部分已实现；`tool_executions` 缺失 | 见 1.2 |
| 3 | 哪些表缺 tenant_id | `permissions`、`role_permissions`（全局合理）、`user_roles`（见 1.3.8）、`tool_executions`（**不合理**） | 同上 |
| 4 | 是否允许 NULL | `roles.tenant_id`、`audit_logs.tenant_id` 可空；其余业务表 NOT NULL | `auth/models.py:13`、`notification/models.py:14` |
| 5 | 跨租户外键风险 | **存在**：`user_roles.role_id` 可指向其他租户的 role；`bookings.membership_card_id` 无复合 FK 约束；`tool_executions` 无租户列 | `auth/models.py:50-52`、`booking/models.py:64` |
| 6 | 租户内唯一约束 | 部分实现：users 手机号/邮箱、roles code、idempotency key 已租户化；courses/classrooms 无租户内编号唯一 | 见 1.2 |
| 7 | 索引是否含 tenant_id | 大多数高频表已含；`tool_executions`、`audit_logs` 无 | 见 1.2 |
| 8 | 用户与租户关系 | **1:N 反向**：`users.tenant_id` 外键，一个用户只能属于一个租户 | `user/models.py:30-32` |
| 9 | 一个用户能否加入多个机构 | **未实现**：无 TenantUser / Membership 表 | 全仓 grep 无结果 |
| 10 | Role/UserRole 是否租户作用域 | Role 部分实现（可空 + COALESCE 唯一）；UserRole **无租户维度**，无法阻止跨租户分配 | `auth/models.py:13-56` |

## 2. 认证与租户上下文审计

| 项 | 结论 | 证据 |
|----|------|------|
| JWT access 字段 | `user_id`、`tenant_id`、`exp`、`role_id?` | `auth/service.py:159,181,239-241`、`deps/auth.py:62-64` |
| JWT refresh 字段 | **仅 `user_id` + `type=refresh`**，无 tenant_id | `core/security.py:105`、`auth/service.py:184,241,388` |
| 登录是否确定租户 | 已实现：`LoginRequest.tenant_slug` 必填，先查租户再查用户 | `auth/schemas.py:40-52`、`auth/service.py:202-242` |
| 请求头 | `x-tenant-id`（数字）或 `x-tenant-slug`（字符串） | `tenant_middleware.py:116-150` |
| 是否默认固定 tenant_id | 后端**未发现**硬编码；前端有 `'dance-school'` 兜底 | `apps/student-web/src/config/tenant.ts:8`、`apps/admin-web/src/config/tenant.ts:8` |
| ContextVar 是否真实使用 | 已实现：`set_tenant_id` 在中间件与 `get_current_user` 两处写入 | `tenant_middleware.py:94`、`deps/auth.py:62` |
| 中间件是否清理 | 已实现：`finally: set_tenant_id(None)` | `tenant_middleware.py:100-103` |
| 上下文污染风险 | **存在**：定时任务/Worker 内部依赖手动 `set_tenant_id`；Worker 未设置 ContextVar（见 2.4） | `schedule/scheduler.py:68,124`、`task/worker.py:209-210` |
| 能否伪造请求头越权 | **可**：中间件只按 header 查租户并写入上下文，**不校验用户成员关系**；但认证路由会被 `get_current_user` 用 JWT tenant 覆盖 → 见下方说明 | `tenant_middleware.py:116-150`、`deps/auth.py:62` |

**关键机制（事实）**：同一请求里租户上下文被写两次——中间件按 header 写，`get_current_user` 按 JWT 覆盖。因此**对已认证路由，header 实际不生效**（JWT 为准）；但对只走中间件、不做认证的路由，header 决定租户。是否存在这类路由需逐个核对，已知 `SKIP_TENANT_PATHS` 不含 `/api/v1/courses`（`tenant_middleware.py:24-38`）。

**高风险**：refresh token 无 `tenant_id`，`get_current_user` 用 `payload.get("tenant_id")` 写入 `None`，覆盖中间件设置的租户 → 全局过滤与 `if tenant_id:` 均跳过（`deps/auth.py:62`、`core/tenant_query.py:43`）。详见 02-H1。

## 3. 数据访问层审计

| 机制 | 现状 | 证据 |
|------|------|------|
| `TenantAwareRepository` | 已实现：`_get_tenant_id()` 为空时 raise | `core/base_repository.py:396-417` |
| 继承覆盖 | 44 处引用；**`modules/auth/repository.py` 未继承** | grep 结果 |
| ORM 全局过滤 | 已实现但 **fail-open**：`if not current_tenant_id: return` | `core/tenant_query.py:40-45` |
| 手写查询过滤 | **fail-open**：12 个文件 45 处 `if tenant_id:`，为空即不过滤 | `schedule/repository.py:124-127`、`booking/repository.py`、`user/repository.py` 等 |
| SELECT 自动限租户 | 部分实现（仅经 `do_orm_execute` 的 ORM 查询） | `core/tenant_query.py:29-84` |
| UPDATE/DELETE 租户条件 | 依赖 Repository 显式条件；未发现统一拦截 | `base_repository.py` |
| 按 ID 查询校验归属 | 部分实现：`TenantAwareRepository.get_by_id` 带租户条件；手写查询需自行校验 | `base_repository.py:421` |
| 批量/统计 | 部分实现：`count()` 走 TenantAware；手写聚合需核对 | `admin/service.py:304-350` |
| 绕过 Repository 的直接 SQL | 存在但为参数化 `text()`（部分索引/DDL 用），未发现字符串拼接注入 | grep 结果 |
| 前端传 tenant_id 决定范围 | 未发现：业务入参无 tenant_id；租户来自 header/JWT | 路由签名检查 |

**结论**：数据访问层"有机制但不强制"。任何一处 `if tenant_id:` 在空租户下都会退化为全表查询，这是当前最需要收敛的结构性风险。

## 4. 前端审计

| 项 | 现状 | 证据 |
|----|------|------|
| 登录后如何获取租户 | 登录页提交 `tenant_slug`；后端返回 token | `auth/service.py:202-242` |
| API 自动注入 | `x-tenant-slug` 取自 `localStorage.tenantSlug` | `packages/api-client/src/index.ts`（请求拦截器） |
| 租户切换 | **未实现**：全仓未发现切换 UI / 接口 | grep 无结果 |
| Pinia 是否存租户 | 已实现：`tenantSlug` 存 `localStorage` 与 Pinia | `student-web/src/stores/user.ts` |
| 刷新是否保留租户 | 保留（access 里含 tenant_id） | `auth/service.py:387` |
| 路由权限是否与租户关联 | **未实现**：仅 `requiresAuth` | `student-web/src/router` |
| 跨机构是否可能看到数据 | 依赖后端；前端无隔离能力 | — |
| 小程序如何确定机构 | `VITE_TENANT_SLUG` 构建期注入，缺失回退 `'dance-school'` | `apps/miniapp` 环境变量、`config/tenant.ts:8` |
| 硬编码租户 ID | 未发现数字 ID；存在 slug 硬编码兜底 | 同上 |

**结论**：前端是"单机构应用"的形态——构建期确定机构，运行期无切换。多机构必须新增选择/切换流程。

## 5. Agent / MCP 审计

| # | 问题 | 结论 | 证据 |
|---|------|------|------|
| 1 | Agent 能否确定当前用户/租户 | 部分实现：`ToolContext` 来自认证 `current_user` | `ai/agent/runtime.py:112-136`、`modules/ai/router.py:63` |
| 2 | 工具执行是否重新验证 | 部分实现：`_gate` 校验认证/角色/租户/用户归属 | `ai/mcp_server.py:413-449` |
| 3 | 工具能否传入其他 tenant_id | 未实现风险：身份字段被剥离（`loop.py:37,271`），但**无权限码校验**，按角色码放行 | `mcp_server.py:397-410` |
| 4 | 能否读取其他租户数据 | 依赖 Service/Repository 的租户过滤；空租户下同上 fail-open | — |
| 5 | Redis Key 是否含租户 | **未实现**：会话键为 `ai:session:{user_id}:{session_id}` | `ai/agent/session.py:39-47` |
| 6 | Agent Session 是否按租户隔离 | 未实现（仅按 user） | 同上 |
| 7 | RAG 是否租户过滤 | **未实现**（stub）：`search()` 无 tenant 参数 | `ai/rag/retriever.py:1-20` |
| 8 | 向量库跨租户召回 | 未实现（未接入）；若按现状接入必然跨租户 | 同上 |
| 9 | Worker 是否保留租户上下文 | 部分实现：job 携带 `tenant_id` 并显式传参，**但未 `set_tenant_id`** | `task/worker.py:209-210` |
| 10 | SSE/WS 是否验证租户 | 已实现：订阅键 `(tenant_id, user_id)`，tenant 取自 token | `notify/router.py:37-66,73-115` |
| 11 | 工具执行记录是否租户化 | **未实现**：`tool_executions` 无 `tenant_id` | `ai/harness/models.py:30-46` |

## 6. 测试覆盖现状

| 项 | 结论 | 证据 |
|----|------|------|
| 是否有跨租户测试 | **未实现**：`conftest` 只建一个租户 | `tests/conftest.py:126-138` |
| 是否有租户隔离断言 | 部分：`test_scheduler_tenant_isolation.py` 覆盖定时任务 | `tests/test_scheduler_tenant_isolation.py` |
| 集成测试租户 | 固定 `dance-school` | `tests/integration/test_order_fk_membership_card.py:45`、`tests/membership_support.py:38` |

## 7. 状态汇总

| 能力 | 状态 |
|------|------|
| Tenant 表与 `tenant_id` 列 | 已实现 |
| 租户内唯一约束/索引 | 部分实现 |
| 登录绑定租户 | 已实现 |
| 可信租户上下文（JWT 为准） | 部分实现（refresh 缺 tenant） |
| ORM 自动租户过滤 | 部分实现（fail-open） |
| Repository 强制租户 | 部分实现（空租户 raise，手写查询不强制） |
| 用户多机构成员关系 | 未实现 |
| 机构切换 | 未实现 |
| Agent 会话/记录租户化 | 未实现 |
| RAG 租户过滤 | 未实现（stub） |
| Worker 上下文 | 部分实现 |
| RLS | 未实现（未评估） |
| 跨租户测试 | 未实现 |
