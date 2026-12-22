# 03 · 优化机会清单与优先级

> 评分：业务价值 / 稳定性收益 / 安全收益 / 工程收益（越高越好）；实施成本 / 实施风险（越高越难/越危险）。1–5 分。
> 详细证据见 `02-technical-audit.md` 对应编号。已由 F1–F6 修复的历史问题（`product-gap-analysis.md`）不再列入。

## 总览

| ID | 标题 | 分类 | 优先级 | 价值 | 稳定 | 安全 | 工程 | 成本 | 风险 |
|----|------|------|--------|-----|-----|-----|-----|-----|-----|
| S-1 | Refresh Token 可作 Access Token → 跨租户读取 | A | **P0** | 5 | 2 | 5 | 3 | 1 | 2 |
| C-1 | 自动取消排期任务失败项部分落库 | A | **P0** | 4 | 4 | 1 | 2 | 1 | 1 |
| S-2 | JWT_SECRET 生产无防呆 | A | **P0** | 3 | 2 | 5 | 2 | 1 | 2 |
| A-01 | 批量建排期并发冲突检测失效 | A | **P0**（排课 Agent 前置） | 4 | 4 | 1 | 3 | 1 | 1 |
| T-1 | 租户过滤 fail-open 收敛 + 跨租户回归测试 | B | P1 | 4 | 2 | 5 | 4 | 3 | 3 |
| C-2 | 计数器 SKIP LOCKED 导致"假满员" | B | P1 | 5 | 3 | 1 | 2 | 1 | 2 |
| F-1 | 前端刷新无 single-flight + 后端轮换非原子 | B | P1 | 4 | 3 | 2 | 2 | 2 | 1 |
| A-1 | AI confirm 幂等键失败不释放 | B | P1 | 3 | 3 | 1 | 2 | 1 | 1 |
| A-2 | AI 规则链预约无确认/写操作无审计 | B | P1 | 3 | 2 | 3 | 2 | 2 | 2 |
| S-3 | 登录/注册无限流与失败锁定 | B | P1 | 2 | 2 | 4 | 1 | 1 | 1 |
| S-4 | 下线旧上传端点 `/common/upload/image` | B | P1 | 1 | 1 | 3 | 2 | 1 | 1 |
| O-3 | Redis 故障被映射为 401（全员掉线） | B | P1 | 3 | 4 | 1 | 1 | 1 | 1 |
| O-1 | 日志基线：logging 配置 + request_id 贯穿 + 清 print | C | P1 | 2 | 4 | 2 | 4 | 2 | 1 |
| O-2 | 健康检查含 DB + api 容器 healthcheck | C | P1 | 2 | 4 | 1 | 2 | 1 | 1 |
| D-1 | PostgreSQL 备份与恢复演练 | C | P1 | 4 | 5 | 2 | 2 | 2 | 1 |
| A-3 | Tool 入参按 schema 校验 | B | P2 | 2 | 2 | 1 | 3 | 1 | 1 |
| A-4 | Tool 授权改用权限码 + PII 结果不落库 | B | P2 | 2 | 1 | 3 | 2 | 2 | 2 |
| A-5 | AI 会话锁 uuid 值 + 写路径 fail-closed | B | P2 | 1 | 2 | 1 | 1 | 1 | 1 |
| A-6 | 提示词随写工具开关切换；action token 独立密钥 | B | P2 | 1 | 1 | 2 | 1 | 1 | 1 |
| A-7 | 续接回合写历史 | B | P2 | 1 | 1 | 1 | 1 | 1 | 1 |
| C-3 | 定时任务单实例保护（pg advisory lock） | C | P2 | 2 | 3 | 1 | 2 | 2 | 1 |
| C-4 | auto_cancel 增加 start_at 下界 | B | P2 | 3 | 2 | 1 | 1 | 1 | 1 |
| E-1 | 部署：先迁移后切换、frozen lockfile、CI 门控 | C | P2 | 2 | 3 | 1 | 3 | 2 | 2 |
| E-2 | Dockerfile 多阶段/非 root/HEALTHCHECK | C | P2 | 1 | 2 | 2 | 2 | 2 | 2 |
| E-3 | 修复 CI 中 4 个 deselect 的集成用例 | C | P2 | 1 | 2 | 1 | 3 | 2 | 1 |
| E-4 | 文档纠偏（project_rules / CLAUDE §10 / 08-audit） | B | P2 | 1 | 1 | 1 | 3 | 1 | 1 |
| E-5 | 死代码清理（ai/reliability、空目录、student mock） | B | P2 | 1 | 1 | 1 | 2 | 1 | 1 |
| E-6 | 通用后台操作审计日志 | C | P2 | 2 | 1 | 3 | 2 | 3 | 2 |
| E-7 | DB 连接池与 statement_timeout 配置 | C | P2 | 1 | 3 | 1 | 1 | 1 | 2 |
| L-1 | 基础指标（Prometheus 暴露 + 云监控告警） | C | P3 | 2 | 3 | 1 | 2 | 3 | 1 |
| L-2 | 前端关键流程 E2E（约课/取消） | C | P3 | 2 | 2 | 1 | 3 | 4 | 1 |
| L-3 | 超大组件按需拆分（触碰时拆） | B | P3 | 1 | 1 | 1 | 3 | 3 | 2 |
| L-4 | AI 流式输出 / RAG 真实接入 | C | P3 | 2 | 1 | 1 | 1 | 4 | 2 |

---

## A 类 · 必须修复

### S-1 Refresh Token 可作 Access Token → 跨租户读取（P0）
1. **现状**：`decode_token` 只校验签名与过期；`get_current_user` 用 `payload.get("tenant_id")` 覆盖租户上下文。
2. **问题**：refresh token 无 `tenant_id` → 上下文为 None → 全局过滤与 `if tenant_id:` 手写过滤均跳过。
3. **证据**：`core/security.py:74-105`、`deps/auth.py:54-64`、`core/tenant_query.py:43`、`schedule/repository.py:124-127`、`schedule/router.py:91-115`；RBAC 端点因 `decorator.py:110` 拒绝，故仅影响无装饰器读端点。
4. **不修影响**：任意注册用户可读取其他租户排期等数据（SaaS 最严重的一类事故）。
5. **改造**：access token 写入 `type="access"`；`get_current_user`/`get_optional_user`/notify/asr 握手统一校验 `type=="access"` 且 `tenant_id` 必填；兼容期内无 `type` 字段的旧 access token 只要含 `tenant_id` 即接受（避免全员登出）。
6. **收益**：消除跨租户读取入口。
7. **复杂度**：低（~30 行 + 测试）。
8. **副作用**：极低；兼容策略保证旧 token 不失效。

### C-1 自动取消排期任务失败项部分落库（P0）
1. **现状**：共享 session 循环 `cancel_schedule`，异常被吞、无 rollback。
2. **问题**：失败排期的部分变更被后续 commit 提交，课时不退。
3. **证据**：`schedule/scheduler.py:167-254`、`schedule/service.py:424-452`、`membership/service.py:2501`。
4. **不修影响**：学员课时静默丢失，难以对账。触发需 `restore_credit` 异常，频率低但后果是资金类。
5. **改造**：照搬同文件 `auto_finish` 模式——每排期独立 `SessionLocal()`（或 `except` 中 `await db.rollback()`）。
6. **收益**：与其他定时任务一致的失败隔离。
7. **复杂度**：极低。 8. **副作用**：无。

### S-2 JWT_SECRET 生产无防呆（P0）
1. **现状**：默认 `change_me`，无生产校验。 2. **问题**：配置遗漏 = token 可伪造。
3. **证据**：`core/config.py:129,212-252`、`infra/docker/sync-env.sh:29-32`、`docker-compose.prod.yml:51`。
4. **不修影响**：取决于生产配置 [待确认]，但后果为全站身份伪造。
5. **改造**：`APP_ENV=production` 时 `JWT_SECRET` 长度 <32 或属于已知弱值集合则启动失败；compose 改 `${JWT_SECRET:?…}`。
6. **收益**：配置错误在部署时暴露。 7. **复杂度**：极低。
8. **副作用**：若生产当前值弱，部署会失败——**上线前先核对生产值**。

### A-01 批量建排期并发冲突检测失效（P0）
1. **现状**：`batch_create_schedules` 用 `find_conflicts(use_lock=True)`（`FOR UPDATE SKIP LOCKED`），且未提升隔离级别。
2. **问题**：并发批量（或与预约/单建并发）可静默插入教师/教室时间重叠的排期。
3. **证据**：`schedule/service.py:883-889` vs 同文件 `create_schedule` 注释 :182-189；`schedule/repository.py:201-212`。
4. **不修影响**：数据错误且难以发现；智能排课 Agent 会放大该缺陷。
5. **改造**：复用 `create_schedule` 的 SERIALIZABLE + 40001 重试包裹整个批量，冲突查询改 `use_lock=False`。
6. **收益**：并发排课一致性；为 Agent 排课铺路。
7. **复杂度**：低。 8. **副作用**：重试使高并发下失败率略升，需返回友好错误。

## B 类 · 值得优先优化（摘要）

| ID | 当前 → 问题 → 推荐改造 |
|----|------------------------|
| T-1 | 38 处 `if tenant_id:` + 全局事件 fail-open → 任何"意外空租户"路径都会全表读取 → 新增 `require_tenant_id()`，Repository 手写查询改 fail-closed；`tenant_query` 在已认证请求中空租户时记 error 并拒绝；补跨租户读回归测试。成本中等，作为 S-1 的纵深防御。 |
| C-2 | `with_for_update(skip_locked=True)` → 并发时假满员 → 改为普通 `FOR UPDATE`（或单条 `UPDATE … WHERE booked_count<capacity RETURNING`），配合 `SET LOCAL lock_timeout='3s'` 兜底；补"余位充足时 N 并发全部成功"测试。需同步修订规则（06 K-1）。 |
| F-1 | api-client 每个 401 各自 refresh → 并发掉线 → 模块级 `refreshPromise` 单飞 + 队列重放；后端用 Redis `SET NX` 原子标记旧 refresh 已用；小程序同样单飞。 |
| A-1 | 幂等键执行前写、失败不删 → 改为以 action token `jti` 为键（一次性），失败时删除；`jti` 传入 `create_booking(idempotency_key=…)`。 |
| A-2 | 规则链"回复序号即下单" → 增加 `confirming_booking` 状态（复用取消确认模式）；规则链写操作调用 `record_audit`。 |
| S-3 | 无登录限流 → 复用现有 `RateLimiterMiddleware.path_limits`（按 IP），login/register/wechat-* 配额；需确认 nginx 传递真实 IP。 |
| S-4 | 旧上传端点无嗅探 → 前端已不用 → 直接删除或转调 `modules/upload` Service。 |
| O-3 | Redis 不可用抛 AuthException → 改抛 503 类业务异常且不带异常详情；黑名单检查在 Redis 故障时的策略明确化。 |
| A-3 | 缺参抛 TypeError 记 system_error → 按 Schema 校验（推荐 Pydantic 模型生成 Schema）。 |
| A-4 | 角色码授权、PII 结果落库 → 改权限码 + `result_pii` 只存摘要。 |

## C 类 · 值得新增的工程能力（摘要）

| ID | 内容 | 为什么现在做 |
|----|------|-------------|
| O-1 | `core/logging.py`：JSON 格式 + `request_id` ContextVar（取 `X-Request-ID` 或生成，回写响应头与信封）；print → logger | 后续所有排障/审计依赖；零新组件 |
| O-2 | `/health` 增加 `SELECT 1`；compose api 服务加 healthcheck | 部署脚本当前靠 `docker inspect` 状态 |
| D-1 | `infra/docker/backup.sh`（`pg_dump -Fc` + 保留 N 天 + 上传 OSS）+ cron + 恢复演练文档 | 自托管 PG，无备份即单点数据风险 |
| C-3 | 每个定时任务入口 `pg_try_advisory_lock(job_key)` | 扩容前置条件 |
| E-1/E-2 | 迁移前置、frozen lockfile、非 root 镜像 | 可复现、可回滚 |
| E-3 | 修复 4 个被 deselect 的集成用例 | CI 覆盖面真实 |
| E-6 | 通用后台写操作审计 | 合规/追责 |

## D 类 · 暂不值得建设

| 能力 | 理由 |
|------|------|
| 微服务拆分 / K8s | 单 ECS、单进程即可满足当前规模；分层已清晰，拆分只增加运维面 |
| MQ / Outbox / processed_events / 分布式事务 | 业务写全部在单库单事务内完成；推送为通知类、可重拉；`job_queue` 已覆盖异步需求 |
| Redis 分布式锁替代 DB 行锁 | PG 行锁 + 约束已正确保障一致性，引入 Redis 锁只增加脑裂面 |
| 多 Agent 协作 | 7 个工具、单领域，单循环 4 轮足够 |
| 长期记忆 / 向量 RAG | 实时数据必须走 Service；静态 FAQ 量极小 |
| 完整 OTel + Grafana 栈 | 先做 O-1 日志关联，规模上来再按 L-1 渐进 |
| Token 迁移到 HttpOnly Cookie | 需改 4 端 + CSRF 方案；当前无 v-html，收益/成本不划算 |
| AI 流式 | Capability Gate 明确非流式；无用户延迟投诉前不做 |
