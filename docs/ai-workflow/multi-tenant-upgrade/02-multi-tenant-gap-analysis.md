# 02 · 多租户差距分析

> 基线 `56b8a69`。证据编号与 `01-current-multi-tenant-audit.md` 对应。
> 风险等级：**H** 高风险（跨租户泄露/数据丢失/无法上线）｜**M** 中风险｜**L** 低风险。

## 1. 核心判断

现有代码**具备租户基础设施，但不具备多租户身份模型**：
- 数据层：`tenant_id` 基本齐全，但过滤是 **fail-open**（空租户即全表）。
- 身份层：**一个用户只属于一个租户**，无成员表、无切换，第二家机构无法接入同一账号体系。
- 边界层：header 可自由指定租户且不校验成员关系；refresh token 不带租户。

因此"加第二家机构"在当前实现下会同时触发身份表达失败与数据泄露风险。

---

## 2. 高风险问题

### H1 · Refresh Token 无租户声明，可跨租户读取（已验证代码路径）
- **现状**：`decode_token` 只校验签名/过期；`get_current_user` 不校验 `type`，用 `payload.get("tenant_id")` 写入上下文（`deps/auth.py:54-62`）。refresh token 只含 `user_id`（`auth/service.py:184,241,388`）。
- **后果**：上下文租户变为 `None` → `core/tenant_query.py:43` 跳过过滤；12 个文件 45 处 `if tenant_id:` 同样跳过 → 无 RBAC 装饰器的读端点返回**全部租户**数据（如 `GET /api/v1/schedules`，`schedule/router.py:91-115`）。
- **影响**：任意注册用户用自己 7 天有效的 refresh token 即可读取其他机构排期等数据。
- **修复方向**：access token 增加 `type=access`；认证只接受 access 且必须有 `tenant_id`；refresh 仅用于换发。
- **关联**：与多租户改造强耦合，必须作为 P2 的第一个任务。

### H2 · 无成员关系模型，无法表达"一人多机构"
- **现状**：`users.tenant_id NOT NULL` 外键（`user/models.py:30-32`）；无 `tenant_users`/membership 表（全仓无匹配）。
- **后果**：同一手机号在两家机构必须建两个 user 记录；教师跨机构授课、老板多店管理都无法表达；登录必须指定 `tenant_slug`（`auth/schemas.py:43-45`）。
- **影响**：产品上无法卖"多机构"套餐；数据上同一自然人多条身份，统计与权限割裂。
- **修复方向**：新增 `tenant_users`（user_id, tenant_id, status, 主机构标记），users 表保留 `tenant_id` 作为"主机构"兼容字段，逐步迁移。
- **注意**：不要直接删除 `users.tenant_id`，否则会破坏现有登录与所有 `TenantAwareRepository` 查询。

### H3 · 租户过滤 fail-open
- **现状**：`core/tenant_query.py:40-45` 空租户直接 return；45 处 `if tenant_id:` 手写查询同样跳过（`schedule/repository.py:124-127` 等 12 文件）。
- **后果**：任何"忘记设置上下文"的路径（异步任务、CLI 脚本、异常分支）都退化为全表查询。
- **影响**：单点失误 = 全租户数据泄露；这是 H1 能成立的结构性原因。
- **修复方向**：新增 `require_tenant_id()`；Repository/Service 手写查询改为 fail-closed；ORM 事件在"已认证请求"中空租户时抛错并记录。

### H4 · 请求头租户不受成员关系约束
- **现状**：中间件按 `x-tenant-id`/`x-tenant-slug` 查租户并写入上下文（`tenant_middleware.py:116-150`），不校验当前用户是否属于该租户。
- **后果**：① 对仅走中间件的路由，header 直接决定数据范围；② 对已认证路由，`get_current_user` 又用 JWT 覆盖，形成"同请求两次写入"的隐式语义，易被后续维护者误解。
- **影响**：一旦新增"仅依赖中间件"的端点（如公开课程页），即成为跨租户读取入口。
- **修复方向**：明确 header 仅作**提示**；认证后必须以 JWT 的 tenant 为准并校验成员关系；禁止未认证端点使用租户数据。

### H5 · Agent 侧租户覆盖不全
- **现状**：`tool_executions` 无 `tenant_id`（`ai/harness/models.py:30-46`）；会话键 `ai:session:{user_id}:{session_id}` 无租户（`ai/agent/session.py:39-47`）；RAG `Retriever.search()` 无租户参数（`ai/rag/retriever.py`）；Worker 不设置 ContextVar（`task/worker.py:209-210`）。
- **后果**：同一用户跨机构时会话串台；工具执行记录无法按租户审计；RAG 一旦接入即跨租户召回；Worker 内 `TenantAwareRepository` 可能因空上下文抛错或退化为全表。
- **修复方向**：见 `05-agent-multi-tenant-isolation.md`。

### H6 · 无任何跨租户自动化测试
- **现状**：`tests/conftest.py:126-138` 只建 `dance-school` 一个租户；集成测试硬编码同一 slug（`tests/integration/test_order_fk_membership_card.py:45`）。
- **后果**：H1/H3 这类问题不会被 CI 发现。
- **修复方向**：新增双租户 fixture + 跨租户读写用例（见 08）。

---

## 3. 中风险问题

| ID | 问题 | 证据 | 影响 | 修复方向 |
|----|------|------|------|---------|
| M1 | `user_roles` 无租户维度，可把 A 租户角色分配给 B 租户用户 | `auth/models.py:41-56` | 越权提权 | 增加 `tenant_id` 或用复合唯一 + Service 校验 role.tenant_id |
| M2 | `roles.tenant_id` 可空，全局角色与租户角色混用，缺少规则文档 | `auth/models.py:13-26` | 权限口径不清 | 明确：`is_system`/全局角色仅平台管理员可分配 |
| M3 | `audit_logs.tenant_id` 可空，无索引 | `notification/models.py:14` | 审计无法按租户检索 | 回填 + NOT NULL + `(tenant_id, created_at)` 索引 |
| M4 | `courses`/`classrooms` 无租户内名称/编号唯一约束 | `course/models.py` | 同机构可建重名课程 | 增加 `(tenant_id, name)` 部分唯一（先查重） |
| M5 | `bookings.membership_card_id` 无复合租户外键 | `booking/models.py:64` | 理论上可关联他租户卡 | 应用层校验 + 后续评估复合 FK |
| M6 | 前端构建期写死机构 slug，无切换 | `apps/student-web/src/config/tenant.ts:8`、`apps/admin-web/src/config/tenant.ts:8` | 多机构需分别构建 | 改为登录选择 + 运行时切换 |
| M7 | 定时任务依赖手动 `set_tenant_id`，遗漏即全表 | `schedule/scheduler.py:68,124` | 与 H3 同类 | 统一 `tenant_scope()` 上下文管理器 + 单测 |
| M8 | 无 RLS；应用层是唯一防线 | 全仓无 `CREATE POLICY` | 单点失误无兜底 | P3 后评估 RLS（见 09 D6） |

## 4. 低风险问题

| ID | 问题 | 证据 | 说明 |
|----|------|------|------|
| L1 | `Tenant.slug` 全局唯一但无格式约束 | `tenant/models.py:22` | 建议 `^[a-z0-9-]{3,50}$` + 保留字 |
| L2 | `tenants.settings` JSONB 无 schema | `tenant/models.py:34` | 建议 Pydantic 校验 |
| L3 | 租户禁用后 token 仍有效 | `tenant_middleware.py:139` | 需在认证依赖中校验 `tenant.status` |
| L4 | `SKIP_TENANT_PATHS` 含 `/api/v1/auth/me` | `tenant_middleware.py:24-38` | 该端点依赖 JWT，无泄露；但清单应注释原因 |

---

## 5. 与既有审计的关系

| 已有结论 | 本文对应 | 说明 |
|---------|---------|------|
| `project-audit/02` S-1 | H1 | 同一问题，本文从多租户角度给出完整修复序列 |
| `project-audit/02` T-1 | H3 | 同一问题 |
| `project-audit/02` A-4（工具角色码） | H5 关联 | Agent 权限需改为权限码，租户校验独立 |
| `project-audit/02` 多租户 fail-open | H3/H4 | 已升级为独立改造主线 |

## 6. 风险排序建议

```
H2（身份模型）→ H1（token）→ H3（fail-closed）→ H4（header 语义）
→ H5（Agent）→ H6（测试）
M1/M2 → M3 → M6 → M4/M5 → M7 → M8（RLS 评估）
```

**理由**：H2 决定数据模型，必须先定；H1 是当前唯一可被外部利用的路径；H3 是纵深防御；H4 是语义澄清；H5/H6 保证 Agent 与回归安全。
