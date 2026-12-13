# 测试与验收标准

## 1. 测试环境（安全要求）

- 独立测试数据库 + 独立 Redis DB 索引；禁止指向开发共享库或生产。
- 集成测试依赖真实 PostgreSQL / Redis；单测尽量用 mock 与假对象。
- 造数优先复用 `apps/api/tests/membership_support.py`，结束后清理。
- 每次异常注入前记录「影响范围 + 恢复方式」。

常用命令（以仓库实际配置为准）：

```bash
cd apps/api
PYTHONPATH=src .venv/bin/pytest tests/unit/test_booking_idempotency.py -v
PYTHONPATH=src .venv/bin/pytest tests/unit/test_task_queue.py -v
PYTHONPATH=src .venv/bin/pytest tests/unit/test_idempotency_cleanup.py -v
PYTHONPATH=src .venv/bin/pytest tests/unit/test_notify_bus.py -v
PYTHONPATH=src .venv/bin/pytest tests/integration/test_booking_card_concurrency.py -v
PYTHONPATH=src .venv/bin/pytest tests/integration/test_cancel_schedule_rollback.py -v
```

HTTP 幂等验证脚本：

```bash
cd apps/api
PYTHONPATH=src .venv/bin/python scripts/verify_booking_idempotency.py
```

## 2. 现有测试资产（审计结果）

| 文件 | 覆盖能力 | 与本训练的关系 |
|---|---|---|
| `tests/unit/test_booking_idempotency.py` | 同 key 重放、同 key 异参数 409、无 key 重复拒绝 | Day07 基线 |
| `tests/unit/test_idempotency_cleanup.py` | 幂等记录清理 | Day07 运维视角 |
| `tests/unit/test_task_queue.py` | claim 不重叠、租约超时回收、重试到 DEAD | Day11 直接复用 |
| `tests/unit/test_notify_bus.py` | Redis 信号与降级 | Day12 现状认知 |
| `tests/integration/test_booking_card_concurrency.py` | 预约 + 扣次并发 | Day07 进阶 |
| `tests/integration/test_booking_reschedule_concurrency.py` | 改期并发与锁顺序 | Day11 锁顺序 |
| `tests/integration/test_cancel_schedule_rollback.py` | 取消排期回滚 | Day07 事务 |
| `tests/unit/test_ai_llm_loop.py` / `test_ai_p0_stability.py` / `test_ai_agent_hardening.py` | Agent 循环、稳定性、加固 | Day08～10 现状 |
| `tests/unit/test_ai_action_confirm.py` | 写操作确认令牌 | Day08 写确认 |
| `tests/test_mcp_tool_authorization.py` / `test_mcp_server.py` | 工具授权与四关 | Day08 安全边界 |

注意：以上「存在测试」不等于「当前全部通过」。必须实际执行后记录。

## 3. 每个主题的验收矩阵

| 维度 | Day07 | Day08 | Day09 | Day10 | Day11 | Day12 |
|---|---|---|---|---|---|---|
| 能解释技术原理 | 行锁/条件更新/幂等键 | 工具链路/四关 | 三层状态/恢复 | 超时≠失败/异常分类 | Claim/Lease/Fencing | 跨存储/Outbox |
| 能画出模块关系 | 预约事务时序 | Agent 工具时序 | Task 状态机 | 重试决策流 | Worker 调度流 | 事件投递流 |
| 能定位真实代码 | booking/schedule | ai/agent、mcp_server | task、booking | loop、worker | repository/worker | notify、无 outbox |
| 能独立实现核心逻辑 | 并发测试断言 | tool_execution 去重 | 状态迁移函数 | 退避与分类 | 认领/旧写实验 | Outbox+消费去重 |
| 能识别≥3 异常场景 | F07-01~03 | F08-01~03 | F09-01~03 | F10-01~03 | F11-01~03 | F12-01~03 |
| 能解释异常原因 | 锁竞争/事务 | 结果丢失 | 租约/状态滞后 | 预算/错误类型 | Zombie Worker | 部分成功 |
| 能写测试验证 | 并发断言 | 重复执行断言 | 恢复用例 | 重试用例 | 双 Worker 用例 | 去重用例 |
| 能说方案优缺点 | SKIP LOCKED 快失败 | 无执行记录 | 无 Agent Task | 无退避 | 无 Fencing | 无 Outbox |
| 能面试表达 | 超时+幂等 | 身份可信链路 | 断点恢复 | 重试预算 | 接管与幂等 | 最终一致 |
| 不理解不算完成 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

## 4. 单次训练的 PASS 规则

一个任务只有同时满足以下条件才记 PASS：
1. 测试命令真实执行，附输出摘要（不是「应该能过」）。
2. 断言覆盖正常 + 至少 1 个异常。
3. 你能不看资料讲清执行流程。
4. 你能指出改动对应的真实代码位置。
5. 你能说出该方案的 1 个局限。

只满足 1、2 记「功能通过，理解未验收」。

## 5. 证据记录模板

```text
[日期] DayXX - 任务名
环境：测试库 <db> / Redis DB <n>
命令：<完整命令>
结果：<PASS/FAIL>  <关键输出 3-5 行>
断言：<列出断言点>
现象：<异常场景观察>
结论：<根因 / 设计取舍>
未解决：<UNKNOWN>
复跑：<回归命令与结果>
```

## 6. 回归清单（每次改动后）

- [ ] `test_booking_idempotency.py`
- [ ] `test_task_queue.py`
- [ ] 与本次改动相关的集成测试
- [ ] 若动 AI 层：`test_ai_*` + `test_mcp_*`
- [ ] 若动通知：`test_notify_bus.py`
- [ ] 确认测试数据已清理，`booked_count` 与预约行数一致

## 7. 明确不做的验证

- 不在生产环境注入故障。
- 不为了「让测试过」而放宽断言。
- 不把未执行的测试写成 PASS。
