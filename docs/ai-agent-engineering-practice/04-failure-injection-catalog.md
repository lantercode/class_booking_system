# 异常注入目录（18 个场景）

## 0. 安全红线

1. 只在**独立测试库 / 独立 Redis DB** 注入，禁止指向开发共享库或生产。
2. 优先单元测试 + `monkeypatch` / 假 Session / 故障函数；少用真实杀进程。
3. 每个场景先写「影响范围 + 恢复方式」，再注入。
4. 注入后必须清理测试数据，并跑一次回归（至少 `test_booking_idempotency.py` + `test_task_queue.py`）。
5. 不修改真实业务数据；需要造数时用 `tests/membership_support.py` 的 helper。
6. 任何 PASS 必须有真实执行输出；未执行只能记「未验证」。

## 1. Day07：并发、事务、幂等

| ID | 场景 | 注入方式 | 预期现象 | 观察点 / 代码 | 恢复与回归 |
|---|---|---|---|---|---|
| F07-01 | 两个学员抢最后 1 个名额 | 测试库建 `capacity=1` 排期；两个协程各自独立 Session 同时 `create_booking` | 只有 1 笔成功；`booked_count=1`；另一个收到业务失败 | `schedule/repository.py:216-242`；`bookings` 行数；`booked_count` | 清理预约/排期；重跑并发用例 |
| F07-02 | 同一请求重复发送（同 key） | 同 `Idempotency-Key` 连续两次调用 | 第二次返回同一 `booking_id`，HTTP 200；名额只 +1；扣次只 1 次 | `service.py:158-177, 363-390`；`idempotency_keys` 行数 | 删幂等键与预约 |
| F07-03 | 事务中途失败（扣次异常） | monkeypatch `membership_card_service.deduct_credit` 抛异常 | 预约回滚、名额回滚、幂等记录不存在 | `service.py:312-358` 的 rollback | 恢复 mock；断言三张表都无残留 |

补充场景（任选）：
- F07-04 同 key 不同参数 → 期望 409，不产生第二笔。
- F07-05 数据库连接在 `flush` 后断开 → 事务未提交，整体回滚。

## 2. Day08：工具调用可靠性

| ID | 场景 | 注入方式 | 预期现象 | 观察点 / 代码 | 恢复与回归 |
|---|---|---|---|---|---|
| F08-01 | Agent 重复调用同一工具 | 假 LLM 返回两次相同 `create_booking` tool_call | 第二次应命中业务幂等/确认机制，不产生第二笔预约 | `ai/agent/loop.py` 轮次控制；`booking` 幂等 | 清理预约；检查工具调用次数 |
| F08-02 | 工具已成功但结果丢失 | mock 工具执行成功后在返回前抛 `TimeoutError` | 当前项目**无法自动恢复**（无 tool_execution 记录）；应暴露缺口 | `ai/agent/loop.py:227-240` 重试判定 | 记录为「未实现」证据，不伪造能力 |
| F08-03 | Session 与执行记录不一致 | 删除 Redis `ai:state` 后继续对话 | 对话可继续但丢失中间状态；不应影响已提交预约 | `ai/agent/session.py:119-147` | 重开会话；查 PG 预约仍在 |

## 3. Day09：任务状态机与恢复

| ID | 场景 | 注入方式 | 预期现象 | 观察点 / 代码 | 恢复与回归 |
|---|---|---|---|---|---|
| F09-01 | Worker 在 RUNNING 中退出 | 在 handler 内 `os._exit`（仅子进程实验）或直接不提交并关闭 Session | 任务停留在 `running`；租约到期后可被重新 claim | `task/repository.py:157` | 调小 lease；验证接管 |
| F09-02 | 状态写回失败 | monkeypatch `mark_done` 抛异常 | 任务仍为 running；下一轮可能重复执行 | `worker.py:209-215` | 检查 handler 是否幂等 |
| F09-03 | 恢复时重复执行已完成业务 | 先手工把 job 置为 running 且 lease 过期，业务已成功 | 现有队列会再次执行 handler；若 handler 非幂等则重复副作用 | `HANDLERS`（`task/service.py:482`） | 断言 handler 幂等键生效 |

## 4. Day10：超时、重试、异常分类

| ID | 场景 | 注入方式 | 预期现象 | 观察点 / 代码 | 恢复与回归 |
|---|---|---|---|---|---|
| F10-01 | Tool 超时但业务已成功 | mock 工具内部先写库再 `sleep` 超过 timeout | 调用方看到超时；业务实际成功；重试必须查幂等 | `ai/agent/loop.py:106-132`；booking 幂等 | 用同 key 重试，断言返回原 booking |
| F10-02 | Redis 短暂不可用 | 用不可达 Redis 客户端构造 `SessionManager` | 会话读写降级为空，不阻断业务 | `session.py:64-70, 97-98` | 恢复客户端；重跑 |
| F10-03 | 多次重试仍失败 | handler 固定抛异常，`max_attempts=3` | 任务 `failed` 多次后 `dead`；**当前无退避**，重试间隔很短 | `worker.py:216-235`；`repository.py:225-264` | 观察 attempts、run_at |

## 5. Day11：多 Worker 认领与接管

| ID | 场景 | 注入方式 | 预期现象 | 观察点 / 代码 | 恢复与回归 |
|---|---|---|---|---|---|
| F11-01 | 两个 Worker 同时认领同一任务 | 两个 Worker 实例并发 `claim_for_update_skip_locked` | 只一个拿到；另一个拿到空/其他任务 | `task/repository.py:183-205`；`test_task_queue.py:228-309` | 清理 job_queue |
| F11-02 | Worker 执行过长导致租约过期 | handler `sleep` 超过 lease | 任务被另一 Worker 重新 claim，出现并发执行 | `repository.py:157` | 调小 lease；记录重复执行证据 |
| F11-03 | 旧 Worker 恢复后写入 | 人为在上一个 lease 过期后调用旧 worker 的 `mark_done` | **当前会写成功**（无 lease_version/fencing 校验） | `repository.py:211-223` | 记录为风险；设计 fencing 方案 |

## 6. Day12：跨存储与最终一致

| ID | 场景 | 注入方式 | 预期现象 | 观察点 / 代码 | 恢复与回归 |
|---|---|---|---|---|---|
| F12-01 | PG 提交成功但事件未投递 | 在 `publish_change` 前抛异常（模拟进程崩溃） | 预约仍成功；只是客户端未收到刷新信号 | `booking/service.py:392-400`；`notify/bus.py:132-167` | 客户端重查可见预约 |
| F12-02 | 事件重复投递 | 手工重复调用 Consumer（目标原型） | 靠 `processed_events.event_id` 唯一约束去重 | **未实现**，需你实现 | 断言只产生一次副作用 |
| F12-03 | Consumer 处理成功但确认失败 | 在写 processed_events 时抛异常（同一 PG 事务） | 事务整体回滚，事件重投后重新处理 | **未实现** | 断言业务与消费记录同事务 |

## 7. 第一批建议执行顺序

1. **F07-01**（抢最后名额）——验证你对行锁/快失败的理解。
2. **F07-02**（同 key 重放）——验证幂等链路。
3. **F07-03**（扣次失败回滚）——验证事务边界。
4. **F11-01**（双 Worker 认领）——直接复用现有测试思路。
5. **F10-03**（重试到 dead）——观察无退避的真实行为。

每个场景记录：命令、输出摘要、断言、结论（PASS/FAIL/未实现）、发现的问题。

## 8. 异常场景与资料知识点对照

| 场景 | Day07 | Day08 | Day09 | Day10 | Day11 | Day12 |
|---|---|---|---|---|---|---|
| 超时不等于失败 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 幂等键复用 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| Task/Tool/Booking 分层 | | ✅ | ✅ | ✅ | ✅ | ✅ |
| 租约与接管 | | | ✅ | | ✅ | |
| Outbox/消费去重 | | | | | | ✅ |
