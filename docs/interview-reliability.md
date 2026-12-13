# AI Agent 可靠性 + 分布式并发控制面试题汇总

> Day08 ~ Day12 训练整理，共 20 题，每题配标准答案 + 项目代码锚点。

---

## 目录

- [Day08 · 幂等与四关校验](#day08--幂等与四关校验)
- [Day09 · 任务状态机与 Worker 恢复](#day09--任务状态机与-worker-恢复)
- [Day10 · 重试退避与取消预约](#day10--重试退避与取消预约)
- [Day11 · Worker 并发控制与 Fencing Token](#day11--worker-并发控制与-fencing-token)
- [Day12 · Outbox 与最终一致性](#day12--outbox-与最终一致性)

---

## Day08 · 幂等与四关校验

### Q1. 幂等键应该由谁生成、存在哪里？

**标准答案**：
- 由**客户端**在发起写请求时生成（UUID 或 `user_id + 业务操作 + 时间戳`），通过 `Idempotency-Key` 请求头传入。不能由服务端生成——每次重试生成新 key 就失去了去重意义。
- 存储：幂等记录表 `idempotency_keys`（存 key、scope、status、booking_id）+ 工具执行记录表 `ai_tool_execution_record`（存 `(task_key, idempotency_key)` 唯一约束）。
- **必须与业务写入同事务存储**——否则会出现"业务成功但幂等记录没写"的裂缝。

**项目代码**：
- [booking/models.py:147-181](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/booking/models.py#L147-L181) —— `IdempotencyKey` 表定义，唯一索引 `uq_idempotency_keys_tenant_scope_key`
- [booking/service.py](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/booking/service.py) —— `_lookup_idempotent_replay` 先查幂等记录命中直接返回

---

### Q2. 幂等表唯一索引应该建在哪几列？为什么不是 execution_id？

**标准答案**：
- 建在 **`(tenant_id, scope, key)`** 三列上。
  - `tenant_id`：多租户隔离，不同租户的相同 key 不能互相冲突
  - `scope`：操作类型隔离（`booking.create` 和 `card.deduct` 用不同 scope）
  - `key`：客户端传入的幂等键本身
- **不建在 execution_id（或自增主键）上**——它标识的是"这一次执行"，每次重试都是新 id，唯一索引永远不会触发。防重的目标是"**同一业务操作**"，不是"同一次执行"。

**项目代码**：
- [booking/models.py:170-178](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/booking/models.py#L170-L178) —— `Index("uq_idempotency_keys_tenant_scope_key", "tenant_id", "scope", "key", unique=True)`
- [harness/models.py:26-43](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/harness/models.py#L26-L43) —— 真实 `ToolExecution.execution_id` 是 UUID，`unique=True`，但只做跨日志关联，不做防重

---

### Q3. 状态从 SUCCEEDED 是否允许回退到 FAILED？

**标准答案**：**绝对不允许**。

场景：客户端调用工具超时，但服务端实际已成功（SUCCEEDED），客户端没收到响应 → 如果允许 SUCCEEDED 回退 FAILED → 重试被误判为失败 → 再次执行 → 重复扣次。

SUCCEEDED 是终态，一旦写入就意味着"业务已发生"。这和支付系统"支付成功不可回退"是同一道理。

**项目代码**：
- [ai/reliability/tool_execution.py:128-143](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/reliability/tool_execution.py#L128-L143) —— `finish_execution` 校验终态不可迁移

---

### Q4. 自述：Agent 如何安全地执行一次预约写操作

**标准答案**（六步）：
1. **身份注入**：`get_current_user` 从 JWT 解析 user_id/tenant_id 写入 ContextVar。模型/前端传的任何身份参数都不被信任。
2. **四关校验**：`_gate` 依次做认证（ContextVar 存在且有效）→ 授权（角色匹配）→ 租户隔离（ContextVar tenant_id 匹配）→ 入参校验（Pydantic schema）。顺序不可调换。
3. **写工具不直接执行**：AgentLoop 里写工具只产出 `proposed_action`，等用户前端确认。确认时生成 `action_token`（绑定 user_id + tenant_id + payload 哈希，5 分钟过期）。
4. **Service 层执行**：BookingService.create_booking_with_outcome，内部查幂等记录、校验卡余额、扣次、创建预约——全部同一个事务。
5. **幂等兜底**：Service 层 `_lookup_idempotent_replay` 先查幂等记录，有 SUCCESS 就直接重放结果。
6. **DB 唯一约束**：幂等键和业务数据在同一事务提交，唯一索引保证并发也不会产生两条记录。

**项目代码**：
- [mcp_server.py:413-451](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/mcp_server.py#L413-L451) —— `_gate` 四关校验
- [agent/loop.py:171-185](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/agent/loop.py#L171-L185) —— 写工具只产出 proposed_action，不执行
- [agent/loop.py:227-232](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/agent/loop.py#L227-L232) —— `_should_retry` 判断只读工具 + 系统错误可重试一次

---

### Q5. 追问：Tool 超时后模型决定再调一次 create_booking，有哪几道防重机制？

**标准答案**（四层防线）：

| 层 | 机制 | 缺失后果 |
|---|---|---|
| Tool 层 | 写工具不在对话轮执行，action_token 绑定身份防篡改 | 模型可直接触发写操作，无需用户确认 |
| Service 层-幂等 | `_lookup_idempotent_replay` 命中直接返回 booking_id | 超时重试会重复执行扣次 |
| Service 层-事务 | 业务写入 + 幂等记录同事务 | 出现"业务成功但幂等记录没写"的裂缝 |
| DB 层 | 唯一索引 + FOR UPDATE 行锁 | 并发场景下两个请求同时通过幂等检查 |

**面试话术**：最薄弱的是第二层——如果只有 DB 唯一约束而没有 Service 层幂等重放，第二次请求会被唯一索引挡住抛异常，但用户看到 500 而不是"预约成功"。

---

## Day09 · 任务状态机与 Worker 恢复

### Q6. RUNNING + 租约未过期为什么不能直接接管？

**标准答案**：因为**另一个 Worker 可能正在正常执行**。

RUNNING + 租约未过期 = 有人持有有效所有权。租约的意义就是"在这段时间内我独占这条任务"。如果没到期就抢：
- 两个 Worker 同时跑同一个任务 → 重复扣次/重复发通知
- 破坏租约机制的核心假设：租约未到期 = 持有者还活着

只有租约过期了（`locked_at + lease <= now()`），才能**推断**原持有者可能死了——注意是推断，不是确定。Worker 可能只是 GC 停顿了 31 秒，但从 DB 视角已过期，接管是可接受的风险。

**项目代码**：
- [modules/task/repository.py:148-170](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/task/repository.py#L148-L170) —— `_CLAIM_SQL` 的 WHERE 条件，第三条 `running AND locked_at + lease <= now()`

---

### Q7. 幂等记录显示 SUCCESS 但 booking_id 为空怎么办？

**标准答案**：**转人工（manual）**。

SUCCESS 状态说明业务方法"声称"成功了，但 booking_id 为空意味着结果不完整。可能场景：
- Service 在"创建预约"和"写幂等记录"之间崩溃（但同事务应该不会）
- 历史数据异常（手改 DB）

这种情况：不能 replay（没有有效 booking_id 可返回），不能 retry（业务可能已执行过，重试会再扣一次），只能 manual。

---

### Q8. 状态迁移函数应该抛异常还是返回 False？

**标准答案**：
- **查询/判断函数**（如 `can_transition`）→ 返回 False。调用方只是"问一下能不能迁移"，不迁移是正常分支。
- **执行写操作函数**（如 `mark_done`）→ 抛异常。非法迁移说明有 bug 或竞态，必须让调用方知道失败。
- 当前项目 `mark_done/mark_failed/mark_dead` **都没有终态校验**——DONE 任务可被再次 mark_done，是已知缺陷。

**项目代码**：
- [ai/reliability/task_state.py](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/reliability/task_state.py) —— 状态机迁移表 + 决策矩阵

---

### Q9. 自述：Agent 执行预约任务进程崩溃，重启后如何恢复

**标准答案**（三层恢复）：
1. **对话 Session**：Runtime 把对话历史和 LLM 中间状态存在 Redis（`ai:session:{user_id}:{session_id}`），TTL 3600s。重启后同一 session_id 可恢复上下文。但 Redis 故障时静默降级返回空列表——AI "失忆"无感知。
2. **正在执行的 Tool**：`tool_executions` 表记录 RUNNING 的执行。下一个 tick 的 claim SQL 命中 RUNNING + 租约过期 → 新 Worker 接管。**但当前项目没有步骤级恢复**——接管后只能整任务重跑，靠 Service 层幂等挡住重复。
3. **业务结果**：Service 的幂等记录和业务数据在同一事务。崩溃在事务提交前 → 业务和幂等记录一起回滚。崩溃在提交后 → 幂等记录有 SUCCESS，下次重试走 `_lookup_idempotent_replay` 直接重放结果。

**项目代码**：
- [ai/session.py](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/session.py) —— SessionManager（Redis 存储，故障静默降级）
- [modules/task/repository.py:148-205](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/task/repository.py#L148-L205) —— Worker claim + 租约接管

---

## Day10 · 重试退避与取消预约

### Q10. asyncio.TimeoutError 能否直接判定业务失败？

**标准答案**：**不能**。超时的语义是"调用方不再等待"，不是"业务执行失败"。

可能情况：
- ✅ 业务真的没执行（超时发生在请求发出前）
- ❌ 业务已经执行完了但响应回不来（网络抖动/客户端断开）
- ❌ 业务执行中还没提交也没回滚（悬态）

**真实 loop.py 做法**：只读工具系统错误才重试一次；**写工具绝不自动重试**——没有幂等保护，重试风险太大。必须查业务事实/幂等记录确认后再决定。

**项目代码**：
- [agent/loop.py:227-232](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/agent/loop.py#L227-L232) —— `_should_retry` 只允许只读工具 + 白名单异常

---

### Q11. 重试写操作时幂等键应该重新生成还是复用？

**标准答案**：**复用**，不能重新生成。

幂等键标识的是"同一次业务操作"，不是"同一次请求"。超时重试是同一次操作的重复请求，必须用同一个 key。

```
第一次：Idempotency-Key: abc123 → 执行成功 → 幂等记录写 abc123=SUCCESS
重试：Idempotency-Key: abc123 → 幂等记录命中 → 重放结果 ✅

如果重新生成 key：
第一次：abc123 → 执行成功
重试：xyz789 → 幂等记录查不到 → 再次执行 → 重复扣次 ❌
```

---

### Q12. 为什么要加抖动？

**标准答案**：**防惊群效应**。

指数退避不加抖动 → 所有客户端重试时间点整齐（1s, 2s, 4s, 8s）→ 数据库/下游刚恢复就被重试风暴压垮。

加抖动后（`min(cap, base * 2^attempt) + random(0, base)`）→ 重试时间分散 → 不会同时涌入。

**项目现状**：Worker 失败任务下一 tick 立即 claim，没有指数退避——所有 Worker 同时重试会惊群。是已知缺口。

---

### Q13. 自述：取消预约的完整流程

**标准答案**（六步，真实实现 [booking/service.py:471-548](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/booking/service.py#L471-L548)）：
1. **FOR UPDATE 锁行**：`SELECT ... FOR UPDATE` 锁定 booking，其他并发取消会被阻塞
2. **锁后重检 status**：等待锁期间另一并发取消可能已完成 → 检查是否已是 CANCELLED/CHECKED_IN/COMPLETED
3. **标 CANCELLED**：更新状态
4. **名额回补**：`schedule_repo.decrement_booked_count`（booked_count - 1）
5. **扣次回补**：如果有 membership_card_id → `restore_credit`，带幂等键 `f"booking_{id}_restore"` 防重复回补
6. **同事务 COMMIT**：任何一步失败整体回滚

**并发安全关键**：两个 `shadow_do_cancel` 并发进入，第一个拿锁执行完 COMMIT，第二个才拿到锁——锁后重检发现已 CANCELLED → 抛 BusinessException。

---

## Day11 · Worker 并发控制与 Fencing Token

### Q14. `SKIP LOCKED` 与普通 `FOR UPDATE` 在认领场景的差别

**标准答案**：

| | `FOR UPDATE`（不用 SKIP LOCKED） | `FOR UPDATE SKIP LOCKED` |
|---|---|---|
| 有行被锁时 | Worker B **阻塞等待** A 释放锁 | Worker B **跳过**被锁行，找下一条 |
| 并发认领 | N 个 Worker 串行抢锁，吞吐=1 | N 个 Worker 并行认领不同行，吞吐=N |
| 项目选择 | — | ✅ 用 SKIP LOCKED |

**项目代码**：
- [modules/task/repository.py:156-163](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/task/repository.py#L156-L163) —— `FOR UPDATE SKIP LOCKED`

---

### Q15. 为什么"租约过期"不等于"可以安全重跑"？

**标准答案**：租约过期有三种可能：

| 场景 | 租约过期？ | 可以重跑？ |
|------|----------|----------|
| ✅ Worker 真死了 | 是 | 可以 |
| ❌ Worker GC 停顿 31s，还活着 | 是 | 不可以——醒来还会写回 |
| ❌ Worker 执行慢，租约到期但还在跑 | 是 | 不可以——重复执行会重复扣次 |

租约过期只能**推断**原持有者可能死了，不是**确认**。正确做法：租约过期后先查业务事实/幂等记录，确认没执行过再跑。项目目前没做这层——靠 Service 层幂等兜底。

---

### Q16. Fencing Token 应该加在哪张表、哪个写入条件上？

**标准答案**：

**加在 `job_queue` 表的 `mark_done` / `mark_failed` / `mark_dead` 三个更新的 WHERE 条件上**。

```sql
-- 当前（危险）
UPDATE job_queue SET status='done' WHERE id = :job_id

-- 加 Fencing Token 后
UPDATE job_queue SET status='done' WHERE id = :job_id AND locked_by = :worker_id
```

**为什么**：
- `locked_by` 字段就是现成的 fencing token——claim 时写入持有者，接管时会被新 Worker 覆盖
- 旧 Worker A 用 `locked_by='A'` 匹配，但行里已变成 `'B'` → 影响 0 行 → A 的写入静默失败
- **不需要单独加 `lease_version` 列**——`locked_by` 已足够

**项目代码**：
- [modules/task/repository.py:211-223](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/task/repository.py#L211-L223) —— `mark_done` 当前 WHERE 只有 `id = job_id`，没校验 `locked_by`（缺陷）

---

### Q17. 自述：多个 Worker 同时消费任务，如何保证不重复、不丢、可恢复

**标准答案**：
- **不重复认领**：claim 用 `FOR UPDATE SKIP LOCKED` + CTE 同事务。抢到就 SET locked_by/locked_at + status=running，抢不到跳过。
- **不重复执行**：claim 后租约（默认 30s）保护。租约过期前其他 Worker 无法 claim。**但有缺口**——旧 Worker 恢复后 mark_done 能覆盖新 Worker 结果（没 Fencing Token）。
- **不丢任务**：claim 时 SET running 不是 deleted。Worker crash 后租约过期可被接管；failed 状态下一 tick 自动 claim 重试。
- **可恢复**：三层恢复——租约接管、failed 自动重试、dead 需人工介入。

**项目现状**：没有 Heartbeat 续租（长任务超 30s 租约被误接管）；没有 Fencing Token（旧 Worker 覆盖）；失败重试无指数退避（惊群风险）。

---

### Q18. 追问：任务执行通常 2s，租约 30s。DB 慢查询执行了 45s，第 30s 到 45s 发生了什么？

**标准答案（时间线）**：
```
t=0s : Worker A claim → locked_by='A', locked_at=t0, lease=30s
t=30s: A 的租约过期（locked_at + 30s = t30）
t=31s: Worker B claim → WHERE status='running' AND locked_at+lease <= now() 命中
       → B claim 成功 → locked_by='B', locked_at=t31
t=31~45s: A 和 B 在并发执行同一个任务！
t=45s: A 执行完 → mark_done(job_id) WHERE id=:job_id → 成功（没校验 locked_by）
       B 还在跑
```

**问题根因**：租约过期 ≠ Worker 已死。A 只是执行慢。

**修改设计（推荐组合）**：
1. ✅ **加 Heartbeat 续租**：Worker 每 5s 调 `UPDATE job_queue SET locked_at=now() WHERE id=? AND locked_by=me`
2. ✅ **加 Fencing Token**：mark_done/mark_failed WHERE 加 `AND locked_by=:worker_id`

Heartbeat 防止长任务被误接管，Fencing Token 在真接管了时挡住旧 Worker 写入。两者互补。

---

## Day12 · Outbox 与最终一致性

### Q19. 为什么 Outbox 必须与业务同事务，而通知信号不必？

**标准答案**：

| | Outbox 事件 | Redis 通知信号 |
|---|---|---|
| 目的 | 可靠触发下游副作用（积分/短信/对账） | 实时刷新 UI（"有新预约了"） |
| 丢了会怎样 | 业务正确性受损 | 用户刷新就看到了 |
| 业务正确性依赖 | **是** | 否 |
| 项目选择 | **没做 Outbox**（有意取舍） | **只推信号，允许丢** |

**项目当前取舍**：Redis Pub/Sub 信号只是"通知"不是"保证"。下游丢了信号没关系，客户端重查 PG。业务正确性完全不依赖信号——PG 是唯一事实源。

**什么时候必须加 Outbox**：信号承载的副作用不能丢，且"客户端重查"无法恢复时。

---

### Q20. Dispatcher 重复投递时 Consumer 如何保证只生效一次？

**标准答案**（同事务双写）：
```python
# consume_once 核心逻辑
existing = SELECT * FROM processed_events WHERE event_id = :event_id
if existing:
    return  # 幂等拦截，跳过

# 不存在才执行
UPDATE ...  # 业务副作用
INSERT INTO processed_events(event_id) VALUES (:event_id)  # 防重记录
COMMIT  # 同事务提交
```

**为什么 processed_events 和业务必须同事务**：
- 业务成功但 processed_events 写入失败 → 整体回滚 → Dispatcher 重投 → 再次执行业务 → 业务必须自身幂等（又是一层保护）
- 理想情况：业务本身也有唯一索引等幂等保护

**processed_events 的唯一键**：只建 `UNIQUE(event_id)`。event_id 是全局唯一事件标识，同一个事件的多次投递用同一个 event_id。

**项目代码（练习原型）**：
- [ai/reliability/outbox.py:51-56](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/reliability/outbox.py#L51-L56) —— `ProcessedEvent` 表，`event_id unique=True`
- [ai/reliability/outbox.py:153-177](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/reliability/outbox.py#L153-L177) —— `consume_once` 实现

---

### Q21. Redis 已更新但 PG 消费记录失败，重投时会发生什么？

**标准答案**：经典的**跨存储事务鸿沟**——Redis 和 PG 不能在同一个事务里。

| 方案 | 做法 | 问题 |
|------|------|------|
| ❌ 同事务不可行 | Redis 是外部系统，PG 事务管不到它 | Redis 更新"悬空"——执行了但消费记录回滚了 |
| ✅ Consumer 先写 PG 再更 Redis | 先 INSERT processed_events，成功后再更新 Redis | Redis 更新失败但 PG 成功 → 重投时 processed_events 已存在 → Consumer 跳过 → Redis 永远没更新 |
| ✅ 业务副作用也放 PG | 把"积分累加"也做成 PG 表（有唯一约束），Redis 只是缓存 | 能同事务；Redis 更新走异步 |
| ✅ Consumer 幂等双写 | Redis 更新也带幂等键（INCR 时先查 PG） | 复杂但能兜住 |

**项目当前做法**：通知信号走 Redis Pub/Sub（**允许丢**），业务事实全在 PG。所以不存在这个问题。

---

### Q22. 自述：预约成功后如何可靠通知下游，且不重复

**标准答案（Outbox 四阶段）**：
1. **业务同事务写 Outbox**：Service 创建预约（INSERT bookings）的同时，在同一事务里 INSERT `ai_outbox_event(status='pending')`。COMMIT 后业务事实和待投递事件原子落地。
2. **Dispatcher 原子认领 + 投递**：独立进程定期 `claim_events`——CTE 查 pending + `FOR UPDATE SKIP LOCKED` 锁行 + UPDATE SET locked_by/locked_at（同事务）。投递成功标记 `status='dispatched'`，失败 attempts+1 保持 pending 等重试。
3. **Consumer 幂等消费**：收到推送后先查 `ai_processed_events WHERE event_id = ?`——存在就跳过，不存在才执行业务副作用 + INSERT processed_events（同事务）。
4. **用户响应独立**：HTTP 200 在阶段 1 COMMIT 后就返回了，不等待 Dispatcher 和 Consumer——这是"用户体验快 + 最终一致性"的经典取舍。

**代价**：Outbox 表膨胀需定时清理 dispatched 状态；最终一致性延迟（秒→分钟级）；Redis 缓存更新与 PG 消费记录无法同事务——业务副作用本身要幂等。

---

## 附录：项目已知缺陷汇总（面试加分项）

| 缺陷 | 位置 | 风险 |
|------|------|------|
| mark_done/mark_failed/mark_dead 无终态校验 | [modules/task/repository.py:211-223](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/modules/task/repository.py#L211-L223) | DONE 任务可被覆盖 |
| mark_done 无 locked_by 校验（缺 Fencing Token） | 同上 | Stale write：旧 Worker 覆盖新 Worker 结果 |
| 无 Heartbeat 续租 | Worker 执行逻辑 | 长任务（>30s）被误接管，新旧 Worker 并发执行 |
| 失败重试无指数退避 | Worker tick 循环 | 惊群：所有 Worker 同时重试 |
| Redis 故障静默降级 | [ai/session.py](file:///Users/lixiang/Desktop/class_booking_system/apps/api/src/app/ai/session.py) | AI "失忆"用户无感知，可能重复执行 |
| 无 Outbox（有意取舍） | — | 下游副作用不可靠；但当前业务正确性不依赖它 |

---

## 速查表：22 题一句话摘要

| # | 问题 | 一句话答案 |
|---|------|-----------|
| 1 | 幂等键谁生成在哪 | 客户端生成，和业务同事务存幂等表 |
| 2 | 唯一索引建在哪 | `(tenant_id, scope, key)`，不是自增主键 |
| 3 | SUCCEEDED 能回退吗 | 绝对不能，否则超时重试 = 重复扣次 |
| 4 | Agent 安全执行写操作 | 身份注入 + 四关校验 + 写工具只产出 + Service 幂等 + DB 唯一约束 |
| 5 | Tool 超时后防重机制 | Tool 层 action_token / Service 层幂等重放 / 事务同提交 / DB 唯一约束 |
| 6 | RUNNING+租约未过期能接管吗 | 不能——另一 Worker 可能正常执行 |
| 7 | SUCCESS但booking_id为空 | 转 manual，不能 replay 也不能 retry |
| 8 | 状态迁移函数抛异常还是返回 False | 查询→返回 False；执行写→抛异常 |
| 9 | Agent 崩溃重启如何恢复 | 三层：Session 恢复 + Worker 租约接管 + Service 幂等重放 |
| 10 | TimeoutError 能判业务失败吗 | 不能，超时只是调用方不再等待 |
| 11 | 重试幂等键复用还是重生 | 复用——同一次业务操作的重复请求 |
| 12 | 为什么要加抖动 | 防惊群效应，重试时间分散 |
| 13 | 取消预约流程 | FOR UPDATE → 锁后重检 → 标 CANCELLED → 回补名额/扣次（幂等） |
| 14 | SKIP LOCKED vs FOR UPDATE | SKIP LOCKED 让多 Worker 并行认领，不阻塞 |
| 15 | 租约过期 = 安全重跑吗 | 不等于，Worker 可能 GC 停顿/慢查询还活着 |
| 16 | Fencing Token 加在哪 | job_queue 的 mark_* WHERE 加 `AND locked_by = :worker_id` |
| 17 | Worker 如何保证不重复不丢可恢复 | SKIP LOCKED 原子认领 + 租约保护 + failed 自动重试 |
| 18 | 任务慢 45s 租约 30s 会怎样 | 30s 时租约过期，B 接管，31~45s A 和 B 并发执行 |
| 19 | Outbox 为什么同事务通知不必 | Outbox 承载业务正确性，通知只是 UI 信号 |
| 20 | 重复投递如何保证只生效一次 | 先查 processed_events，存在跳过；业务+消费记录同事务 |
| 21 | Redis 更新但 PG 消费失败重投会怎样 | 跨存储鸿沟——要么业务副作用也放 PG，要么接受重复 |
| 22 | 预约成功后可靠通知下游 | Outbox 四阶段：同事务写事件 → Dispatcher 认领投递 → Consumer 幂等消费 → HTTP 独立返回 |
