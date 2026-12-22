# 06 · 决策记录、待确认问题与暂缓事项

> 基线：`56b8a69`（2026-12-15）。状态均为 **Proposed**，待用户确认。

## 1. 架构决策

| ID | 决策 | 理由 | 状态 |
|----|------|------|------|
| D-01 | Access token 增加 `type=access`，认证依赖只接受 access；保留 120 分钟兼容旧 token 分支后移除 | 关闭 S-1，同时避免全员登出 | Proposed |
| D-02 | **单行计数器（`booked_count`）不使用 `SKIP LOCKED`**，改为阻塞 `FOR UPDATE` + `lock_timeout`；`SKIP LOCKED` 仅用于"从多行中抢一行"（job_queue claim） | `SKIP LOCKED` 对单行语义是"锁着就当不存在"，导致假满员（C-2）；超卖由 `chk_schedule_capacity` 与条件更新保证 | Accepted，已实施（C-2，规则 K-1 已同步修订） |
| D-03 | 批量排课用 SERIALIZABLE + 重试修复；**`btree_gist` EXCLUDE 约束列为后续评估** | 与 `create_schedule` 现方案一致、无迁移风险；EXCLUDE 需扩展、存量数据审计与软删除/状态条件设计 | Proposed |
| D-04 | 多租户过滤从 fail-open 改为"已认证上下文 fail-closed" | S-1 证明单点失误即可全表读取 | Proposed |
| D-05 | 不引入 MQ/Outbox/processed_events；`ai/reliability/outbox.py` 删除或保持学习代码定位 | 单库单事务即可保证一致性；推送可丢失可重拉 | Proposed |
| D-06 | 可观测性先做"结构化日志 + request_id"，不引入 OTel/Grafana 栈 | 零新组件解决 80% 排障问题 | Proposed |
| D-07 | 定时任务保留在 API 进程，但所有任务加 `pg_try_advisory_lock` 后才允许扩容 | 避免为单进程场景引入独立调度服务 | Proposed |
| D-08 | AI 写操作在规则链与 LLM 链统一"确认 + 幂等 + 审计" | 对齐 `.trae/rules/ai/mcp.md` | Proposed |
| D-09 | AI 经营分析采用指标注册表，不允许 LLM 生成 SQL | 租户隔离、性能与口径可测试（详见 agent-upgrade/07 TD-02） | Proposed |
| D-10 | 单 Agent Runtime + 场景配置，不做多 Agent | 工具 <30、领域单一；场景即可隔离工具/提示词/权限 | Proposed |

## 2. 规则与文档冲突

| # | Conflict | Evidence | Impact | Recommendation |
|---|----------|----------|--------|----------------|
| K-1 | 规则要求"抢名额 FOR UPDATE SKIP LOCKED" vs 单行计数器语义 | `.trae/rules/database/transaction.md`、`CLAUDE.md §7.3`、`schedule/repository.py:262-272` | 按规则实现即产生假满员 | ~~用户确认 D-02 后修订~~ 已修订：单行计数器阻塞 `FOR UPDATE` + `lock_timeout`，`SKIP LOCKED` 仅限多行抢任务 |
| K-2 | `project_rules.md #1` 称 `PERMISSION_CHECK_BYPASS` 默认 True | `core/config.py:139` 默认 False | 误导后续治理 | 更新为"已修复" |
| K-3 | `project_rules.md #2`、`CLAUDE.md §10.2` 称 `SKIP_TENANT_PATHS` 含 `/api/v1/courses` | `tenant_middleware.py:24-38` 已无此项 | 同上 | 更新为"已修复"，另记 D-04 |
| K-4 | `08-capability-audit.md` 称无 tool 执行持久化、无指数退避 | `ai/harness/recorder.py`、`ai/llm/openai_compat.py:119-142` | AI 规划基于过期认知 | 在原文档顶部加"已过期条目"说明 |
| K-5 | `03-task-state-machine.md` 称 Tool Call 状态未实现 | `tool_executions.status` | 同上 | 同上 |
| K-6 | `cancel_schedule` 注释依赖"FastAPI 依赖被动回滚" | `schedule/service.py:424-425` 在定时任务中不成立 | C-1 | TASK-P0-02 修复调用方；注释补充"调用方须保证失败即丢弃 session" |
| K-7 | `product-gap-analysis.md` 仍列大量已修复项 | F1–F6 验收记录 | 误读为当前问题 | 顶部标注"历史基线，截至 2026-10" |
| K-8 | `target-agent-architecture.md`（12-04）提出 Multi-Agent、顶层 `agent/` 目录、统一 `/agent/chat` | `docs/ai/architecture/target-agent-architecture.md:214-338` | 与 D-10 冲突 | 采纳 D-10，设计稿相应章节标注"不采纳" |

以上文档修订归入 E-4，待用户确认后统一执行。

## 3. 待确认问题

| # | 问题 | 验证方式 |
|---|------|---------|
| U-1 | 生产 `JWT_SECRET` 是否为强随机值 | 运维在服务器检查 `.env.prod` 中长度，**勿输出值** |
| U-2 | S-1 运行时复现 | TASK-P0-01 集成测试①先在修复前运行，应失败（返回其他租户数据），以证实漏洞 |
| U-3 | 是否已有 C-1 导致的历史脏数据 | 05 TASK-P0-02 上线后核查 SQL |
| U-4 | 生产 `AUTO_FINISH_ENABLED` 取值（影响 C-4 严重度） | 查看 `.env.prod` |
| U-5 | OSS 是否按上传扩展名决定 Content-Type、bucket 是否公共读（影响 S-4） | 查看 `core/oss/` 阿里云实现与 bucket ACL |
| U-6 | nginx 是否正确传递 `X-Forwarded-For` 且限流中间件信任该头 | `infra/nginx/*.conf` + `middleware/rate_limiter.py` |
| U-7 | deploy 是否仅在 CI 通过后触发 | `deploy.yml` `on:` 配置与分支保护规则 |
| U-8 | admin-web 不做前端按钮级权限是否为有意设计 | 产品确认 |
| U-9 | 教师是否应能查看全租户即将到期会员卡（A-4） | 产品确认 |
| U-10 | OSS/ASR/Ark SDK 是否存在同步阻塞调用 | 逐一检查 `core/oss/`、`modules/asr/`、`ai/llm/` 客户端实现 |
| U-11 | 微信小程序是否已真实上线（影响对外表述） | 生产环境验证 |

## 4. 暂缓建设事项

见 `03-optimization-backlog.md` D 类与 `04-technical-roadmap.md` 第五阶段触发条件。核心原则：**不为"企业级"而引入组件；每项暂缓都有明确的重新评估触发条件。**
