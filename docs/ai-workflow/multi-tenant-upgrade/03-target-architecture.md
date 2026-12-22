# 03 · 目标多租户架构

> 原则：**共享数据库 + 共享 Schema + `tenant_id` 行级隔离**。不引入分库、微服务、独立 Schema。
> 目标：从"带租户字段的单租户应用"演进为"同一套代码、同一套表、多个机构独立使用"。

## 1. 总体架构

```mermaid
flowchart TB
  subgraph FE["前端（4 端）"]
    LOGIN["登录：手机号 + 密码<br/>机构由后端根据成员关系返回"]
    PICK["机构选择 / 切换"]
    APIC["api-client<br/>Authorization + x-tenant-id(提示)"]
  end

  subgraph API["FastAPI /api/v1"]
    MW["TenantMiddleware<br/>解析 header → 仅存入 request.state"]
    AUTH["get_current_user<br/>access token → user_id + tenant_id + member_id"]
    MEM["verify_membership()<br/>tenant_users 校验 + tenant.status"]
    RBAC["RBAC<br/>权限码 + 租户作用域"]
  end

  subgraph SVC["Service 层"]
    SS["ScheduleService / BookingService<br/>MembershipCardService ...<br/>显式接收 tenant_id"]
    AS["AgentRuntime<br/>ToolContext(tenant_id 来自认证)"]
  end

  subgraph REPO["数据访问层"]
    TR["TenantAwareRepository<br/>require_tenant_id() fail-closed"]
    Q["手写查询统一 helper<br/>with_tenant(query, tenant_id)"]
  end

  subgraph DB["PostgreSQL"]
    T1["tenants"]
    TU["tenant_users（新）"]
    BIZ["业务表：tenant_id NOT NULL + 租户内唯一 + 复合索引"]
    RLS["（可选）RLS 第二层"]
    AUD["audit_logs / tool_executions<br/>tenant_id NOT NULL"]
  end

  subgraph ASYNC["异步与实时"]
    JQ["job_queue（tenant_id）→ Worker 设置上下文"]
    SCHED["APScheduler → tenant_scope()"]
    BUS["Redis Pub/Sub（tenant, user）→ SSE/WS"]
  end

  LOGIN --> MW --> AUTH --> MEM --> RBAC --> SVC
  APIC --> MW
  PICK --> APIC
  SVC --> REPO --> DB
  AS --> REPO
  JQ --> SCHED
  BUS --> APIC
```

## 2. 身份与成员关系模型

### 2.1 表设计（演进而非重建）

| 表 | 变更 | 说明 |
|----|------|------|
| `tenants` | 保持 | 增加 slug 格式校验 |
| `users` | **保留 `tenant_id`**，语义改为"主机构" | 兼容现有 `TenantAwareRepository` 与登录；逐步弱化 |
| `tenant_users`（新） | `id, tenant_id, user_id, status(0停用/1正常), is_primary, joined_at, removed_at, UNIQUE(tenant_id,user_id)` | 成员关系唯一事实源 |
| `roles` | 保持（`tenant_id` 可空 = 系统角色） | 明确分配规则 |
| `user_roles` | 增加 `tenant_id`（可空，回填为 role 所属租户） | 或新增 `tenant_user_roles(tenant_user_id, role_id)`；推荐后者但改动更大，见 09 D2 |
| `permissions` | 保持全局 | 权限码本身与租户无关 |

### 2.2 角色作用域

| 角色类型 | `roles.tenant_id` | 谁可分配 |
|---------|------------------|---------|
| 平台管理员 `super_admin` | NULL（全局） | 平台运维，仅跨租户后台 |
| 机构管理员 `admin` | 租户 ID | 本机构 admin |
| 教师 `teacher` | 租户 ID | 本机构 admin |
| 学员 `student` | 租户 ID | 注册/本机构 admin |

**规则**：分配角色时必须校验 `role.tenant_id IS NULL OR role.tenant_id = 目标 tenant_id`，否则拒绝。

### 2.3 一人多机构

- 同一手机号在 `users` 中**仍唯一于租户**（现有 `uq_users_tenant_phone`）。
- 跨机构同一人：由 `tenant_users` 按手机号匹配或邀请绑定，第一阶段允许"同一人两条 user 记录，通过 `tenant_users` 关联到同一自然人不做强制"；第二阶段再评估 `user_identities`（手机号全局唯一表）。
- **不强制第一阶段解决"同一个 user_id 多租户"**，避免大规模数据合并风险（见 09 D3）。

## 3. 认证与租户上下文链路

```mermaid
sequenceDiagram
  participant C as 客户端
  participant A as API
  participant DB as PostgreSQL
  C->>A: POST /auth/login {phone, password}
  A->>DB: 按 phone 查 users（可能多租户命中）
  alt 命中多个租户
    A-->>C: 200 {tenants:[...], pick_token}
    C->>A: POST /auth/select-tenant {pick_token, tenant_id}
  end
  A->>DB: 校验 tenant_users.status=1 且 tenant.status=ACTIVE
  A-->>C: access_token(user_id, tenant_id, member_id, type=access)<br/>refresh_token(user_id, type=refresh)
  C->>A: 业务请求 Authorization + x-tenant-id
  A->>A: middleware 只记录 header，不写上下文
  A->>A: get_current_user 校验 type=access、tenant_id 必须存在
  A->>DB: verify_membership(user_id, tenant_id)
  A->>A: set_tenant_id(tenant_id) / set_user_id / set_role
  A->>A: RBAC（权限码 + 租户）
  A->>DB: Service → Repository（require_tenant_id）
```

### 3.1 各层职责

| 载体 | 职责 | 禁止 |
|------|------|------|
| JWT access | `user_id`、`tenant_id`、`member_id`、`type=access` | 不放角色权限明细（会过期不一致） |
| JWT refresh | `user_id`、`type=refresh` | 不得用于业务请求；换发时必须重新校验成员关系 |
| 请求头 `x-tenant-id` | **仅提示/日志/前端偏好** | 不得作为授权依据 |
| ContextVar | 请求内唯一可信租户来源 | 不得从请求体/header 直接写入 |
| Service 参数 | 显式 `tenant_id` 传递 | 不得省略后依赖隐式全局变量 |

### 3.2 切换机构

- `POST /auth/switch-tenant {tenant_id}`：校验成员关系 → 签发新 access（新 tenant_id），旧 access 拉黑；refresh 不换（或换发并拉黑旧）。
- 前端保存 `tenant_id` + `tenantSlug`，切换后清空业务缓存与 Pinia 业务 store。
- 切换失败返回 403，不降级。

## 4. 数据隔离设计

### 4.1 字段规范

- 所有租户业务表：`tenant_id BIGINT NOT NULL REFERENCES tenants(id)`。
- 全局表（`permissions`、`tenants`）无 `tenant_id`。
- `audit_logs`、`tool_executions`：`tenant_id NOT NULL`，历史数据回填。
- `roles.tenant_id`：保留可空（系统角色）。

### 4.2 约束与索引

| 类型 | 规范 | 示例 |
|------|------|------|
| 租户内唯一 | `UNIQUE(tenant_id, 业务键)`，软删除加 `WHERE deleted_at IS NULL` | `uq_courses_tenant_name` |
| 复合索引 | 高频查询前缀 `tenant_id` | `(tenant_id, start_at)` |
| 外键 | 业务 FK 尽量复合 `(tenant_id, id)` 或应用层校验 | `bookings.membership_card_id` |
| 部分唯一 | 与现有 `uq_bookings_schedule_student_active` 保持一致 | — |

### 4.3 三闸门

1. **Service 闸门**：所有方法显式接收 `tenant_id`（来自认证）。
2. **Repository 闸门**：`require_tenant_id()`；手写查询用 `apply_tenant_scope(query, tenant_id)`。
3. **数据库闸门**：约束 +（可选）RLS。

### 4.4 RLS 评估（结论：暂不启用，保留为第二层）

| 维度 | 评估 |
|------|------|
| 可行性 | PostgreSQL 支持 `CREATE POLICY ... USING (tenant_id = current_setting('app.tenant_id')::bigint)` |
| 连接池 | asyncpg + SQLAlchemy 连接复用，必须在**每个事务开始**执行 `SET LOCAL app.tenant_id = :tid`，事务结束自动失效；不能用 `SET`（会话级会残留） |
| 风险 | 漏设 `SET LOCAL` → 策略返回空（fail-closed，安全但会全站 500）；`current_setting(..., true)` 为空时需显式处理 |
| 与 ORM 过滤关系 | 两者并存为纵深防御，但调试困难、错误信息隐蔽 |
| 结论 | **第一阶段不启用**；待 H1/H3 修复、双租户测试稳定后，再以独立任务评估（09 D6） |

## 5. 异步与实时

| 组件 | 设计 |
|------|------|
| `job_queue` | 已有 `tenant_id`；Worker 执行前 `set_tenant_id(job.tenant_id)`，`finally` 清理；handler 内部禁止再读全局 |
| APScheduler | 统一 `async with tenant_scope(tid):`；单租户失败隔离（见 project-audit C-1） |
| Redis Pub/Sub | 已按 `(tenant_id, user_id)` 订阅（`notify/router.py`） |
| SSE/WS | 握手校验 access token + 成员关系；订阅键含租户；禁止 query 传 tenant |
| 缓存（如有） | key 前缀 `t:{tenant_id}:`；当前无业务缓存 |

## 6. 演进路径（与 06/07 对应）

```
P0 现状审计 + 数据基线（本套文档）
P1 tenant_users 模型 + 回填（并行运行，不影响现有登录）
P2 token 类型 + 成员校验 + 切换机构
P3 数据访问层 fail-closed
P4 业务 Service/约束补全
P5 前端机构选择与切换
P6 Agent / Worker / RAG 租户化
P7 双租户测试 + 生产迁移演练
```

**兼容承诺**：P1–P2 期间现有单租户登录流程不变；`users.tenant_id` 保留；旧 access token 在最长有效期（120 分钟）内仍可用。
