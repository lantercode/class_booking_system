# 05 · Trae 可执行任务清单

> 状态：**P0 任务已细化，可直接执行；P1 任务为提纲，待确认优先级后细化。** P2/P3 暂不展开。
> 通用约束（所有任务）：遵守 `.trae/rules/`；只走 Router→Service→Repository；业务异常用 `DanceSaasException` 体系；集成测试使用真实 Uvicorn:8765+PG+Redis（`tests/conftest.py`）；用 `minimal-change-guard` 校验实际改动 ⊆ 涉及文件；不引入新依赖。

---

## TASK-P0-01 · Token 类型隔离，关闭 refresh token 跨租户读取（S-1）

- **优先级**：P0 ｜ 风险分级：L3（认证/租户）
- **当前问题**：refresh token 可作为 Bearer 访问无 RBAC 装饰器的读端点，且因无 `tenant_id` 使租户过滤失效（证据见 02 S-1）。
- **改造目标**：只有 access token 能建立请求上下文；上下文必须含 tenant_id。
- **涉及文件**：
  - `apps/api/src/app/core/security.py`（`create_access_token` :48-71、新增 `decode_access_token`）
  - `apps/api/src/app/deps/auth.py`（`get_current_user` :40-66、`get_optional_user` :69-103）
  - `apps/api/src/app/modules/notify/router.py`（:79 握手解码）
  - `apps/api/src/app/modules/asr/router.py`（WS 握手解码处）
  - 新增 `apps/api/tests/integration/test_token_type_isolation.py`
  - 新增/更新 `apps/api/tests/unit/test_security_token_type.py`
- **实施步骤**：
  1. `create_access_token` 写入 `to_encode["type"] = "access"`（不改调用方）。
  2. `security.py` 新增 `decode_access_token(token) -> dict | None`：调用 `decode_token`；若 `payload.get("type") not in (None, "access")` 返回 None；若 `type is None`（兼容期旧 token）且缺 `tenant_id` 返回 None；`tenant_id`/`user_id` 缺失返回 None。
  3. `get_current_user`、`get_optional_user` 改用 `decode_access_token`；失败语义不变（前者抛 `AuthException("Token 已过期或无效")`，后者返回 None）。
  4. notify、asr 握手改用 `decode_access_token`。
  5. 在 `decode_access_token` 中加注释：兼容分支（`type is None`）在 access token 最长有效期（`JWT_ACCESS_TOKEN_EXPIRE_MINUTES=120`）过后可移除，并在 `06-decision-record.md` D-01 登记移除日期。
- **技术约束**：不改变 refresh 接口入参/出参；不改 JWT 算法与密钥；不修改 `tenant_query.py`（纵深防御留给 T-1）。
- **前置依赖**：无。
- **测试方案**：
  - 单元：refresh token → `decode_access_token` 返回 None；带 `type=access` 正常；无 `type` 且有 tenant_id 正常（兼容）；无 tenant_id 返回 None。
  - 集成（8765）：① 登录取 refresh token，用作 Bearer 调 `GET /api/v1/schedules` → 401；② 两租户各建一个排期，A 租户 access token + `x-tenant-id: B` 调 `GET /api/v1/schedules` → 只含 A 数据；③ refresh token 连 notify WS/SSE 被拒；④ 正常登录→刷新→访问全链路回归通过。
- **验收标准**：上述测试全部通过；`uv run ruff check src tests` 无新增告警；`pytest tests/integration tests/unit` 不新增失败。
- **回滚方案**：单提交 revert 即可；无数据/迁移变更。

---

## TASK-P0-02 · 自动取消人数不足排期：逐排期事务隔离（C-1）

- **优先级**：P0 ｜ 风险分级：L3（事务/资金）
- **当前问题**：`auto_cancel_underbooked_schedules` 共享 session，失败排期的部分写入被后续 commit 提交（02 C-1）。
- **改造目标**：单排期失败完全回滚，不影响同租户其他排期；与 `auto_finish_expired_schedules` 模式一致。
- **涉及文件**：
  - `apps/api/src/app/modules/schedule/scheduler.py`（:127-266）
  - 新增 `apps/api/tests/integration/test_auto_cancel_isolation.py`
- **实施步骤**：
  1. 保留现有"查询候选排期"的 session（只读），读取 rows 后结束该 session。
  2. 循环内对每个 `schedule_id` 使用 `async with SessionLocal() as item_db:` 调用 `schedule_service.cancel_schedule(item_db, …)`（`cancel_schedule` 内部已 commit）。
  3. `except Exception` 分支只记日志与计数；由于 item_db 随上下文关闭会被丢弃，不需要额外 rollback（可显式 `await item_db.rollback()` 以示意图）。
  4. 删除循环后的 `await db.commit()`（:254），因为候选查询 session 无写入。
  5. 保持 `set_tenant_id(tenant_id)` / `finally set_tenant_id(None)` 结构不变。
- **技术约束**：不修改 `cancel_schedule` 业务语义；锁顺序维持 booking→schedule→card；不新增 savepoint 嵌套（独立 session 已足够）。
- **前置依赖**：无。
- **测试方案**（集成，真实 PG）：
  - 构造同租户两个满足自动取消条件的排期 S1、S2，各有 1 个使用次卡的 BOOKED 预约。
  - monkeypatch `MembershipCardService.restore_credit`：对 S1 的 booking 抛异常，S2 正常。
  - 调用 `auto_cancel_underbooked_schedules()`。
  - 断言：S1 状态 NORMAL、其 booking 仍 BOOKED、`booked_count` 不变、卡 `used_credits` 不变；S2 已 CANCELLED、booking CANCELLED、卡次数已恢复。
- **验收标准**：新测试通过；现有 `tests/test_scheduler_tenant_isolation.py` 通过。
- **回滚方案**：revert 单提交；无数据变更。
- **上线后核查**（[待确认] 是否已有历史脏数据）：
  `SELECT b.id FROM bookings b JOIN course_schedules s ON s.id=b.schedule_id WHERE b.status=<CANCELLED> AND b.cancelled_reason LIKE '老师取消课程:%' AND s.status=<NORMAL>;` 有结果则人工核对退次。

---

## TASK-P0-03 · JWT_SECRET 生产防呆（S-2）

- **优先级**：P0 ｜ 风险分级：L2（配置）
- **当前问题**：默认 `change_me`，生产无校验；sync-env 对缺失密钥写空值。
- **改造目标**：生产环境弱/空密钥启动即失败。
- **涉及文件**：
  - `apps/api/src/app/core/config.py`（新增 `model_validator`，参照 :212 现有写法）
  - `infra/docker/docker-compose.prod.yml`（:51）
  - 新增 `apps/api/tests/unit/test_config_jwt_secret.py`
- **实施步骤**：
  1. 新增 `validate_jwt_secret`：当 `is_production` 为真，且 `len(JWT_SECRET) < 32` 或值属于 `{"change_me", "change_me_to_strong_jwt_secret", "please_change_me_in_production_use_openssl_rand"}` 时抛 `ValueError("生产环境 JWT_SECRET 过弱…")`（消息不得包含密钥值）。
  2. compose 改为 `JWT_SECRET: ${JWT_SECRET:?JWT_SECRET is required in .env.prod}`。
  3. 非生产环境保持默认值可用（开发不受影响）。
- **技术约束**：错误信息不回显密钥；不改变 token 签发逻辑。
- **前置依赖**：**上线前由运维确认生产 `.env.prod` 中 `JWT_SECRET` 长度 ≥32 且非模板值**；否则先轮换密钥（会使全部用户重新登录，需择时）。
- **测试方案**：单元测试覆盖 production+弱值失败、production+强值通过、development+默认值通过。
- **验收标准**：测试通过；`docker compose -f infra/docker/docker-compose.prod.yml config` 在缺失 `JWT_SECRET` 时报错。
- **回滚方案**：revert；若因生产密钥弱导致发布失败，先恢复旧镜像（deploy 已按 commit SHA 打 tag），再轮换密钥后重新发布。

---

## TASK-P0-04 · 批量建排期并发冲突修复（A-01）

- **优先级**：P0 ｜ 风险分级：L3（并发/事务）
- **当前问题**：`batch_create_schedules` 用 `find_conflicts(use_lock=True)`（SKIP LOCKED）且非 SERIALIZABLE，并发可静默插入重叠排期（02 A-01）。
- **改造目标**：与 `create_schedule` 一致的 SERIALIZABLE + 40001 重试；全成全败。
- **涉及文件**：
  - `apps/api/src/app/modules/schedule/service.py`
  - `apps/api/tests/integration/test_schedule_create_concurrency.py`（新增批量用例）
- **实施步骤**：
  1. 把 `create_schedule` 中 SERIALIZABLE 提升、重试次数、40001 识别与 rollback 逻辑抽为私有协程 `_run_serializable(db, fn, max_retries)`；`create_schedule` 改为调用它（行为不变）。
  2. `batch_create_schedules` 的"批内互检 + 与已有排期冲突检测 + 创建 + commit"整体放入 `_run_serializable`；冲突查询改 `use_lock=False`。
  3. 重试耗尽返回 `BusinessException("排期冲突，请刷新后重试", code=409)`。
- **技术约束**：不改接口契约；不改 `find_conflicts` 签名；不新增 EXCLUDE 约束（06 D-03）。
- **前置依赖**：无。
- **测试方案**：① 两并发批量请求含同教师重叠时段 → 恰好一个成功、DB 无重叠；② 批量与单建并发重叠 → 一个成功；③ 批量创建过程中另一事务预约已有排期（持行锁）→ 冲突仍被检出；④ 现有 `create_schedule` 并发测试通过。
- **验收标准**：上述测试通过；`ruff` 无新增告警。
- **回滚方案**：revert 单提交。

---

## P1 任务提纲（待确认后细化）

| Task ID | 对应 | 任务名称 | 主要涉及文件 | 关键验收 |
|---------|------|---------|-------------|---------|
| TASK-P1-01 | T-1 | 租户过滤 fail-closed 收敛 + 跨租户回归套件 | `core/tenant_context.py`（新增 `require_tenant_id`）、12 个含 `if tenant_id:` 的 repository/service、`core/tenant_query.py`、`tests/integration/test_cross_tenant_reads.py` | 所有无装饰器 GET 端点跨租户访问不泄露 |
| TASK-P1-02 | C-2 | 名额递增改为阻塞行锁 + lock_timeout | `modules/schedule/repository.py:255-281`、`.trae/rules` 修订需人工确认（06 K-1）、新增并发测试 | 余位充足 N 并发全部成功；最后名额仍只成功 1 个 |
| TASK-P1-03 | F-1 | 刷新单飞 + 轮换原子化 | `packages/api-client/src/index.ts:60-95`、`apps/miniapp/src/api/index.ts:195-240`、`modules/auth/service.py:340-380`（`SET NX`） | 5 并发 401 只刷新一次；同一 refresh 并发只成功一次 |
| TASK-P1-04 | A-1 | AI confirm 幂等以 jti 为键、失败释放 | `modules/ai/router.py:101-160`、`ai/agent/action_token.py` | 失败可重试，成功重放不重复写 |
| TASK-P1-05 | A-2 | 规则链预约确认态 + 写操作审计 | `ai/agent/runtime.py:600-700`、`ai/mcp_server.py` `execute_tool` | 未确认不写库；写操作有审计 |
| TASK-P1-06 | S-3 | 登录/注册/微信登录 IP 限流 | `main.py:330-342`（path_limits）、`core/config.py`、nginx `X-Forwarded-For` 核对 | 超阈值 429 |
| TASK-P1-07 | S-4 | 下线旧上传端点 | `modules/common/router.py:49-100`、重新生成 api-types | 端点 404；前端回归通过 |
| TASK-P1-08 | O-3 | Redis 故障返回 503 | `deps/auth.py:15-37`、`core/exceptions.py` | 停 Redis → 503，前端不清登录态 |
| TASK-P1-09 | O-1 | 日志基线 + request_id | 新增 `core/logging.py`、request id 中间件、`core/response.py`、print 清理、Dockerfile `--log-config` | JSON 日志含 request_id；src 无 print |
| TASK-P1-10 | O-2 | 健康检查含 DB + 容器 healthcheck | `modules/common/router.py:24-40`、`docker-compose.prod.yml`、`deploy.yml` | DB 宕机 → 503；deploy 依据 healthcheck |
| TASK-P1-11 | D-1 | PG 备份脚本 + 恢复演练 | 新增 `infra/docker/backup.sh`、`docs/deployment.md` 备份章节 | 每日 dump 产出，恢复演练记录 |
