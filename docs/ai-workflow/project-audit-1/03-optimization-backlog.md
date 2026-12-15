# 03 · 优化机会清单与优先级

> 审计日期：2026-12-15 ｜ 评分维度：业务价值/稳定性/安全/工程收益 1-5 正向，实施成本/风险 1-5 反向

---

## 评分说明

| 维度 | 含义 | 打分基准 |
|------|------|---------|
| **业务价值** | 直接带来的用户价值/商业价值 | 1=无，5=核心营收链路 |
| **稳定性收益** | 生产故障预防/排查/恢复能力提升 | 1=无，5=消除 SLA 级故障 |
| **安全收益** | 安全风险消除程度 | 1=无，5=消除高危漏洞 |
| **工程收益** | 代码质量/可维护性/开发效率提升 | 1=无，5=显著降低维护成本 |
| **实施成本** | 人力/时间/资源 | 1=0.5 天，5=2 周+ |
| **实施风险** | 破坏现有功能的可能性 | 1=极低，5=涉及资金/数据迁移 |

**优先级公式**：`综合 = (业务+稳定+安全+工程) × 0.25 - (成本+风险) × 0.15`

---

## P0 — 必须修复（重大风险）

### P0-1：OpenTelemetry + Trace ID 全链路

| 维度 | 打分 | 说明 |
|------|:----:|------|
| 业务价值 | 2 | 间接，不直接增收 |
| 稳定性收益 | **5** | 消除 SLA 级排查盲区；串联 API→Service→DB→Agent 完整链路 |
| 安全收益 | 1 | 不直接提升安全，但 trace_id 便于安全审计 |
| 工程收益 | **4** | 开发调试效率显著提升 |
| 实施成本 | 3 | ~150 行新代码 + 4 个 pip 包 |
| 实施风险 | 1 | 只加可观测性，不改业务逻辑 |
| **综合** | **3.15** | |

**当前实现**：无 OTel SDK、无 trace_id/request_id middleware。middleware 只有 error_handler + rate_limiter。

**具体问题**：
- 线上"用户约课失败"无法串联完整请求链路
- Redis 故障、DB 慢查询、Agent 超时全部只能靠时间戳肉眼对齐
- 日志 78 处无 trace_id 字段，采集后无法聚合

**代码证据**：
- `middleware/` 目录只有 `error_handler.py` + `rate_limiter.py`
- `main.py:318` 只有 CORSMiddleware 注册
- `pip list | grep opentelemetry` → 空

**改造方案**：
1. 加依赖：`opentelemetry-sdk` + `opentelemetry-instrumentation-fastapi` + `opentelemetry-instrumentation-sqlalchemy` + `opentelemetry-instrumentation-redis`
2. 新增 `middleware/trace.py`：从 `X-Request-ID` 读 → 无则生成 UUID → 注入 ContextVar → response header 回传
3. lifespan 初始化 OTel：Console exporter（开发），OTLP exporter（生产 → Jaeger/ClickHouse）
4. 所有 logger 调用通过 log filter 自动注入 `trace_id`，或者改 `logger.info("xxx", extra={"trace_id": current_trace_id()})`
5. SQLAlchemy 开 `before_cursor_execute` listener 记录慢查询 > 1s
6. AgentRuntime.chat() 里把 trace_id 透传到 LLM 调用日志

**改造后收益**：
- 线上排查效率提升 5-10 倍
- 慢查询/Redis 超时/Agent 超时全部可定位
- 为后续 Prometheus metrics 奠定基础

**实施步骤**（见 05 文档 T01）。

---

## P1 — 优先优化（明显提升）

### P1-1：安全中间件补全 + CORS 改配置化

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 1 |
| 稳定性收益 | 2 |
| 安全收益 | **4** |
| 工程收益 | 2 |
| 实施成本 | 1 |
| 实施风险 | 1 |
| **综合** | **2.55** |

**当前实现**：main.py:318 硬编码 `allow_origins="http://localhost:5173,http://localhost:5174,http://localhost:5175"`，config 里有 CORS_ORIGINS 但没用。无 TrustedHost/SecurityHeaders/GZIP。

**改造**：
1. `CORS_ORIGINS` 改从 `config.CORS_ORIGINS` 读（环境变量配置）
2. 加 `TrustedHostMiddleware`（防 DNS rebinding），hosts 从 env 读
3. 加 `SecurityHeadersMiddleware`（Content-Security-Policy + X-Frame-Options + Referrer-Policy），纯 JSON API 可简化
4. 加 `GZIPMiddleware`（大响应受益，小 JSON 有一点点 overhead）

**复杂度**：~30 行配置改动 + main.py import 调整。

---

### P1-2：Worker 失败任务指数退避

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 2 |
| 稳定性收益 | **4** |
| 安全收益 | 1 |
| 工程收益 | 3 |
| 实施成本 | 2 |
| 实施风险 | 1 |
| **综合** | **2.95** |

**当前实现**：mark_failed 后 attempts+1 + status=failed。claim SQL 可认领条件之一是 `status='failed'` → 下一个 tick 所有 Worker **立即一起 claim**。

**影响**：
- 失败原因如果是上游 LLM 持续 500 → 所有 Worker 持续重试 → 浪费资源 + 下游压力增大
- 惊群效应 → 短时间大量 DB 连接 → 可能打垮小规格 Redis/Postgres

**代码证据**：
- `task/repository.py` mark_failed：`status=FAILED, attempts+1`，不改 run_at
- claim SQL：`WHERE (status='failed')` 无 run_at 过滤
- `task/worker.py` 下一个 loop 立即 claim

**改造**：
1. mark_failed 时 `run_at = now() + min(cap=300s, base=5s * 2^attempt) + random(0, base)`
2. claim SQL 加 `AND run_at <= now()`
3. Outbox Dispatcher dispatch_once 同理：attempt+1 保持 pending + run_at 退避
4. `reliability/retry_policy.py` 里已有 `next_delay()` 方法，直接复用

**复杂度**：改 2 个 repository 文件各 1 个方法 + claim SQL 各 1 行。

---

### P1-3：SessionManager Redis 故障显式告知用户

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 3 |
| 稳定性收益 | 3 |
| 安全收益 | 1 |
| 工程收益 | 2 |
| 实施成本 | 1 |
| 实施风险 | 1 |
| **综合** | **2.55** |

**当前实现**：`session.py:61-62 / 74-75 / 124-125` 所有方法都是 `if not self.redis: return []/{}/pass`。Runtime 拿到空历史 → 当作新对话 → 用户以为 AI "失忆"。

**改造**：
1. Runtime.chat() 里检查 SessionManager 返回空历史的同时，检查 `self.redis_available`（lifespan 里设置）
2. Redis 不可用 → 在 assistant_reply 里追加友好提示："连接不稳定，我暂时看不到之前的对话记录，请重新描述你的需求"
3. Redis 恢复后自动好，无需用户刷新

**复杂度**：Runtime.chat() 加 1 个判断分支 + prompt 里加 fallback 文案。

---

### P1-4：SQLAlchemy 慢查询日志

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 1 |
| 稳定性收益 | **4** |
| 安全收益 | 1 |
| 工程收益 | 3 |
| 实施成本 | 1 |
| 实施风险 | 1 |
| **综合** | **2.45** |

**当前实现**：未开 `event.listen(Engine, "before_cursor_execute")`，无法发现慢查询。

**改造**：
1. 在 `core/deps.py` 或 `core/db.py` 里加 event listener
2. 查询 > 1s → `logger.warning("Slow query", extra={"sql": sql[:200], "duration_ms": duration})`
3. 和 trace_id 配合 → 慢查询可定位到请求

**复杂度**：~20 行新代码，无依赖新增。

---

### P1-5：健康检查扩展 DB/Redis 状态

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 1 |
| 稳定性收益 | 3 |
| 安全收益 | 1 |
| 工程收益 | 2 |
| 实施成本 | 1 |
| 实施风险 | 1 |
| **综合** | **2.15** |

**当前实现**：`/health` 只返回 `{"status":"ok"}`。

**改造**：
1. DB 状态：SELECT 1，异常 → `db: {"status": "down", "error": str(e)}`
2. Redis 状态：PING，异常 → `redis: {"status": "down"}`
3. 总状态：DB 和 Redis 都 up 才返回 200，否则 503

**复杂度**：common/router.py health endpoint 扩展。

---

## P2 — 中期建设（明确收益，不影响当前运行）

### P2-1：Agent 回复质量评测集

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 2 |
| 稳定性收益 | 2 |
| 安全收益 | 2 |
| 工程收益 | 3 |
| 实施成本 | **4** |
| 实施风险 | 2 |
| **综合** | **1.9** |

**当前实现**：tests/ 目录无 eval/ 子目录。Agent 回复质量无量化保障。

**影响**：Prompt 迭代时不知道效果变化，换 LLM 时无法量化回归。

**改造**：
1. 编写 20-50 条黄金用例（用户问题 + 期望意图 + 期望回复摘要）
2. 框架：pytest + LLM-as-Judge（用同一 Provider 做打分模型，相似度 ≥ 0.7 算过）
3. 跑 nightly，不进 PR 流水线（慢 + 贵 + LLM 打分有漂移）
4. 通过率阈值 ≥ 0.8

**复杂度**：中（写用例需产品/运营配合）。

---

### P2-2：Worker Heartbeat 续租

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 2 |
| 稳定性收益 | 3 |
| 安全收益 | 1 |
| 工程收益 | 2 |
| 实施成本 | 2 |
| 实施风险 | 1 |
| **综合** | **2.25** |

**当前实现**：Worker 租约 30s，执行超过 30s 会被误接管。

**改造**：
1. Repository 加 `renew_lease(job_id, worker_id)` 方法：`UPDATE job_queue SET locked_at=now() WHERE id=? AND locked_by=?`
2. Worker 主循环加心跳协程：每 5s 调 renew_lease
3. 心跳失败 → 租约已被新 Worker 覆盖 → 当前 Worker 终止执行

**复杂度**：小（加 1 个方法 + Worker 主循环加心跳分支）。

---

### P2-3：SKIP_TENANT_PATHS 清理

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 3 |
| 稳定性收益 | 2 |
| 安全收益 | **4** |
| 工程收益 | 2 |
| 实施成本 | 2 |
| 实施风险 | 2 |
| **综合** | **2.55** |

**当前实现**：config 默认 `SKIP_TENANT_PATHS="/api/v1/docs,/api/v1/health,/api/v1/auth/login,/api/v1/auth/refresh,/api/v1/auth/register,/api/v1/courses,/api/v1/courses/"`

**问题**：`/api/v1/courses` 通配跳过租户隔离，但 courses 是多租户数据。**历史原因**：早期开发可能为了方便管理端跨租户查看，但设计上不合理。

**改造**：
1. 移除 `/api/v1/courses` 和 `/api/v1/courses/` 从 skip 列表
2. 如果确实需要跨租户查询 → 用 admin-tenant context（管理员权限 + 显式 set_tenant_id）
3. 回归测试所有 courses 相关路由

**风险**：移除 skip 后所有 courses 请求必须带租户头，管理端可能需要调整。

---

### P2-4：日志 JSON Formatter + 结构化

| 维度 | 打分 |
|------|:----:|
| 业务价值 | 1 |
| 稳定性收益 | 2 |
| 安全收益 | 1 |
| 工程收益 | 3 |
| 实施成本 | 2 |
| 实施风险 | 1 |
| **综合** | **1.95** |

**当前实现**：标准 logging，无 JSON formatter，日志采集困难。

**改造**：
1. 加 `pip install python-json-logger`（或自己实现 formatter）
2. lifespan 里 `logging.basicConfig(handlers=[JsonFormatter])`
3. 每条日志自动注入 trace_id / tenant_id / user_id
4. 开发环境保留 ConsoleFormatter，生产环境切 JSON

---

## P3 — 长期规划（暂时不值得）

| 项目 | 为什么现在不做 | 触发条件 |
|------|---------------|---------|
| 微服务拆分 | 18 模块全在一个 API 进程，Redis Pub/Sub 已跨实例够用。拆了增加运维成本不增加业务收益 | 单 API 进程 CPU 持续 > 70% 或团队 5+ 人独立维护 |
| Kafka / RabbitMQ | JobQueue + SKIP LOCKED + Redis Pub/Sub 已够。引入 MQ 增加运维成本，当前吞吐量不需要 | 后台任务 > 1000/s 或需要消息持久化重放 |
| LangGraph / 自研 DAG | AgentLoop 的 while 循环 + max_loops 够用，没有复杂分支/并行/条件路由 | 需要多 Agent 并行协作或复杂状态机 |
| OpenTelemetry Collector + Grafana + Jaeger | P0-1 先装 SDK + Console exporter，等 P1 验证有价值再上全链路 | 生产需要真正查链路时 |
| 支付/订单补全 + SDK 对接 | 已决定 B：机构直收会员费，系统只做课时管理 | 机构要求在线支付入口 |
| RAG Retriever 真接 pgvector | 已决定 A：标记 deprecated，静态知识拼 system prompt 够用 | FAQ 量 > 100 条或需要动态更新知识库 |
| SSE 流式对话 | 当前一次性 JSON 响应够用，Agent 回复短且结构化 | 需要打字机效果或长回复场景 |
| 前端自动化测试 | 三端前端质量尚可，手动 E2E 能覆盖 | 前端改动频率 > 每周 5 PR |
| DBA 自动化 + 备份 | 当前单节点 PG，数据量小 | 有第二台服务器或数据量 > 100GB |
| OpenAPI Client 自动生成 | 当前 `packages/api-client` 手动维护 + `api-types` 从 OpenAPI 生成，够用 | 前端团队扩展到 5 人+ |

---

## 优先级总览

```
P0 必须修:    P0-1 trace_id (1 周)
P1 优先做:    P1-1 安全中间件 + P1-2 退避 + P1-3 Redis 告知 + P1-4 慢查询 + P1-5 健康扩展
P2 中期:      P2-1 评测集 + P2-2 Heartbeat + P2-3 SKIP_TENANT 清理 + P2-4 日志 JSON
P3 长期/待定: 10 项（见上）
```

### 建议实施顺序（依赖关系）

```
Week 1: P0-1 (trace_id) ──┐
                           ├──> Week 1 同一 sprint 一起做
P1-1 (安全中间件) ─────────┤
P1-3 (Redis 故障告知) ─────┘

Week 2: P1-4 (慢查询) ─────┐
P1-5 (健康检查) ───────────┘  ──> 依赖 P0-1 的 trace_id 已经注入

Week 3: P1-2 (Worker 退避) ──┐
P2-2 (Heartbeat) ───────────┘  ──> 同属 Worker 可靠性，改同个模块

Week 4+: P2-1 评测集（按需）
         P2-3 SKIP_TENANT（安全加固，可独立）
         P2-4 日志 JSON（基础设施，可和 P0-1 一起）
```
