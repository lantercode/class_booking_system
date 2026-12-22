# 04 · 技术迭代路线图

> 审计日期：2026-12-15 ｜ 总周期：8 周（按人日估算）

---

## 路线图依赖图

```
第一阶段 ──┬──> 第二阶段 ──┬──> 第三阶段 ──> 第四阶段 ──> 第五阶段
 安全/可观测    Worker 可靠性     Agent 工程能力    自动化/交付      长期演进

Week 1-2        Week 3           Week 4-6          Week 6-7         持续
```

**注意**：阶段之间有部分重叠。第一阶段的 P1-4 慢查询依赖 P0-1 的 trace_id 注入——要等 Week 1 做完再 Week 2 。但 P1-2 退避和 P2-2 Heartbeat 可以在 Week 3 一起做，因为改同一个模块。

---

## 第一阶段：安全与可观测性地基（Week 1-2，~10 人日）

### 目标
补齐生产级安全基线 + 可观测性地基。**消除 SLA 级排查盲区**。

### 任务清单

| ID | 任务 | 优先级 | 前置 | 人日 |
|----|------|:------:|------|:----:|
| T01 | OpenTelemetry SDK + trace_id middleware | P0 | 无 | 3 |
| T02 | log filter 自动注入 trace_id + JSON formatter | P0 | T01 | 2 |
| T03 | main.py CORS 改 config 化 + TrustedHost + SecurityHeaders | P1 | 无 | 1 |
| T04 | Runtime Redis 故障显式告知用户 | P1 | 无 | 0.5 |
| T05 | SQLAlchemy 慢查询 listener (>1s) | P1 | T01 | 1 |
| T06 | 健康检查扩展 DB/Redis 状态 | P1 | T01 | 0.5 |

### 预期收益
- 线上"用户约课失败"可串联完整请求链路（API → Service → DB → Agent）
- Redis 故障时用户看到友好消息，不是静默"失忆"
- 安全中间件对齐 OWASP FastAPI checklist

### 验收标准

1. 每个请求日志带 `trace_id` 字段，可跨 service 层串联
2. `curl -v http://localhost:5173/api/v1/...` 响应头有 `X-Request-ID`
3. 日志 JSON 格式：`{"timestamp": "...", "trace_id": "...", "level": "info", "message": "..."}`
4. CORS 白名单可通过 `CORS_ORIGINS="https://xxx.com,https://yyy.com"` 环境变量设置
5. SecurityHeaders 响应头：`Content-Security-Policy`、`X-Frame-Options: DENY`、`Referrer-Policy`
6. Redis 挂掉后 AI Chat Panel 显示"连接不稳定，暂时看不到之前的对话记录"
7. 查询 > 1s 自动 warning 日志
8. `/api/v1/health` 返回 `{"status": "ok", "db": "up", "redis": "up"}`

---

## 第二阶段：Worker 可靠性加固（Week 3，~5 人日）

### 目标
减少无效重试 + 防惊群 + 长任务不误接管。

### 任务清单

| ID | 任务 | 优先级 | 前置 | 人日 |
|----|------|:------:|------|:----:|
| T07 | Worker 失败任务指数退避 + run_at 更新 | P1 | 无 | 1 |
| T08 | JobQueue claim SQL 加 `run_at <= now()` 过滤 | P1 | T07 | 0.5 |
| T09 | Outbox Dispatcher dispatch_once 失败退避 | P1 | 无 | 0.5 |
| T10 | Worker Heartbeat 续租协程（每 5s） | P2 | 无 | 1 |
| T11 | Outbox Consumer 消费重试退避 | P2 | 无 | 0.5 |
| T12 | 并发集成测试（双 Worker + 退避分散） | P1 | T07/T08 | 1 |

### 预期收益
- 失败任务 10 分钟内重试分散，惊群消除
- Worker 长任务（60s 内）不会被误接管
- Outbox 投递失败不会持续压下游

### 验收标准

1. mark_failed 后 run_at = now() + min(300, 5 × 2^attempt) + random
2. 100 个失败任务，claim 时间标准差 > 5s（分散）
3. Worker A claim 后 heartbeat 正常，Worker B 不会在租约内接管
4. Outbox Dispatcher 失败后按指数退避重试
5. 并发测试（双 Worker + 退避）通过

---

## 第三阶段：AI Agent 工程能力（Week 4-6，按需，~10 人日）

### 目标
Agent 回复质量可量化 + 可选 SSE 流式 + 错误路径显式告知。

### 任务清单

| ID | 任务 | 优先级 | 前置 | 人日 |
|----|------|:------:|------|:----:|
| T13 | 20-50 条黄金用例编写（产品/运营配合） | P2 | 无 | 2 |
| T14 | 评测框架（pytest + LLM-as-Judge） | P2 | T13 | 2 |
| T15 | 退避 retry_policy.py 接入 AgentLoop._should_retry | P2 | 无 | 1 |
| T16 | AgentLoop 执行 trace 返回（非 SSE，先结构化 JSON） | P2 | T01 | 2 |
| T17 | （可选）SSE 流式对话（StreamingResponse） | P3 | T16 | 3 |

### 预期收益
- Prompt 迭代有量化基准
- Agent 执行过程对前端透明（当前黑盒）
- Worker 错误路径显式退避重试

### 验收标准

1. `python -m pytest tests/eval/ -v` 能跑 20+ 黄金用例
2. 通过率 ≥ 0.8（可接受 LLM 打分漂移）
3. AgentLoop._should_retry 走 retry_policy 四道闸
4. /ai/chat 响应加 `"trace": [{"tool": "create_booking", "status": "success", "duration_ms": 120}]`
5. SSE 流式（可选）：打字机效果 + 工具调用事件推送

---

## 第四阶段：安全加固（Week 6-7，可选，~5 人日）

### 目标
健康基线 + 登录防暴力破解 + 上传类型校验（原 SKIP_TENANT 清理已勘误作废）。

### 任务清单

| ID | 任务 | 优先级 | 前置 | 人日 |
|----|------|:------:|------|:----:|
| ~~T18~~ | ~~SKIP_TENANT_PATHS 移除 `/api/v1/courses`~~（**勘误：不成立，已作废**） | — | — | 0 |
| ~~T19~~ | ~~管理端 courses 跨租户查询改造（admin-tenant context）~~（随 T18 作废） | — | — | 0 |
| T20 | 健康检查扩展（P1-5 已在 Week 1 做，不再重复） | P1 | T01 | — |
| T21 | 登录失败锁定（attempts + window） | P2 | 无 | 1.5 |
| T22 | Upload 文件类型白名单 + MIME 校验强化 | P2 | 无 | 1 |

### 预期收益
- 课程数据严格租户隔离
- 登录防暴力破解
- 上传安全基线

### 验收标准

1. 删除 `/api/v1/courses` SKIP 后，所有 courses 请求必须带 tenant header
2. 管理端 admin 角色能跨租户查询 courses
3. 同 IP 10 分钟内登录失败 5 次 → 锁定 15 分钟
4. Upload 只允许 `image/*` + `application/pdf`

---

## 第五阶段：长期演进（有业务驱动才做）

### 目标
不预设具体周期。触发条件驱动。

| 触发条件 | 建议建设 | 理由 |
|---------|---------|------|
| 单 API CPU 持续 > 70% | 微服务拆分（booking/membership 独立 API） | 有性能瓶颈才值得 |
| 后台任务 > 1000/s | Kafka / RabbitMQ + 独立 Worker 服务 | JobQueue 撑不住时 |
| FAQ/规章制度 > 100 条 | RAG Retriever 真接 pgvector + Embedding | 知识量大了 system prompt 塞不下 |
| 机构要求在线支付 | 补全 order/payment 模块 + SDK 对接 | 商业闭环需求 |
| 前端团队 5+ 人独立维护 | 前端自动化测试（Playwright）+ Storybook | 多人协作需要 |
| 生产 SSE/WebSocket 频繁断连 | Redis Pub/Sub 跨实例消息同步 + 客户端重连协议 | 多实例部署需要 |
| DB 数据量 > 100GB | 分表/归档 + 只读副本 | 查询性能瓶颈 |

---

## 不做清单（明确放弃）

| 项目 | 理由 |
|------|------|
| 微服务拆分（当前） | 18 模块单进程 + Redis Pub/Sub 跨实例够用，拆了增加运维成本不增加业务收益 |
| Kafka / RabbitMQ（当前） | JobQueue + SKIP LOCKED + Redis Pub/Sub 够支撑当前吞吐量 |
| LangGraph / 自研 DAG | AgentLoop while 循环 + max_loops 够用，无复杂分支/并行/条件路由需求 |
| 多 Agent 协作运行时 | Trae 客户端侧的多 Agent 是开发体验，运行时只需要意图识别 + 工具调用 |
| Payment/Order 模块补全 | 已决定 B：机构直收会员费，系统只做课时管理 |
| RAG Retriever 真接 pgvector（当前） | 已决定 A：标记 deprecated，静态知识拼 system prompt 够用 |
| LangChain / LlamaIndex | 自研 Agent Runtime 已满足需求，引入框架增加学习成本 |
| Docker Compose 多 API 实例 + Nginx upstream | 当前单实例够用，多实例 SSE/Notify 跨实例同步问题（需要 Redis Pub/Sub） |
