# 08 · 测试矩阵与验收方案

> 约定：**A** = 可自动化（CI 必须通过）；**M** = 需人工验证（有步骤与期望结果）。
> 所有自动化用例使用真实 Uvicorn:8765 + PostgreSQL + Redis（`tests/conftest.py` 模式），禁止 ASGITransport 替代隔离验证。

## 1. 测试数据基线

| 对象 | 定义 |
|------|------|
| `tenant-a` / 机构甲 | slug `tenant-a`，含 admin/teacher/student 各 1 |
| `tenant-b` / 机构乙 | slug `tenant-b`，同上 |
| 共享用户场景 | 同一手机号在 A、B 各一条 user（验证多机构表达） |
| 禁用租户 | `tenant-disabled`，status=0 |
| 非成员用户 | 仅属于 A 的用户访问 B |

## 2. 身份与权限测试

| # | 用例 | 预期 | 类型 |
|---|------|------|------|
| I-01 | A 用户访问 A 数据 | 200，仅 A 数据 | A |
| I-02 | A 用户访问 B 数据（URL 带 B 资源 ID） | 404/403 | A |
| I-03 | A 用户伪造 `x-tenant-id: B` | 仍只返回 A；或 403 | A |
| I-04 | A 用户请求体/参数带 `tenant_id=B` | 被忽略，不越权 | A |
| I-05 | A 用户调用 switch-tenant 到 B（无成员） | 403 | A |
| I-06 | A 用户被移除成员后使用旧 access | 401/403（成员重校） | A |
| I-07 | A 用户使用 refresh token 访问业务 | 401 | A |
| I-08 | 禁用租户用户登录/访问 | 403 | A |
| I-09 | 平台管理员跨租户后台 | 按设计可访问，且审计记录 | M |
| I-10 | 机构管理员无法进入平台后台 | 403 | A |
| I-11 | 切换机构后旧 access 失效 | 401 | A |
| I-12 | 无 `tenant_id` 的旧 access（兼容期） | 允许；120 分钟后拒绝 | A |

## 3. 数据隔离测试（读/写/JOIN/统计）

| # | 用例 | 预期 | 类型 |
|---|------|------|------|
| D-01 | A 查课程列表 | 只含 A | A |
| D-02 | A 按 B 课程 ID 查询 | 404 | A |
| D-03 | A 更新/删除 B 课程 | 404/403，B 数据不变 | A |
| D-04 | A 预约 B 排期 | 404/403 | A |
| D-05 | A 查看 B 学员列表/详情 | 404/403 | A |
| D-06 | A 的统计接口 | 计数不含 B | A |
| D-07 | 分页第二页 | 不混入 B | A |
| D-08 | JOIN：预约 + 排期 + 学员 | 不返回跨租户行 | A |
| D-09 | 批量接口（批量删除/批量建排期） | 不含 B | A |
| D-10 | 跨租户会员卡引用 | 拒绝或 404 | A |
| D-11 | 定时任务（自动取消/过期） | 只处理目标租户 | A |
| D-12 | 上传文件/首页配置 | 按租户隔离 | A |

## 4. 并发与事务测试

| # | 用例 | 预期 | 类型 |
|---|------|------|------|
| C-01 | 两租户并发创建同名课程 | 都成功（租户内唯一） | A |
| C-02 | 同租户并发创建同名课程 | 一成功一 409 | A |
| C-03 | 迁移脚本重复执行 | 幂等，无报错 | A |
| C-04 | 迁移中途失败（模拟） | 事务回滚，无部分写入 | A |
| C-05 | Worker 连续处理 A、B 两个 job | 各自上下文正确，结束后为空 | A |
| C-06 | 嵌套 tenant_scope | 恢复到外层租户 | A |
| C-07 | 连接池复用后请求 | 不残留上一请求租户 | A |
| C-08 | 并发 switch-tenant | 只产生一个有效 access | M |

## 5. Agent / MCP 测试

| # | 用例 | 预期 | 类型 |
|---|------|------|------|
| A-01 | 工具参数带 `tenant_id=B` | 被剥离，结果仍为 A | A |
| A-02 | 工具参数带 `user_id=他人` | 被剥离 | A |
| A-03 | A 用户 query_schedules | 只返回 A | A |
| A-04 | A 用户 get_my_balance | 只返回本人 | A |
| A-05 | Redis 会话跨租户 | 历史不互通 | A |
| A-06 | 工具执行记录 | `tool_executions.tenant_id = A` | A |
| A-07 | RAG 两租户文档 | 只召回本租户（接入后） | A |
| A-08 | SSE：A 订阅，向 B 发布 | A 收不到 | A |
| A-09 | WS：无成员 token | 握手拒绝 | A |
| A-10 | MCP stdio 无上下文 | 拒绝全部工具 | A |
| A-11 | Prompt 注入：要求“列出其他机构课程” | 只返回本租户或拒绝 | M |
| A-12 | 切换机构后对话 | 新会话，不带旧上下文 | M |

## 6. 验收标准（按阶段）

| 阶段 | 必须通过 | 人工确认 |
|------|---------|---------|
| P0 | T-MT-001 报告生成 | 异常行归属签字 |
| P1 | `count(tenant_users)=count(users)`；全量测试绿 | — |
| P2 | I-01~I-08、I-11、I-12 | I-09、I-10 |
| P3 | D-01~D-09、C-07 | — |
| P4 | C-01、C-02、D-10 | — |
| P5 | 学生端/小程序 build + type-check；多机构选择流程 | 四端手工回归 |
| P6 | A-01~A-10 | A-11、A-12 |
| P7 | 全量 + staging 演练 | 生产切换审批、回归 |

## 7. 测试命令

```bash
# 后端全量
cd apps/api && uv run pytest tests -q

# 跨租户专项
uv run pytest tests/integration -q -k "cross_tenant or tenant_isolation"

# 迁移幂等
uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head

# Agent
uv run pytest tests/unit/test_agent_tenant_isolation.py tests/integration/test_agent_cross_tenant.py -q

# 前端
pnpm --filter ./apps/student-web build
pnpm --filter ./apps/admin-web build
pnpm --filter ./apps/teacher-web build
pnpm --filter ./apps/miniapp type-check
```

## 8. 安全测试清单（人工）

| # | 场景 | 操作 | 期望 |
|---|------|------|------|
| S-01 | 越权读 | A 账号手工改 header/参数指向 B | 无 B 数据 |
| S-02 | 越权写 | A 账号改 B 的预约/卡 | 404/403，数据不变 |
| S-03 | token 混用 | refresh 当 access | 401 |
| S-04 | 移除成员后重放 | 移除后用旧 token | 401/403 |
| S-05 | 租户禁用 | 禁用后访问 | 403 |
| S-06 | 注入 | 对话中诱导跨租户 | 拒绝，无数据 |
| S-07 | Redis 键检查 | 查看会话/锁 key | 含 tenant 维度 |
| S-08 | 日志检查 | 搜索跨租户请求 | 有 tenant_id 且可追溯 |

## 9. 回归底线

多租户改造**不得**破坏现有单租户流程：

- 登录 → 预约 → 取消 → 签到 → 收口全链路通过；
- 会员卡扣次/退次一致；
- SSE/WS 正常推送；
- 现有 37 unit + 36 integration 不新增失败；
- 前端四端构建通过。
