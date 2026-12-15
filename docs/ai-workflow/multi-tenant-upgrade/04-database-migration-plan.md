# 04 · 数据库改造与历史数据迁移方案

> 基线 `56b8a69`，44 个 Alembic 版本，单 head `f1a2b3c4d5e6`。
> **本文件不执行任何 SQL**；所有脚本为待评审方案。生产执行前必须备份并演练。

## 0. 第一原则：先核查，不假设

**不能假设所有存量数据都属于 `tenant_id=1`。** 现有种子只建一个租户 `dance-school`（`scripts/seed.py:32-40`），但生产库可能有手工插入的其他租户，或部分表 `tenant_id` 缺失/为 NULL。

### 0.1 只读基线核查脚本（M0，必须先跑）

```sql
-- 1. 租户清单
SELECT id, slug, name, status, created_at FROM tenants ORDER BY id;

-- 2. 各业务表 tenant_id 分布（逐表执行）
SELECT tenant_id, count(*) FROM users            GROUP BY 1 ORDER BY 2 DESC;
SELECT tenant_id, count(*) FROM course_schedules GROUP BY 1 ORDER BY 2 DESC;
SELECT tenant_id, count(*) FROM bookings         GROUP BY 1 ORDER BY 2 DESC;
SELECT tenant_id, count(*) FROM membership_cards GROUP BY 1 ORDER BY 2 DESC;
SELECT tenant_id, count(*) FROM membership_card_transactions GROUP BY 1 ORDER BY 2 DESC;
SELECT tenant_id, count(*) FROM audit_logs       GROUP BY 1 ORDER BY 2 DESC;  -- 预期有 NULL
SELECT tenant_id, count(*) FROM tool_executions  GROUP BY 1;                  -- 预期报错：无此列

-- 3. 孤儿/不一致
SELECT count(*) FROM users u LEFT JOIN tenants t ON t.id = u.tenant_id WHERE t.id IS NULL;
SELECT u.tenant_id, b.tenant_id, count(*)
FROM bookings b JOIN course_schedules s ON s.id = b.schedule_id
JOIN users u ON u.id = b.student_id
WHERE b.tenant_id <> s.tenant_id OR b.tenant_id <> u.tenant_id
GROUP BY 1,2;

-- 4. 跨租户 role 分配
SELECT ur.user_id, u.tenant_id AS user_tenant, r.tenant_id AS role_tenant, r.code
FROM user_roles ur JOIN users u ON u.id = ur.user_id JOIN roles r ON r.id = ur.role_id
WHERE r.tenant_id IS NOT NULL AND r.tenant_id <> u.tenant_id;

-- 5. 会员卡跨租户
SELECT count(*) FROM bookings b JOIN membership_cards c ON c.id = b.membership_card_id
WHERE b.tenant_id <> c.tenant_id;
```

**输出物**：`docs/ai-workflow/multi-tenant-upgrade/baseline-report-<date>.md`，记录每表数据量与异常行。**异常行必须先人工确认归属，不能自动归到 `tenant_id=1`。**

## 1. 目标结构变更

| # | 变更 | 可空 | 说明 |
|---|------|------|------|
| C1 | 新建 `tenant_users` | — | `id, tenant_id, user_id, status, is_primary, joined_at, removed_at, created_at`；`UNIQUE(tenant_id,user_id)`；索引 `(user_id)`、`(tenant_id,status)` |
| C2 | `audit_logs.tenant_id` → NOT NULL | 先补后收 | 回填策略见 §3 |
| C3 | 新建 `tool_executions.tenant_id` | 先可空后 NOT NULL | 回填由 `user_id → users.tenant_id` |
| C4 | `user_roles` 增加 `tenant_id` | 可空 | 回填 `roles.tenant_id`；`roles.tenant_id IS NULL` 时回填 `users.tenant_id` |
| C5 | `courses` 增加 `UNIQUE(tenant_id, name) WHERE deleted_at IS NULL` | — | 需先去重 |
| C6 | `classrooms` 增加 `UNIQUE(tenant_id, name) WHERE deleted_at IS NULL` | — | 需先去重 |
| C7 | 复合索引补全：`audit_logs(tenant_id, created_at)`、`tool_executions(tenant_id, created_at)` | — | — |
| C8 | 评价 `bookings.membership_card_id` 复合 FK | — | 需先清理跨租户引用（§0.1 第 5 条） |

## 2. 迁移阶段（可重复执行）

### M1 · 结构与回填（低峰期，单事务分批）

```sql
-- C1 新表（幂等）
CREATE TABLE IF NOT EXISTS tenant_users (
  id BIGSERIAL PRIMARY KEY,
  tenant_id BIGINT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  status SMALLINT NOT NULL DEFAULT 1,
  is_primary BOOLEAN NOT NULL DEFAULT true,
  joined_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  removed_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_tenant_users UNIQUE (tenant_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_tenant_users_user ON tenant_users(user_id);

-- 回填：现有 users.tenant_id 即成员关系
INSERT INTO tenant_users (tenant_id, user_id, status, is_primary)
SELECT tenant_id, id, CASE WHEN status = 1 THEN 1 ELSE 0 END, true
FROM users
ON CONFLICT (tenant_id, user_id) DO NOTHING;
```

Alembic 版本对应 `upgrade()`；`downgrade()` 仅 `DROP TABLE`（数据可重建）。

### M2 · tool_executions / audit_logs 租户化

```sql
ALTER TABLE tool_executions ADD COLUMN IF NOT EXISTS tenant_id BIGINT REFERENCES tenants(id);
UPDATE tool_executions te SET tenant_id = u.tenant_id
FROM users u WHERE u.id = te.user_id AND te.tenant_id IS NULL;
-- 无匹配用户的行（极少）留给人工：SELECT * FROM tool_executions WHERE tenant_id IS NULL;

ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS tenant_id BIGINT;  -- 已存在则可空
UPDATE audit_logs a SET tenant_id = u.tenant_id
FROM users u WHERE u.id = a.user_id AND a.tenant_id IS NULL;
```

### M3 · 约束收紧（数据核查通过后）

```sql
ALTER TABLE tool_executions ALTER COLUMN tenant_id SET NOT NULL;
ALTER TABLE audit_logs      ALTER COLUMN tenant_id SET NOT NULL;  -- 若有无法归属的行则暂缓
CREATE INDEX IF NOT EXISTS idx_tool_executions_tenant_created ON tool_executions(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_logs_tenant_created ON audit_logs(tenant_id, created_at);
```

### M4 · 租户内唯一（先去重再建）

```sql
-- 先查重
SELECT tenant_id, name, count(*) FROM courses
WHERE deleted_at IS NULL GROUP BY 1,2 HAVING count(*) > 1;
-- 确认无重复后
CREATE UNIQUE INDEX IF NOT EXISTS uq_courses_tenant_name
  ON courses(tenant_id, name) WHERE deleted_at IS NULL;
```

### M5 · user_roles 租户化

```sql
ALTER TABLE user_roles ADD COLUMN IF NOT EXISTS tenant_id BIGINT;
UPDATE user_roles ur SET tenant_id = COALESCE(r.tenant_id, u.tenant_id)
FROM roles r, users u WHERE r.id = ur.role_id AND u.id = ur.user_id AND ur.tenant_id IS NULL;
-- 校验跨租户分配（§0.1 第 4 条）后，Service 层强制 role.tenant_id IN (NULL, 目标租户)
```

## 3. 回填规则总表

| 表 | 回填来源 | 无法回填时 |
|----|---------|-----------|
| `tenant_users` | `users.tenant_id` | 不可能（FK NOT NULL） |
| `tool_executions` | `users.tenant_id` via `user_id` | 人工确认；比例应接近 0 |
| `audit_logs` | `users.tenant_id` via `user_id`；`user_id` 为空的行 | 保留 NULL 并列入报告，暂不收紧 NOT NULL |
| `user_roles` | `roles.tenant_id`，否则 `users.tenant_id` | 人工确认 |
| `courses/classrooms` | 已有 tenant_id | — |

## 4. 迁移安全性设计

| 要求 | 做法 |
|------|------|
| 可重复执行 | 全部 `IF NOT EXISTS` / `ON CONFLICT DO NOTHING` / `WHERE ... IS NULL` |
| 不丢数据 | 只加列/表，不收窄现有值；NOT NULL 前必有回填与校验 |
| 可回滚 | 每个 Alembic 版本提供 `downgrade()`；数据回填不回滚（只删新列/表） |
| 低风险执行 | 分阶段：M1–M2 可在线执行；M3–M4 在低峰窗口；大表 `UPDATE` 分批（`WHERE id BETWEEN`） |
| 锁控制 | `SET lock_timeout='5s'; SET statement_timeout='60s';` |
| 演练 | 先在生产快照恢复到 staging 全流程演练并计时 |

## 5. 生产执行清单

1. `pg_dump -Fc` 全量备份 + 校验可恢复（见 project-audit D-1）。
2. 跑 §0.1 基线核查，产出报告并人工确认异常行。
3. 在 staging 演练 M1–M4，记录耗时与锁等待。
4. 生产执行顺序：**迁移成功后再切新代码**（当前 deploy 是先起容器后迁移，需同步修正）。
5. 迁移后验证：
   - `SELECT count(*) FROM tenant_users;` 与 `users` 行数一致。
   - `SELECT count(*) FROM tool_executions WHERE tenant_id IS NULL;` = 0。
   - 现有单租户登录、预约、取消、签到全链路回归。
6. 保留旧镜像 tag，回滚只回代码；数据层新列可保留（向后兼容）。

## 6. 明确不做

- 不合并跨租户同名用户（同手机号多 user 记录）——风险高、无当前收益。
- 不拆库/拆 Schema。
- 不删除 `users.tenant_id`（作为主机构兼容字段保留）。
- 不在本阶段启用 RLS（见 09 D6）。
