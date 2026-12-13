# 学习进度与薄弱点

## 0. 当前位置（断点续学用）

- **阶段**：P1 / Day07 / Task A 练习1（并发抢最后名额测试）
- **已完成**：三个前置概念题全对（1-B 立即失败 / 2-B 状态+终态断言 / 3-B 先查再插有 TOCTOU）；已读懂四张表角色（`course_schedules`、`bookings`、`membership_cards`、`membership_card_transactions`）与 snapshot 概念。
- **断点（下一步）**：回答两个问题 → ① snapshot 的四个查询各查什么表/字段/过滤条件；② 并发前 `used_credits=3`、流水=3，并发后期望值是多少。答完开始写 `tests/integration/test_booking_last_seat_concurrency.py` 的 `snapshot()` 与断言。
- **参考资料**：`day07-exercise1-analysis.md`（第 2、3、7 节）+ `05-coding-exercises.md` 练习 1。
- **环境提醒**：集成测试必须显式 `TEST_DATABASE_URL` 指向 `dance_saas_test`（库名须含 `test`），Redis 自动用 db 15。

## 1. 总体进度

| 阶段 | 主题 | 状态 | 前置 | 计划产出 | 完成标志 |
|---|---|---|---|---|---|
| P0 | 只读审计 + 规划 | ✅ 本轮完成 | — | 本目录 14 份文档 | 你确认规划 |
| P1 | Day07 并发与幂等 | ⏳ 待开始 | P0 | 并发/回滚测试 + 实验记录 | 并发不超卖 + 能讲清事务 |
| P2 | Day08 工具状态 | ⏳ | P1 | tool_execution 原型 | 重复调用只产生一次成功 |
| P3 | Day09 任务状态机 | ⏳ | P2 | 状态机 + 恢复函数 | 5 个恢复用例通过 |
| P4 | Day10 超时与重试 | ⏳ | P3 | 分类器 + 退避 | 写操作无幂等不重试 |
| P5 | Day11 Worker 调度 | ⏳ | P4 | 双 Worker 实验 | 认领互斥 + 旧写风险证据 |
| P6 | Day12 Outbox | ⏳ | P5 | Outbox+Consumer 原型 | 重复投递只消费一次 |

## 1.1 已实现能力影子重建进度（Task B）

| ID | 单元 | 对应阶段 | 状态 | 差分验收 |
|---|---|---|---|---|
| R07-1 | 预约创建编排 | P1 | 未开始 | — |
| R07-2 | 名额原子占位 | P1 | 未开始 | — |
| R07-3 | 幂等仓储与冲突 | P1 | 未开始 | — |
| R08-1 | 工具四关校验 | P2 | 未开始 | — |
| R08-2 | AgentLoop 预算与重试 | P2 | 未开始 | — |
| R08-3 | Redis Session | P2 | 未开始 | — |
| R09-1 | 认领与 Worker 回写 | P3/P5 | 未开始 | — |
| R10-1 | 取消与回补 | P4 | 未开始 | — |
| R12-1 | 通知总线 | P6 | 未开始 | — |

规则：Task A（新能力）与 Task B（影子重建）一次只做一个；Task B 差分不等价则停在当前阶段。

## 2. 六天资料自评基线（来自你上传的归档）

| 天 | 已能讲清 | 尚未掌握 / 需动手 |
|---|---|---|
| Day07 | 超时≠失败、事务回滚、同 key 重放 | SQLAlchemy Async 事务、条件更新、幂等表设计、并发测试 |
| Day08 | 工具链路、可信身份、PG 持久化 | MCP 与 FastAPI 权限边界、Runtime 状态恢复、租户校验落地 |
| Day09 | 幂等、PENDING/RUNNING/SUCCESS、Redis/PG 分工 | 三层状态、心跳/租约/认领、补偿对账 |
| Day10 | Timeout、幂等键复用、HTTP≠业务 | 三层状态机、重试预算/退避/熔断、幂等记录并发 |
| Day11 | Worker、SKIP LOCKED、Fencing 概念 | 锁行为细节、租约参数、Fencing 落点、认领事务边界 |
| Day12 | 跨存储边界、Outbox/Consumer 概念 | 投递状态、ACK、消费失败恢复、四种状态区分 |

## 3. 本项目审计带来的认知修正

| 你资料中的假设 | 项目真实情况 | 要记住的结论 |
|---|---|---|
| 可能用 Redis Lua 扣库存 | 完全没用；并发在 PostgreSQL | 不要把教学方案当项目现状 |
| 可能有 Agent Task 表 | 没有 | Day09/11 的恢复要先设计再实现 |
| 可能有 Outbox | 没有 | Day12 是原型练习，不是改造现有链路 |
| 可能用条件 UPDATE 占名额 | 用 `FOR UPDATE SKIP LOCKED` + 条件 | 两种方案都能防超卖，语义不同 |
| 工具调用可能有执行记录 | 只有 Redis 会话与日志 | Day08 的核心缺口 |
| 重试可能有指数退避 | `mark_failed` 立即可重 claim | Day10 的核心缺口 |
| 可能有 Fencing Token | 没有 | Day11 的核心风险 |

## 4. 复习节奏（沿用资料计划，按本轮启动日顺延）

| 时间 | 方式 | 重点 |
|---|---|---|
| 当日 | 合上资料复述 | 当天状态机/流程 |
| +1 天 | 闪卡 | 易混概念（幂等键 vs 唯一约束、Task vs Tool vs Booking） |
| +3 天 | 面试口述 | 完整方案讲解 |
| +7 天 | 结合项目 | 打开代码逐行对应 |
| +14 天 | 综合模拟 | 故障恢复 + 并发 + 一致性综合 |

## 5. 当前待你确认的 3 件事

1. 是否按 P1～P6 顺序推进（默认从 Day07 开始）。
2. 测试环境是否已有独立测试库与 Redis DB（决定能否做真实并发/故障注入）。
3. 是否允许新建 `apps/api/src/app/ai/reliability/` 原型目录与测试文件（仍不改现有业务代码）。

## 6. 测试环境实测（2026-11-28，只读检查）

| 项 | 实测结果 | 判断 |
|---|---|---|
| `.venv` | 存在 | 可用 |
| 默认数据库 | `dance_saas`（localhost:5432） | 这是开发库，**不能**跑集成测试 |
| `TEST_DATABASE_URL` | 未设置 | 跑集成测试时必须显式传入 |
| `dance_saas_test` | 已存在，29 张表，alembic `c9d0e1f2a3b4 (head)` | 独立测试库可用 |
| Redis | db 0 可 PING；测试 conftest 自动切 db 15 并 flushdb | Redis 隔离已内置 |
| psql / redis-cli | 未安装 | 用 Python 客户端验证即可 |

判断「是否具备独立测试环境」的三条标准：
1. `TEST_DATABASE_URL` 指向的库名包含 `test`（集成测试有硬守卫，`tests/integration/conftest.py:14-24`）。
2. 该库已迁移到 head（当前已满足）。
3. 测试 Redis 使用独立 db（conftest 默认 db 15），且不会对开发 db 0 执行 flushdb。

运行集成测试的安全写法（不打印口令）：

```bash
cd apps/api
TEST_DATABASE_URL=$(PYTHONPATH=src .venv/bin/python -c \
  'from app.core.config import get_settings as g; s=g(); print(s.DATABASE_URL.rsplit("/",1)[0]+"/dance_saas_test")') \
PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_booking_card_concurrency.py -q
```

## 7. 本轮结论

- 六天知识已建立地图与依赖。
- 项目真实能力：**HTTP 级预约幂等与并发安全较完整；Agent 任务级可靠性基本空白；任务队列基础设施可用但缺退避与 fencing；无 Outbox**。
- 下一步：等你确认后，从 Day07 的第一个任务开始（编写并发抢最后名额测试，由你完成核心断言）。
