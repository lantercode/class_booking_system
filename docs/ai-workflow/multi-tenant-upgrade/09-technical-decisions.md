# 09 · 技术决策、取舍与待确认事项

> 状态均为 **Proposed**，需用户确认后执行。与 `.trae/rules/` 冲突处只记录，不修改规则。

## 1. 关键决策

### D1 · 隔离模型：共享库 + 共享 Schema + `tenant_id`
- **选择**：行级隔离，单库单 Schema。
- **理由**：当前数据量、团队规模、运维能力均不支持分库；现有 `tenant_id` 已铺开，改造成本最低。
- **放弃**：每租户独立数据库 / 独立 Schema / 分片。
- **重启条件**：单租户数据量 >5000 万行或合规要求物理隔离。

### D2 · 成员模型：新增 `tenant_users`，保留 `users.tenant_id`
- **选择**：`tenant_users` 为成员关系事实源；`users.tenant_id` 降级为"主机构"兼容字段。
- **理由**：直接改 `users` 为主键关联会波及 44 处 `TenantAwareRepository` 与全部登录逻辑；渐进迁移风险最低。
- **放弃（本阶段）**：把 `users` 拆成全局身份表 + `user_identities`（手机号全局唯一）。
- **代价**：同一自然人多机构时仍是多条 user 记录；跨机构画像统计暂不可做。
- **重启条件**：产品要求"一个账号管理多家机构"的完整体验。

### D3 · 角色作用域：`roles.tenant_id` 可空 + 分配校验
- **选择**：NULL = 系统/平台角色，非空 = 租户角色；分配时校验。
- **放弃**：强制所有角色带 tenant_id（会破坏现有系统角色与种子数据）。
- **配套**：`user_roles.tenant_id` 回填并参与校验。

### D4 · 请求头语义：仅提示，不作授权
- **选择**：`x-tenant-id`/`x-tenant-slug` 只用于日志、体验与诊断；授权以 JWT 的 `tenant_id` + 成员校验为准。
- **理由**：当前"中间件写、依赖再覆盖"的双写语义易误解，且为未认证路由留下越权口子。
- **兼容**：保留 header 解析，但不再写入 ContextVar（改为 `request.state.tenant_hint`）。

### D5 · 数据访问：fail-closed 优先于 RLS
- **选择**：第一阶段应用层 fail-closed（`require_tenant_id` + `apply_tenant_scope`）；RLS 作为后续第二层。
- **理由**：RLS 与 asyncpg 连接池的事务级 `SET LOCAL` 需要严格控制，漏设会导致全站错误；应用层改造可增量上线、可回滚。
- **见 D6**。

### D6 · RLS：暂不启用，条件成熟再评估
- **评估结论**：技术上可行（`CREATE POLICY ... USING (tenant_id = current_setting('app.tenant_id')::bigint)`），但需满足：
  1. 每个事务开始 `SET LOCAL app.tenant_id`，事务结束自动失效；
  2. 连接池复用不得使用会话级 `SET`；
  3. 所有后台脚本/迁移也必须设置；
  4. 与 ORM 过滤并存时错误更难定位。
- **决策**：P3 完成后以独立任务做 PoC（只读表），通过后再决定。
- **风险**：漏设 → 查询返回空（安全但故障）；需准备监控与开关。

### D7 · 认证：access 携带租户，refresh 仅换发
- **选择**：`access{user_id, tenant_id, member_id, type=access}`；`refresh{user_id, type=refresh}`。
- **理由**：refresh 不应携带可变的授权信息；换发时重新校验成员关系可及时响应"被移除"。
- **兼容**：无 `type` 的旧 access 在 120 分钟内放行（必须含 tenant_id）。

### D8 · Agent 租户来源：ToolContext 只读副本 + 四关
- **选择**：工具 schema 不含 `tenant_id`；参数剥离；`_gate` 校验 ContextVar 与 ToolContext 一致。
- **放弃**：在 prompt 中要求模型"不要访问其他机构"（不可靠）。
- **配套**：RAG 在向量库层过滤 + 应用层二次校验。

### D9 · 迁移策略：只增不减、先回填后收紧
- **选择**：新表/新列可空 → 回填 → 校验 → NOT NULL；`users.tenant_id` 不删。
- **理由**：保证任意阶段可回滚到旧代码而不丢数据。
- **配套**：所有脚本幂等；生产先 staging 演练。

### D10 · 兼容开关
- `MT_ENFORCE_MEMBERSHIP`：默认 false，灰度开启；关闭时只校验 token 内 tenant_id。
- `MT_STRICT_TENANT`：控制 fail-closed 是否对未认证脚本生效（迁移期需 false）。
- 开关只用于过渡，上线稳定后删除。

## 2. 与现有规则/文档的冲突

| # | 冲突 | 证据 | 建议 |
|---|------|------|------|
| K1 | 规则要求"租户数据 Repository 继承 TenantAwareRepository"，但手写查询普遍 `if tenant_id:` | `.trae/rules/security/tenant-isolation.md`、`schedule/repository.py:124-127` | 规则不变，代码向规则收敛（T-MT-005） |
| K2 | `project_rules.md` 称 `SKIP_TENANT_PATHS` 含 `/api/v1/courses` | 实际已移除（`tenant_middleware.py:24-38`） | 更新文档，不改规则 |
| K3 | 规则要求"写端点必须 `@require_permissions`" | 已满足（13 个无装饰器端点均为自身作用域） | 无需改动 |
| K4 | 规则"固定锁顺序 booking→schedule→card" | 与多租户改造无冲突 | 保持 |
| K5 | `CLAUDE.md §10.2` 技术债描述过期 | 同上 | 建议更新 CLAUDE.md |

## 3. 待确认问题

| # | 问题 | 影响 | 建议确认方 |
|---|------|------|-----------|
| U1 | 生产是否只有 `dance-school` 一个租户？是否有手工插入的其他租户？ | 迁移范围 | 运维/业务 |
| U2 | 是否存在 `tenant_id` 为 NULL 的存量行（`audit_logs` 等）？ | 能否收紧 NOT NULL | 跑 T-MT-001 |
| U3 | 同一手机号是否已在多个租户存在？ | 成员模型与登录选择 | 业务 |
| U4 | 是否真需要"一个账号管理多家机构"，还是"每家机构独立账号"即可？ | 决定 D2 是否升级 | 产品 |
| U5 | 平台管理员（跨租户）是否要独立后台？ | RBAC 设计 | 产品 |
| U6 | 现有前端是否按机构分别构建部署？ | P5 改造范围 | 运维 |
| U7 | 微信小程序是否一个版本服务多机构？ | 租户识别方式 | 产品 |
| U8 | 是否接受迁移窗口内短暂只读？ | 迁移方案 | 业务 |
| U9 | 是否已有客户要求数据物理隔离？ | 是否评估分库 | 销售/合规 |
| U10 | `user_roles` 改造选"加列"还是"新建 tenant_user_roles"？ | 工作量与数据模型 | 架构评审 |

## 4. 明确暂不做

| 事项 | 理由 | 重启条件 |
|------|------|---------|
| 分库/分 Schema | 当前规模无必要 | 单租户数据量或合规要求 |
| 手机号全局唯一身份表 | 高风险数据合并 | 产品要求统一账号 |
| RLS | 应用层未稳定前引入增加故障面 | P3 完成 + PoC 通过 |
| 跨租户业务（共享课程/教练池） | 无产品需求 | 明确的产品规划 |
| 多租户计费/套餐 | 与本次隔离改造无关 | 商业化启动 |
