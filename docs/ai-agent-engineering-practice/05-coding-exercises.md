# 编码练习册（核心 30% 由你完成）

> 原则：我只给接口、约束、骨架与 TODO。**核心判断逻辑、事务边界、幂等处理、状态迁移、认领/接管、Outbox 处理、关键断言全部由你写。**
> 本轮不落任何业务代码；下面文件为确认后的实施计划。

## 通用约束

- 新测试放 `apps/api/tests/` 下，不改现有业务表结构。
- 原型模块优先独立目录（如 `apps/api/src/app/ai/reliability/`），不侵入现有 Service。
- 只允许复用现有能力：预约幂等走 `BookingService`，任务队列走 `JobQueueRepository`。
- 必须能解释每一行为什么这样写，否则不算完成。

---

## 练习 1（Day07）：并发抢最后名额 + 事务回滚

**文件（新建）**：`apps/api/tests/integration/test_booking_last_seat_concurrency.py`

**输入 / 输出**
- 输入：测试库中 `capacity=1` 的排期、两名学员（复用 `tests/membership_support.py`）。
- 输出：断言「成功笔数 / 失败笔数 / booked_count / 预约行数 / 扣次流水数」。

**骨架**

```python
async def test_two_students_compete_for_last_seat(env):
    factory, ids = env
    schedule_id = await create_schedule(factory, ids, capacity=1)

    results = await asyncio.gather(
        _book(factory, ids, schedule_id=schedule_id, student_id=ids["student_a"]),
        _book(factory, ids, schedule_id=schedule_id, student_id=ids["student_b"]),
        return_exceptions=True,
    )

    # TODO(你): 统计成功数、失败类型
    # TODO(你): 断言 booked_count、bookings 行数
    # TODO(你): 断言不存在「两个都成功」或「两个都失败但名额被占」
```

**你必须想清楚**
1. `SKIP LOCKED` 下第二个请求是等待还是快速失败？
2. 失败方是否可能拿到「已满」以外的错误？如何断言才稳定？
3. 如果两人用同一个 `Idempotency-Key`，结果会怎样（不该这样用，但要能解释）？

**验收**：并发跑 20 次不出现超卖；能口述行锁与条件更新的差异。

---

## 练习 2（Day07）：事务中途失败回滚

**文件（新建）**：`apps/api/tests/integration/test_booking_rollback_on_deduct_failure.py`

**骨架**

```python
async def test_booking_rolls_back_when_deduct_fails(env, monkeypatch):
    # TODO(你): monkeypatch membership_card_service.deduct_credit 抛异常
    # TODO(你): 调用 BookingService.create_booking
    # TODO(你): 断言 bookings / idempotency_keys / booked_count / 扣次流水 全部无残留
```

**验收**：能解释为什么 `rollback` 能同时撤销预约与名额；能指出代码中 rollback 的位置。

---

## 练习 3（Day08）：Tool 执行记录原型

**目标**：让「一次工具调用」可追溯、可判断重复执行。

**新建**
- `apps/api/src/app/ai/reliability/tool_execution.py`（原型，不接入生产路由）
- `apps/api/tests/unit/test_tool_execution_record.py`

**接口骨架（你补实现）**

```python
class ToolExecutionStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"

async def start_execution(db, *, task_key: str, tool_name: str, idempotency_key: str) -> int:
    """创建一次执行记录，返回 execution_id。TODO(你)"""

async def finish_execution(db, *, execution_id: int, status: ToolExecutionStatus,
                           result: dict | None, error: str | None) -> None:
    """写回终态。TODO(你)"""

async def find_replay(db, *, idempotency_key: str) -> dict | None:
    """已成功则返回可重放结果。TODO(你)"""
```

**约束**
- `idempotency_key` 必须唯一（思考：唯一索引加在哪几个列上）。
- 状态迁移只允许：PENDING→RUNNING→(SUCCEEDED|FAILED|TIMEOUT|UNKNOWN)。
- 不允许在「SUCCEEDED」之后被覆盖为 FAILED。

**验收**：能用一个测试证明「重复调用同一 key 只产生一条成功记录并返回原结果」。

---

## 练习 4（Day09）：Agent Task 状态机

**文件（新建）**：`apps/api/src/app/ai/reliability/task_state.py` + 单测

**骨架**

```python
ALLOWED: dict[str, set[str]] = {
    # TODO(你): 填全 PENDING/RUNNING/SUCCEEDED/FAILED/RETRY_WAIT/RECOVERING 的迁移表
}

def can_transition(src: str, dst: str) -> bool:
    """TODO(你)"""

def next_action(task: dict, *, lease_expired: bool, idempotency_record: dict | None) -> str:
    """恢复决策：返回 'wait' | 'takeover' | 'replay' | 'retry' | 'manual'。
    TODO(你): 按 03-task-state-machine.md 的决策图实现。
    """
```

**必测用例**
1. SUCCEEDED 不能再转 RUNNING。
2. RUNNING + 租约未过期 → `wait`。
3. 租约过期 + 幂等 SUCCESS + booking_id → `replay`。
4. 租约过期 + 幂等不存在 + 可确认未执行 → `retry`。
5. 租约过期 + 结果不明 → `manual`。

**验收**：能解释「为什么 booking_id 为空不能直接重试」。

---

## 练习 5（Day10）：异常分类与退避

**文件（新建）**：`apps/api/src/app/ai/reliability/retry_policy.py` + 单测

**骨架**

```python
RETRYABLE = (...)      # TODO(你): 网络超时、连接错误、429、部分 5xx
NON_RETRYABLE = (...)  # TODO(你): 名额已满、权限不足、参数错误、409 幂等冲突

def classify(exc: BaseException) -> str:
    """返回 'retryable' | 'non_retryable' | 'unknown'。TODO(你)"""

def next_delay(attempt: int, *, base: float = 1.0, cap: float = 30.0) -> float:
    """指数退避 + 抖动。TODO(你)"""

def should_retry(*, exc, attempt: int, max_attempts: int,
                 elapsed: float, deadline: float, is_write: bool,
                 idempotent: bool) -> bool:
    """TODO(你): 写操作必须 idempotent 才允许重试。"""
```

**验收**：HTTP 200 但业务 FAILED 不重试；写操作无幂等键不重试；超预算不重试。

---

## 练习 6（Day11）：双 Worker 认领与旧 Worker 写入

**文件（新建）**：`apps/api/tests/integration/test_worker_claim_and_stale_write.py`

**骨架**

```python
async def test_two_workers_claim_same_job_only_once(sf):
    # TODO(你): 入队 1 条 pending 任务
    # TODO(你): 两个 Worker 并发 claim（不同 worker_id）
    # TODO(你): 断言只有一方拿到，且 locked_by 只属于一方

async def test_stale_worker_can_overwrite_after_lease_expiry(sf):
    # TODO(你): 模拟 lease 过期后 B 接管
    # TODO(你): A 用旧身份 mark_done
    # TODO(你): 记录当前实现是否允许（预期：允许 → 风险证据）
```

**验收**：能讲清「租约过期 ≠ 旧 Worker 死亡」，并给出 Fencing Token 的落点。

---

## 练习 7（Day12）：最小 Outbox + Consumer

**文件（新建）**：`apps/api/src/app/ai/reliability/outbox.py` + 集成测试
（表在测试库用 SQL 创建，不改 alembic 正式迁移）

**骨架**

```python
async def enqueue_event(db, *, event_id: str, event_type: str, payload: dict) -> None:
    """与业务同事务写 outbox。TODO(你)"""

async def claim_events(db, *, worker_id: str, batch: int, lease_seconds: int) -> list[dict]:
    """SKIP LOCKED 认领待投递事件。TODO(你)"""

async def dispatch_once(...) -> int:
    """投递并更新状态。TODO(你)"""

async def consume_once(db, event: dict) -> None:
    """先查 processed_events；同事务写业务更新 + processed_events。TODO(你)"""
```

**必测**
1. 业务与 outbox 同事务：业务失败则事件不存在。
2. 同一 event_id 投递两次，只产生一次副作用。
3. Consumer 业务更新成功、processed_events 写入失败 → 整体回滚。
4. Redis 更新成功但 PG 消费记录失败 → 事件重投时 Redis 更新可安全重复。

**验收**：能口述「业务提交 / 事件投递 / 事件消费 / 用户响应」四阶段差异。

---

---

# B. 已实现能力的影子重建（30% 重写）

> 目标：把「项目已经实现」的能力也变成你的能力。  
> 方式：在 `apps/api/tests/rebuild/` 重写核心逻辑，用差分测试与真实实现对比，**不改生产代码**。

## B0. 三条铁律

1. 影子模块只能被测试导入，禁止接入 router/service 生产链路。
2. 先有行为契约测试（我写、你审查），再写你的实现。
3. 只比较可观察结果：返回码、`booking_id` 是否存在、`booked_count`、流水条数、Service 调用次数。

## B1. 统一骨架（每个 R 单元复用）

```python
# apps/api/tests/rebuild/booking_core.py
from dataclasses import dataclass

@dataclass
class Outcome:
    ok: bool
    code: int
    booking_id: int | None = None
    reason: str | None = None

async def create_booking_core(
    db,
    *,
    student_id: int,
    data,                      # BookingCreate DTO
    idempotency_key: str | None,
    deps,                      # 注入 repo / schedule_repo / membership_service
) -> Outcome:
    # TODO(你): 按真实业务顺序实现，禁止 import 现有 BookingService.create_booking*
    raise NotImplementedError
```

差分 harness（我提供）：

```python
async def diff_run(case, real_fn, shadow_fn, probe):
    """在两组等价数据上分别执行，比较 Outcome 与 probe 采集的 DB 终态。"""
    real = await real_fn(case)
    shadow = await shadow_fn(case)
    assert (real.code, real.ok) == (shadow.code, shadow.ok)
    assert probe(real) == probe(shadow)
```

## B2. 九个重建单元

### R07-1 预约创建编排（Day07）
- **现有**：`BookingService.create_booking_with_outcome`（`service.py:135-400`）。
- **你写**：幂等预检 → 业务校验 → 学员锁 → 锁后重查 → 占名额 → 建预约 → 扣次 → 写幂等 → 提交/回滚的**顺序与分支**。
- **我给**：6 个行为用例（新预约/重放/异参 409/满员/扣次失败/并发重复）、fixture、差分 harness。
- **验收**：6 个用例的返回码与 DB 终态全部等价。
- **先答**：为什么锁后必须再查一次幂等？扣次失败时哪几张表必须回滚？

### R07-2 名额原子占位（Day07）
- **现有**：`ScheduleRepository.increment_booked_count`（`schedule/repository.py:216-242`）。
- **你写**：锁模式、容量条件、未命中时的返回语义。
- **我给**：无竞争、行锁竞争、容量边界三组测试 + 20 次并发 harness。
- **验收**：不超卖，且行为与现实现一致（包括「被锁即失败」）。
- **先答**：`SKIP LOCKED` 与普通 `FOR UPDATE` 的取舍分别是什么？

### R07-3 幂等仓储与冲突（Day07）
- **现有**：`IdempotencyKeyRepository` + 重放逻辑（`service.py:1535-1590`）。
- **你写**：同 key 同参重放、同 key 异参 409、并发 INSERT 冲突后的回读与重放。
- **我给**：并发插入测试、唯一冲突注入、事务可见性检查清单。
- **验收**：三种冲突分支都正确，且不会产生第二笔预约。
- **先答**：为什么冲突后要 rollback 再重放，而不是继续用当前事务？

### R08-1 工具四关校验（Day08）
- **现有**：`_gate` / `_authorize` / `execute_tool`（`mcp_server.py:397-451, 946`）。
- **你写**：四关顺序、拒绝分支、哪些身份只能来自可信上下文。
- **我给**：伪造 user_id/tenant_id、跨租户、非法入参的测试矩阵；Service mock。
- **验收**：所有越权用例被拒，且 Service 调用次数为 0。
- **先答**：为什么租户校验不能只依赖 ContextVar 自动注入？

### R08-2 AgentLoop 预算与重试（Day08）
- **现有**：`AgentLoop.run` / `_should_retry`（`loop.py:97, 227`）。
- **你写**：循环终止条件、预算扣减、只读重试、写操作不重试、fallback 文案。
- **我给**：假 LLM/假工具、超时、超预算、超轮次测试。
- **验收**：不超 4 轮 / 5 次调用 / 15s 预算；写工具不自动重试。
- **先答**：预算耗尽与工具失败，对用户应该表现为同一种错误吗？

### R08-3 Redis Session（Day08）
- **现有**：`SessionManager`（`session.py:18-155`）。
- **你写**：key 隔离、TTL、锁获取/释放、Redis 异常降级。
- **我给**：跨用户 session 隔离、TTL、Redis 断开 mock、并发会话测试。
- **验收**：用户 A 读不到 B 的历史；Redis 故障不阻断主流程。
- **先答**：会话丢失与业务结果丢失，恢复策略为什么不同？

### R09-1 认领与 Worker 回写（Day09/11）
- **现有**：`claim_for_update_skip_locked`（`repository.py:183-205`）+ `_execute_one`（`worker.py:187-235`）。
- **你写**：可认领条件、认领 SQL、attempts/dead 判定、成功/失败终态回写。
- **我给**：双 Worker 并发 harness、租约过期 fixture、未知任务类型用例。
- **验收**：互斥认领、租约接管、重试到 dead 全部等价。
- **先答**：为什么 `mark_failed` 不改 `run_at` 会造成问题？

### R10-1 取消与回补（Day10）
- **现有**：`cancel_booking` + 回补逻辑（`service.py:415-534`）。
- **你写**：取消状态校验、名额回补、扣次回补、幂等键、事务边界。
- **我给**：重复取消、并发取消、回补失败注入、名额为 0 边界。
- **验收**：不重复回补、名额不为负、失败整体回滚。
- **先答**：重复取消是「幂等成功」还是「业务失败」？依据是什么？

### R12-1 通知总线（Day12）
- **现有**：`publish_change` / `start_listener`（`notify/bus.py:132-202`）。
- **你写**：发布失败降级、订阅分发、能说明「信号 vs 事件」的边界。
- **我给**：Redis 断开 mock、订阅端接收测试、消息丢失实验。
- **验收**：Redis 故障不影响业务；能解释为什么项目现在不需要 Outbox。
- **先答**：消息丢了为什么业务仍然正确？什么情况下这个结论会失效？

## B3. 重建验收（比普通练习更严）

1. 差分测试全部等价。
2. 随机参数变体跑 50 组不出现差异。
3. 闭卷重写一次（24 小时后）仍能通过。
4. 能口述：为什么是这个顺序、异常时回滚哪些表、与现实现的差异。

## 完成判定（每个练习都适用）

- [ ] 代码是你自己写的，能逐行解释。
- [ ] 测试真实执行并贴出输出。
- [ ] 覆盖至少 1 个异常场景。
- [ ] 能指出对应业务代码位置。
- [ ] 能说出方案的 1 个优点与 1 个缺点。
