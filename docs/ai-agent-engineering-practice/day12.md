# Day12 学习记录：Agent Runtime 任务调度与状态一致性

> 资料：`Day12_Agent_Runtime任务调度与状态一致性.md`

## 1. 学习目标

- 能区分 PostgreSQL 与 Redis 的职责边界。
- 能解释跨存储事务为什么不能靠单机事务解决。
- 能设计 Outbox、Dispatcher、Consumer、processed_events。
- 能说清「业务提交 / 事件投递 / 事件消费 / 用户响应」四个阶段。

## 2. 资料要点（保留原技术结论）

1. PostgreSQL 是事实源；Redis 是缓存/协调/信号，不可作为最终一致性依据。
2. Outbox 解决「业务已提交但事件未发出」的双写问题：事件与业务同事务落库。
3. Dispatcher 负责投递并记录投递状态；投递失败可重试。
4. Consumer 用 `processed_events(event_id)` 唯一约束实现幂等消费。
5. 业务更新与消费记录应在同一事务提交。
6. 「至少一次投递 + 幂等消费」= 最终一致；不要追求「恰好一次」。
7. 用户收到响应与事件被消费是不同阶段，不能混为一谈。

## 3. 项目真实实现映射

| 能力 | 位置 | 结论 |
|---|---|---|
| 业务提交 | `booking/service.py:392` | 已实现 |
| 提交后发布信号 | `booking/service.py:397-400` | 在事务外 |
| 通知总线 | `notify/bus.py:132-167` | Redis `PUBLISH notify:events`，失败降级本地 |
| 订阅分发 | `notify/bus.py:177-202` | 已实现 |
| 后台任务 | `job_queue` + `task/worker.py` | 已实现，用于副作用 |
| Outbox 表 | — | **未实现**（全仓无 `outbox`） |
| Dispatcher | — | **未实现** |
| Consumer / processed_events | — | **未实现**（全仓无 `processed_events`） |
| 现有测试 | `tests/unit/test_notify_bus.py` | 覆盖信号与降级，不覆盖可靠投递 |

## 4. 资料 vs 项目差异（重点）

| 资料设计 | 项目实际 |
|---|---|
| Outbox + Dispatcher + Consumer | 没有；只有 Pub/Sub 信号 |
| 事件必须可靠投递 | 允许丢信号，客户端重查 |
| processed_events 去重 | 没有；job_queue 用 `(tenant_id, idempotency_key)` 去重 |
| 跨存储最终一致 | 业务正确性不依赖 Redis 信号，因此暂时不需要 Outbox |

**必须能解释**：项目当前「只推信号、不推业务数据、客户端重查」是一种**有意的取舍**，不是实现遗漏；一旦要可靠触发积分/消息/对账，就必须引入 Outbox。

## 5. 四个阶段不可混淆

| 阶段 | 成功标志 | 失败后果 |
|---|---|---|
| 业务事务提交 | PG COMMIT | 业务未发生 |
| 事件投递 | Dispatcher 标记 sent | 下游延迟/丢失 |
| 事件消费 | processed_events 写入 | 重复消费或漏处理 |
| 用户收到响应 | HTTP/推送到达 | 用户未知，需重查 |

## 6. 三个异常场景

- **F12-01 PG 提交成功但事件未投递**：预约仍成功，只是刷新延迟。
- **F12-02 事件重复投递**：靠 `event_id` 唯一约束去重。
- **F12-03 消费成功但确认失败**：业务与消费记录同事务，整体回滚后重投。

## 7. 本轮实战任务（只做一个）

**任务**：实现最小 Outbox 原型（测试库建表）：
1. `enqueue_event` 与业务同事务。
2. `claim_events` 用 `SKIP LOCKED` 认领。
3. `dispatch_once` 投递并更新状态。
4. `consume_once` 先查 `processed_events`，同事务写业务 + 消费记录。

**先回答**：
1. 为什么 Outbox 必须与业务同事务，而通知信号不必？
2. `processed_events` 的唯一键应该是什么？
3. Dispatcher 重复投递时，Consumer 如何保证只生效一次？
4. Redis 已更新但 PG 消费记录失败，重投时会发生什么？

**骨架**：`05-coding-exercises.md` 练习 7。

## 7.1 已实现部分影子重建（Task B）

- **R12-1**：重写 `publish_change` 与 `start_listener` 的发布/订阅/降级逻辑。
- 验收：Redis 断开时业务不受影响；能解释「信号可丢、事件不可丢」的边界。

## 8. 验收标准

- [ ] 能画出 Outbox 投递时序图。
- [ ] 能解释四个阶段各自失败的影响。
- [ ] 4 个必测场景全部通过（同事务、重复投递、确认失败、Redis 重复更新）。
- [ ] 能说明项目现在为什么可以没有 Outbox。
- [ ] 能说出 Outbox 的代价（表膨胀、清理、延迟）。

## 9. 面试复述与追问

自述：预约成功后如何可靠通知下游，且不重复。

第一道追问：
> 业务事务提交后进程立刻崩溃，Outbox 事件还在表里。重启后你的 Dispatcher 如何保证它一定被投递？如果 Consumer 已经处理过但确认失败，重投会造成什么？你如何证明不会重复？

## 10. 归档

补：表结构、时序图、测试输出、未解决项。
