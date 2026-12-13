# Day11 学习记录：Agent Runtime 并发控制与任务调度

> 资料：`Day11_Agent_Runtime并发控制与任务调度.md`

## 1. 学习目标

- 能解释 Task Queue、Worker、原子认领、租约、心跳、Fencing Token。
- 能说清「两个 Worker 同时认领」「Worker 执行过长」「Worker 崩溃」的后果。
- 能在项目中定位真实认领 SQL 与回写逻辑。
- 能独立设计认领/接管实验。

## 2. 资料要点（保留原技术结论）

1. 认领必须是原子操作：`FOR UPDATE SKIP LOCKED` 或 `UPDATE ... RETURNING`。
2. 租约（Lease）= 带期限的执行权；过期不代表原执行者一定死亡。
3. Heartbeat 用于续租；没有心跳的长任务会被误接管。
4. Fencing Token / lease_version 用于阻止旧 Worker 的过期写入。
5. Zombie Worker：租约过期后恢复运行，仍可能提交旧结果。
6. 用户级并发限制与全局 Worker 并发是两个维度。

## 3. 项目真实实现映射

| 能力 | 位置 | 结论 |
|---|---|---|
| 原子认领 | `task/repository.py:183-205` | 已实现：`SKIP LOCKED` + `UPDATE ... RETURNING` + `locked_by/locked_at` |
| 可认领状态 | `task/repository.py:157` | pending、failed、running 且租约过期 |
| 租约时长 | `TASK_WORKER_LEASE_SECONDS`（配置） | 已实现，默认值以配置为准 |
| Worker 循环 | `task/worker.py:91-180` | 单进程一个 Worker，batch 认领 |
| 回写 | `task/worker.py:187-235` | 成功 done / 失败 failed / 超限 dead |
| 启动 | `main.py:256-269` | lifespan 启动，`TASK_WORKER_ENABLED` 控制 |
| Heartbeat | — | **未实现**；靠重新 claim 续租 |
| Fencing Token / lease_version | — | **未实现**；`mark_done/mark_failed` 不校验 `locked_by` |
| 用户级并发限制 | — | **未实现**（无 Agent Task 队列） |
| 现成测试 | `tests/unit/test_task_queue.py:228-309` | 覆盖互斥认领、租约回收、重试到 DEAD |

## 4. 资料 vs 项目差异

| 资料设计 | 项目实际 |
|---|---|
| Heartbeat 定期续租 | 无；长任务超过 lease 会被重复认领 |
| Fencing Token 拒绝旧写入 | 无；旧 Worker 可覆盖新状态 |
| 用户级并发闸门 | 无 |
| 任务按 Agent Task 建模 | 只有通用 job_queue，承载副作用 |
| 重试退避 | 无，失败即重试 |

## 5. 三个异常场景

- **F11-01 双 Worker 同时认领**：验证只一方成功（项目已有测试可复用）。
- **F11-02 Worker 执行过长**：调小 lease，观察被接管与并发执行。
- **F11-03 旧 Worker 恢复后写入**：验证当前实现允许覆盖（风险证据）。

## 6. 本轮实战任务（只做一个）

**任务**：新建 `tests/integration/test_worker_claim_and_stale_write.py`：
1. 入队 1 条任务，两个 Worker 并发 claim，断言互斥。
2. 模拟租约过期 + B 接管，再让 A 用旧身份 `mark_done`，记录实际结果。

**先回答**：
1. `SKIP LOCKED` 与普通 `FOR UPDATE` 在认领场景的差别？
2. 为什么「租约过期」不等于「可以安全重跑」？
3. Fencing Token 应该加在哪张表、哪个写入条件上？

**注意**：不改现有认领逻辑，只做实验与证据记录。骨架见 `05-coding-exercises.md` 练习 6。

## 6.1 已实现部分影子重建（Task B）

- **R09-1（Worker 部分）**：重写 `_execute_one` 的 handler 调用、异常分类与 `mark_*` 回写。
- 结合本日实验：双 Worker 互斥、租约接管、旧 Worker 覆盖写入。
- 验收：三种调度实验的结果与真实实现一致，并能解释差异。

## 7. 验收标准

- [ ] 能画出 Worker 调度流程图。
- [ ] 能解释 claim 的两段式（锁行 + 更新）为什么需要同一事务。
- [ ] 能复现双 Worker 互斥。
- [ ] 能给出旧 Worker 覆盖的证据。
- [ ] 能设计 fencing 的最小改造点（不要求实现）。

## 8. 面试复述与追问

自述：多个 Worker 同时消费任务，如何保证不重复、不丢、可恢复。

第一道追问：
> 任务执行时间通常 2 秒，租约 30 秒。某次数据库慢查询导致执行了 45 秒。请描述从第 30 秒到第 45 秒系统发生了什么，以及你会如何修改设计。

## 9. 归档

补：实验命令、并发结果、接管证据、未解决项。
