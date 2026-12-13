# Day09 学习记录：任务状态机、断点恢复与可靠执行

> 资料：`Day09_任务状态机、断点恢复与可靠执行.md`

## 1. 学习目标

- 能设计 PENDING/RUNNING/SUCCESS/FAILED 状态机及合法迁移。
- 能解释任务持久化、Worker 异常退出、断点恢复的判断依据。
- 能区分 Agent Task、Tool Call、Booking 三层状态。
- 能说明「恢复时为什么不能直接重跑」。

## 2. 资料要点（保留原技术结论）

1. 状态机必须显式定义合法迁移，非法迁移要拒绝而不是「顺手改状态」。
2. RUNNING 只代表「曾经开始」，不代表「还在执行」。
3. 断点恢复必须依据持久化的步骤状态与业务事实，而不是内存变量。
4. 恢复时优先判断「是否已经成功」，再决定重试或回放。
5. 重复执行已完成操作会造成重复扣次/重复通知，必须靠幂等键与业务约束兜底。
6. 状态更新失败与业务失败是两类问题，不能混在一起处理。

## 3. 项目真实实现映射

| 能力 | 位置 | 结论 |
|---|---|---|
| JobQueue 表 | `modules/task/models.py:25-57` | 已实现：status/attempts/locked_by/locked_at/run_at |
| 原子认领 | `task/repository.py:183-205` | 已实现：`FOR UPDATE SKIP LOCKED` |
| 租约回收 | `task/repository.py:157` | 已实现：`locked_at + lease <= now()` 可重 claim |
| 成功回写 | `task/worker.py:209-215` | `mark_done` |
| 失败重试 | `task/worker.py:216-235` | 未达上限 → failed；达上限 → dead |
| Worker 启动 | `main.py:256-269` | lifespan 内启动，受 `TASK_WORKER_ENABLED` 控制 |
| Agent Task 表 | — | **未实现**，搜索 `agent_task/task_execution` 无结果 |
| 断点恢复 | — | 只有 JobQueue 租约重认领，无步骤级恢复 |

## 4. 资料 vs 项目差异

| 资料目标 | 项目实际 |
|---|---|
| Agent 任务有独立状态机与步骤记录 | 没有；只有对话 Session 与后台 job |
| 失败重试带退避与最大次数 | 有最大次数；**无退避**，失败后下一 tick 立即重试 |
| 恢复前校验执行权（lease_version / fencing） | 没有；`mark_done` 不校验 `locked_by` |
| 断点恢复按步骤续跑 | 没有；只能整任务重跑（依赖 handler 幂等） |

## 5. 三个异常场景

- **F09-01 Worker 在 RUNNING 中退出**：任务停留 running，租约到期后被接管。
- **F09-02 状态写回失败**：任务保持 running，可能被重复执行。
- **F09-03 恢复时重复执行已完成业务**：观察 handler 是否幂等。

## 6. 本轮实战任务（只做一个）

**任务**：实现 `task_state.py` 的合法迁移表与 `next_action` 恢复决策函数（纯函数 + 单测），覆盖 5 个用例（见 `05-coding-exercises.md` 练习 4）。

**先回答**：
1. `RUNNING + 租约未过期` 为什么不能直接接管？
2. 幂等记录显示 SUCCESS 但 `booking_id` 为空，应该怎么办？
3. 状态迁移函数应该抛异常还是返回 False？两种情况分别适合什么场景？

**核心实现由你写**，我只提供状态集合与测试用例清单。

## 6.1 已实现部分影子重建（Task B）

- **R09-1（状态部分）**：重写 `claim_for_update_skip_locked` 的可认领条件与认领 SQL，以及 `mark_done/mark_failed/mark_dead` 的终态判定。
- 验收：租约过期可接管、attempts 达上限转 dead、终态不可回退。

## 7. 验收标准

- [ ] 能画出 Agent Task 状态机与恢复决策流。
- [ ] 能解释 JobQueue 的 3 种可认领状态。
- [ ] 5 个恢复用例全部通过。
- [ ] 能说明「状态更新失败」和「业务执行失败」的处理差异。
- [ ] 能指出项目当前恢复能力的上限。

## 8. 面试复述与追问

自述：Agent 执行预约任务时进程崩溃，重启后如何恢复。

第一道追问：
> 恢复时你发现任务仍是 RUNNING、租约已过期，但查不到任何工具执行记录和幂等记录。你会选择重试吗？请说明你的判断依据和风险。

## 9. 归档

补：状态机图、迁移表、测试输出、未解决项。
