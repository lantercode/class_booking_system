# AI Agent 工程实战训练｜总路线图

> 项目：class_booking_system（FastAPI + SQLAlchemy Async + PostgreSQL + Redis + FastMCP）
> 资料基础：Day07～Day12 六份面试训练归档
> 本文状态：**只读审计 + 规划**。未修改任何业务代码。
> 生成日期：2026-11-28

## 0. 本轮做了什么 / 没做什么

已做：
1. 完整读取 Day07～Day12 六份资料。
2. 建立六天知识地图与依赖关系。
3. 审计预约并发、幂等、AI Agent 运行时、任务队列、通知总线的真实代码。
4. 区分「已实现 / 部分实现 / 未实现 / 无证据」。
5. 制定六阶段训练计划与第一批异常注入场景。

未做（按要求等待确认）：
- 不修改业务代码。
- 不执行压测、故障注入或数据库变更。
- 不把资料里的目标设计描述成项目现状。

## 1. 训练规则（70% / 30%）

| 角色 | 负责内容 |
|---|---|
| AI（70%） | 架构梳理、代码定位、流程解释、接口设计、代码骨架、辅助代码、异常注入方案、测试框架、代码审查、结果分析、分层提示 |
| 你（30%，必须独立完成） | 核心业务逻辑、状态机判断、幂等键处理、事务边界、并发控制、超时重试策略、Worker 认领、Outbox 处理、Consumer 幂等、核心测试断言与恢复逻辑 |

判定标准：**代码能跑 ≠ 已掌握**。必须能解释为什么这样写、能画图、能定位真实代码、能识别异常、能写测试。

## 2. 六天知识地图

| 天 | 主题 | 核心概念 | 与项目真实模块的映射 | 资料自评掌握度 |
|---|---|---|---|---|
| Day07 | 高并发预约与 Agent 工具幂等 | PostgreSQL 事务、行级锁、条件更新、Redis 并发控制、幂等键、重复请求、超卖、Agent 重复调用 | `modules/booking`、`modules/schedule`、`idempotency_keys` 表、`scripts/verify_booking_idempotency.py` | 概念能讲，代码未实践 |
| Day08 | 工具调用可靠性与状态管理 | Tool 定义/输入输出/执行状态、Redis Session、PostgreSQL 持久化、重复执行、失败恢复 | `ai/agent/runtime.py`、`ai/agent/loop.py`、`ai/agent/session.py`、`ai/mcp_server.py`、`modules/ai/router.py` | 流程能讲，边界需巩固 |
| Day09 | 任务状态机、断点恢复与可靠执行 | PENDING/RUNNING/SUCCESS/FAILED、状态转换约束、任务持久化、Worker 异常退出、断点恢复、重试 | `modules/task`（job_queue + worker）与 booking 幂等；**Agent Task 状态机未实现** | 能讲清，缺实践 |
| Day10 | 超时、重试与异常处理 | asyncio 超时、网络/Redis/PG 异常、指数退避、最大重试、可重试/不可重试、幂等与重试 | `ai/agent/loop.py` 的预算/重试、`task/worker.py` 的重试、`session.py` 的异常吞掉 | 部分掌握 |
| Day11 | Runtime 并发控制与任务调度 | Worker、Task Queue、原子认领、Heartbeat、Lease、Zombie Worker、Fencing Token | `task/repository.py` 的 `FOR UPDATE SKIP LOCKED`、`task/worker.py`、`main.py` 生命周期 | 概念掌握，实现待动手 |
| Day12 | 任务调度与状态一致性 | PG/Redis 职责、跨存储事务边界、Outbox、Dispatcher、Consumer、processed_events、最终一致性 | 项目**无 Outbox/processed_events**；`notify/bus.py` 是尽力而为的 Redis Pub/Sub 信号 | 概念掌握，缺实现 |

## 3. 知识依赖关系

```mermaid
graph TD
    D07[Day07 并发+事务+幂等键] --> D08[Day08 工具调用状态与持久化]
    D07 --> D09[Day09 任务状态机与断点恢复]
    D08 --> D09
    D09 --> D10[Day10 超时/重试/异常分类]
    D09 --> D11[Day11 Worker 认领/租约/接管]
    D08 --> D11
    D10 --> D11
    D11 --> D12[Day12 Outbox/Consumer/最终一致性]
    D07 --> D12
```

依赖解释：
- Day07 的「稳定幂等键 + 同事务提交」是所有后续恢复逻辑的地基。
- Day08 的「Tool Call 状态」与 Day09 的「Task 状态」必须分层，否则 Day10/11 会混淆。
- Day11 的租约接管必须复用 Day07/09 的幂等结果，否则接管即重复预约。
- Day12 的 Outbox 是 Day11 异步化的延伸；没有可靠事件表时，只能用「信号 + 客户端重查」。

## 4. 重复知识、递进知识、易混淆点

### 4.1 重复出现（同一结论反复强化）
- 超时不等于业务失败；数据库可能已提交，只是响应丢失。
- 同一逻辑请求重试必须复用同一个 `idempotency_key`。
- 关键幂等记录与业务记录应尽量同一 PostgreSQL 事务提交。
- Redis 不能作为预约事实或关键幂等结果的唯一存储。
- Redis Lua 只保证 Redis 内部原子性，不保证 Redis 与 PostgreSQL 跨系统事务。

### 4.2 递进关系
- Day07：单请求幂等 → Day09：任务级恢复 → Day10：重试预算 → Day11：多 Worker 接管 → Day12：跨存储最终一致。
- 状态分层递进：Booking 状态（Day07）→ Tool Call 状态（Day08）→ Agent Task 状态（Day09）→ 事件/消费状态（Day12）。

### 4.3 最容易混淆
| 易混点 | 正确区分 |
|---|---|
| 业务唯一约束 vs 请求幂等键 | 前者防「业务上不允许的重复数据」；后者识别「同一次请求的重试」并重放结果 |
| 幂等键 vs event_id | 前者标识业务请求；后者标识事件；processed_events 记录消费结果 |
| Task 状态 vs Tool 状态 vs Booking 状态 | 三层生命周期不同，不能互相映射 |
| Heartbeat vs Lease | 心跳是信号，租约是带期限的执行权 |
| Lease 过期 vs Worker 死亡 | 过期只说明没续上，旧 Worker 可能恢复成 Zombie |
| Fencing Token vs 幂等键 | 前者保护执行权，后者保护业务副作用 |
| 事件投递 vs 事件消费 vs 用户收到响应 | 三个不同阶段 |
| PG COMMIT 后 ROLLBACK | 已提交不能再回滚；撤销要走独立取消业务 |

## 5. 代码审计总览

### 5.1 已实现（有代码 + 有测试或明确证据）

| 能力 | 证据位置 |
|---|---|
| 预约创建幂等（Idempotency-Key） | `apps/api/src/app/modules/booking/service.py:158-177, 242-255, 363-390`；`models.py:147-181`；迁移 `c9d0e1f2a3b4_create_idempotency_keys_table.py` |
| 同 key 异参数拒绝（request_hash） | `service.py:74-91`；脚本 `scripts/verify_booking_idempotency.py` 断言 409 |
| 名额并发控制 | `modules/schedule/repository.py:216-242`：`SELECT ... FOR UPDATE SKIP LOCKED` + `booked_count < capacity` |
| 有效预约业务唯一约束 | `booking/models.py:76-90` 部分唯一索引 `uq_bookings_schedule_student_active` |
| 扣次幂等 | `membership/models.py:305-321` 部分唯一索引；扣次键 `booking_{id}_deduct`（`service.py:314`） |
| 学员级串行化 | `service.py:242-255` advisory lock（`lock_student_booking_scope`） |
| 后台任务表 + 唯一幂等键 | `modules/task/models.py:25-57`；迁移 `f7a8b9c0d1e2_create_job_queue_table.py` |
| Worker 原子认领 | `task/repository.py:183-205`（`FOR UPDATE SKIP LOCKED` + `UPDATE ... RETURNING`） |
| 租约超时回收 | `task/repository.py:157`；`TASK_WORKER_LEASE_SECONDS=120`（`config.py:143`） |
| 重试到 DEAD | `task/worker.py:216-235`；`task/repository.py:225-264` |
| Worker 生命周期接入 | `main.py:256-269`（`TASK_WORKER_ENABLED` 开关） |
| AI 工具循环 + 预算 | `ai/agent/loop.py:35, 106-132, 189-198` |
| AI 写操作确认令牌 | `ai/agent/action_token.py:39-92` |
| AI 会话 Redis 隔离 | `ai/agent/session.py:18-57, 119-147` |
| Redis Pub/Sub 变更信号 | `modules/notify/bus.py:132-167, 177-202` |
| 已有测试 | `tests/unit/test_booking_idempotency.py`、`test_task_queue.py`、`test_notify_bus.py`、`test_idempotency_cleanup.py`、`test_ai_*` |

### 5.2 部分实现

| 能力 | 现状 | 缺口 |
|---|---|---|
| Agent 工具状态记录 | 只有对话历史 + 中间状态（`ai:state`，TTL 600s） | 没有 tool_execution 记录表；工具成功/失败/超时不落库 |
| 任务重试退避 | 失败后 `status=failed`，下一 tick 立刻可再 claim | 没有指数退避、没有 `run_at` 后移（`mark_failed` 未改 run_at） |
| 写工具可用性 | 有 `create_booking/cancel_booking` 工具与确认接口 | 默认 `AI_LLM_WRITE_TOOLS=False`、`AI_LLM_READONLY_ONLY=True`，线上默认不可写 |
| 实时通知 | Redis Pub/Sub 信号 + 本地降级 | 不持久化，订阅者离线即丢；项目用「只推信号、客户端重查」规避 |
| 取消预约幂等 | 有业务状态校验，重复取消不会重复副作用 | 未接 `Idempotency-Key`，不返回首次结果 |

### 5.3 未实现（搜索无代码证据）

- Outbox 表 / Dispatcher / Consumer / processed_events（全仓搜索 `outbox|processed_events|dispatcher` 无匹配）。
- Agent Task 表与状态机（搜索 `agent_task|task_execution|tool_execution` 无匹配）。
- Heartbeat / Fencing Token / `lease_version`（搜索无业务实现）。
- Agent 断点恢复、工具执行结果持久化与重放。
- Redis Lua 库存脚本（项目并发控制全部在 PostgreSQL）。

### 5.4 无证据 / 待亲手复核

- `modules/ai/router.py`、`ai/mcp_server.py` 的具体行号来自子代理审计，Day08 需你亲手打开确认。
- 生产环境是否开启 `TASK_WORKER_ENABLED`、`AI_LLM_WRITE_TOOLS` 未知。
- 是否存在未纳入 `apps/api/src` 的部署脚本/外部消费者，未审计。

## 6. 六阶段训练计划

| 阶段 | 主题 | 核心实战任务（你独立完成 30%） | 主要产出 | 前置 |
|---|---|---|---|---|
| P1 | Day07 并发与幂等 | 编写并发抢最后名额测试；补一个「事务中途失败回滚」测试；解释 SKIP LOCKED 快失败语义 | 测试文件 + 实验记录 | 无 |
| P2 | Day08 工具状态 | 为工具调用设计并实现 tool_execution 记录（独立原型，不改现有业务表） | 表/模型原型 + 状态流转测试 | P1 |
| P3 | Day09 任务状态机 | 设计 Agent Task 状态机与断点恢复判断函数（先纯函数 + 单测） | 状态机实现 + 恢复用例 | P2 |
| P4 | Day10 超时与重试 | 实现异常分类器 + 指数退避 + 重试预算；接入工具执行包装层 | 重试模块 + 故障注入测试 | P3 |
| P5 | Day11 Worker 调度 | 基于真实 `job_queue` 做双 Worker 认领实验；补「租约过期接管 + 旧 Worker 写入」实验 | 并发实验报告 + 认领/接管断言 | P4 |
| P6 | Day12 Outbox | 实现最小 Outbox + Dispatcher + Consumer + processed_events（测试库独立表） | 端到端最终一致性测试 | P5 |

执行纪律：每次只推进一个阶段中的一个明确任务；先你写，再我审查；失败后先给提示，最后才给参考实现。

## 7. 文档索引

| 文件 | 内容 |
|---|---|
| `01-system-architecture.md` | 16 个模块职责、架构图、PG vs Redis 对比 |
| `02-agent-execution-flow.md` | Agent 请求时序、预约工具时序、正常链路逐步讲解 |
| `03-task-state-machine.md` | 四层状态机、Worker 调度流程、Outbox 目标流程 |
| `04-failure-injection-catalog.md` | 18 个异常场景 + 安全注入规范 |
| `05-coding-exercises.md` | 六阶段练习：输入输出、骨架、TODO、验收 |
| `06-testing-and-acceptance.md` | 测试环境、现有测试清单、验收清单、证据模板 |
| `07-learning-progress.md` | 进度表、薄弱点、复习计划 |
| `day07.md` ~ `day12.md` | 每日学习记录与实战任务 |

## 8. 事实与设计边界声明

- 本文所有「文件:行号」均来自当前仓库只读审计；标注「待复核」的需亲手确认。
- 资料中的目标架构（Outbox、Agent Task、Fencing Token 等）在项目中**尚未实现**，文中一律标注「目标设计」。
- 项目已实现的能力不因资料未提及而被否定；资料中的教学 SQL 也不代表项目真实 SQL。

## 9. 已实现能力的 30% 重写计划（补充）

> 已实现 ≠ 已掌握。对已经落地的核心能力，同样按「你写 30% 核心逻辑」执行，但**不在生产链路里改代码**，而是做「影子重建 + 差分验收」。

### 9.1 三种重建模式

| 模式 | 做法 | 风险 | 何时用 |
|---|---|---|---|
| A. 影子重写（默认） | 在 `apps/api/tests/rebuild/` 新建同签名实现，测试导入你的版本，与真实实现对比可观察结果 | 低 | 所有已实现单元 |
| B. 挖空填空 | 复制现有函数到练习文件，挖掉核心分支留 TODO | 低 | 单个函数级训练 |
| C. 分支替换（可选） | 在独立 feature 分支用你的实现替换旧实现，跑全量回归 | 高，需单独批准 | 影子重建连续通过后 |

铁律：
1. 生产代码零改动；影子模块只能被测试导入。
2. 先有「行为契约测试」，再有你的实现；契约由我写、你审查。
3. 差分测试只比较**可观察结果**（返回码、DB 终态、调用次数），不比较内部写法。
4. 不直接复制现有实现；可以读，但要能闭卷重写并解释。

### 9.2 已实现单元清单

| ID | 对应 Day | 现有实现 | 你写的核心 30% | 我提供的 70% | 验收 |
|---|---|---|---|---|---|
| R07-1 | Day07 | `BookingService.create_booking_with_outcome`（`service.py:135-400`） | 编排顺序、幂等预检、锁后重查、失败回滚、提交边界 | 行为用例、fixture、差分 harness | 返回码 + DB 终态与现实现一致 |
| R07-2 | Day07 | `ScheduleRepository.increment_booked_count`（`schedule/repository.py:216-242`） | 锁模式、容量条件、失败返回语义 | 三组边界 + 并发 harness | 20 次并发不超卖 |
| R07-3 | Day07 | 幂等仓储与重放（`service.py:1535-1590`） | 同 key 同参重放、异参 409、并发插入冲突回读 | 并发插入/409/唯一冲突用例 | 三种冲突分支全通过 |
| R08-1 | Day08 | `_gate` / `_authorize` / `execute_tool`（`mcp_server.py:397-451, 946`） | 四关顺序、拒绝分支、可信身份来源 | 越权矩阵、mock Service | 越权请求不触达 Service |
| R08-2 | Day08 | `AgentLoop.run` / `_should_retry`（`loop.py:97, 227`） | 终止条件、预算扣减、写操作不重试 | 假 LLM/假工具、超时与超预算用例 | 不超轮次、不超预算 |
| R08-3 | Day08 | `SessionManager`（`session.py:18-155`） | key 隔离、TTL、锁获取释放、异常降级 | Redis 故障 mock、并发会话用例 | 用户隔离 + 故障不阻断 |
| R09-1 | Day09/11 | `claim_for_update_skip_locked` + `worker._execute_one`（`repository.py:183-205`；`worker.py:187-235`） | 可认领条件、认领 SQL、attempts/dead 判定、终态回写 | 双 Worker harness、租约过期 fixture | 互斥认领、接管、dead 转换 |
| R10-1 | Day10 | `cancel_booking` + 回补（`service.py:415-534`） | 取消状态校验、名额回补、扣次回补、幂等键、事务边界 | 重复取消、回补失败注入 | 不重复回补、名额不为负 |
| R12-1 | Day12 | `publish_change` / `start_listener`（`notify/bus.py:132-202`） | 发布失败降级、订阅分发、边界说明 | Redis 断开 mock、消息丢失实验 | 故障不影响业务，能说明为何不是 Outbox |

### 9.3 我具体怎么协助（70%）

1. **写行为契约**：把现有实现的可观察行为固化成测试（characterization tests），你先读懂契约再动手。
2. **给骨架与夹具**：函数签名、DTO、fixture、故障注入点由我提供；核心分支留 TODO。
3. **搭差分 harness**：同一组输入分别跑真实实现与影子实现，比较返回码、DB 终态、副作用次数。
4. **分级提示**：卡住时按「概念 → 代码定位 → 伪代码 → 局部示例 → 完整参考」逐级给，不直接跳答案。
5. **逐行审查**：重点问「为什么这个顺序」「为什么这里要重查」「异常时哪张表必须回滚」。
6. **执行与复盘**：跑测试、分析差异、定位是契约问题还是实现问题。
7. **防作弊验收**：随机参数变体 + 闭卷重写 + 口述答辩，三者都过才算掌握。

### 9.4 推进方式

每个阶段有两个任务槽：
- **Task A**：该天的新能力实战（现有 P1～P6 计划）。
- **Task B**：该天的影子重建单元（R 系列）。

一次只推进一个任务；建议先 A 后 B。Task B 未通过差分验收，不进入下一阶段。
