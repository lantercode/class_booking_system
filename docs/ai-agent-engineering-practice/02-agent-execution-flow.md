# Agent 执行流程与预约工具链路

> 本文描述**当前项目真实流程**；「目标设计」部分单独标注。

## 1. Agent 请求执行时序（【已实现】）

```mermaid
sequenceDiagram
    participant U as 用户
    participant API as FastAPI /ai/chat
    participant RT as AgentRuntime
    participant S as Redis Session
    participant L as LLM / 规则意图
    participant LP as AgentLoop
    participant T as Tool Executor
    participant SVC as 业务 Service
    participant DB as PostgreSQL

    U->>API: POST /ai/chat {message, session_id}
    API->>API: get_current_user → user_id/tenant_id/role_id
    API->>RT: handle(user_id, tenant_id, message, session_id)
    RT->>S: get_history(session_id)
    S-->>RT: 历史消息（Redis 异常则空）
    RT->>L: 意图识别（LLM 或规则）
    alt 需要工具
        L-->>LP: tool_calls
        LP->>T: execute(tool, args, 可信身份)
        T->>T: 认证→授权→租户→入参
        T->>SVC: 调用业务方法
        SVC->>DB: 查询/写入 + 事务
        DB-->>SVC: 结果
        SVC-->>T: DTO
        T-->>LP: 结构化结果
        LP->>L: 工具结果回填，继续生成
    end
    L-->>RT: 最终回复
    RT->>S: add_message(user) / add_message(assistant)
    RT-->>API: 回复
    API-->>U: 统一信封 JSON
```

关键事实：
- 入口身份只来自 `get_current_user`，请求体不传身份（`modules/ai/router.py`，Day08 亲手复核）。
- 当前是**一次性 JSON 响应**，非 SSE 流式。
- 会话丢失（Redis 故障）只会丢上下文，不会伪造业务结果。

## 2. 预约工具执行时序（【已实现】+ 写工具默认关闭）

```mermaid
sequenceDiagram
    participant LP as AgentLoop
    participant T as Tool Executor
    participant AT as Action Token
    participant API as /ai/actions/confirm
    participant BS as BookingService
    participant SR as ScheduleRepository
    participant MR as MembershipService
    participant DB as PostgreSQL

    LP->>T: create_booking 意图（只读模式不可见写工具）
    T-->>LP: 返回“需用户确认”+ action_token（含 payload/身份/exp）
    Note over LP: 模型不得自动连续执行写操作
    U->>API: 用户点击确认，携带 action_token
    API->>AT: verify(token, user_id, tenant_id)
    AT-->>API: payload（防篡改、5 分钟过期）
    API->>T: execute_tool(create_booking, payload)
    T->>BS: create_booking(data, student_id)
    BS->>SR: increment_booked_count(schedule_id)
    SR->>DB: SELECT ... WHERE booked_count<capacity FOR UPDATE SKIP LOCKED
    SR->>DB: booked_count += 1
    BS->>DB: INSERT booking（部分唯一索引）
    BS->>MR: deduct_credit(idempotency_key=booking_{id}_deduct)
    BS->>DB: INSERT idempotency_keys（同事务）
    BS->>DB: COMMIT
    BS-->>T: BookingResponse
    T-->>API: 结果
    API-->>U: 成功/失败
```

时序要点：
1. 写操作被拆成「规划」与「确认」两段，模型只产出拟执行内容。
2. 确认令牌只承载 payload，不承载业务判断（`action_token.py:1-6`）。
3. 真正执行仍走 Service 的完整业务校验与事务。

## 3. 预约 HTTP 链路逐步讲解（【已实现】）

入口：`POST /api/v1/bookings/`（`booking/router.py:29-53`）

| 步骤 | 代码位置 | 说明 |
|---|---|---|
| 1. 读取 `Idempotency-Key` | `router.py:33-35` | 可选，最长 64 |
| 2. 幂等预检 | `service.py:158-177` | 命中同 key 同参数 → 直接返回首次结果，即使排期已满/已取消 |
| 3. 排期状态/容量/时间窗校验 | `service.py:178-196` | 状态、容量、已开始、14 天窗口、开放/截止时间 |
| 4. 重复预约查询 | `service.py:198-211` | 有则再查幂等重放，否则 400 |
| 5. 会员卡无锁预校验 | `service.py:219-238` | 此阶段无写入 |
| 6. 学员级 advisory lock | `service.py:242-255` | 串行化同一学员并发；拿锁后再查一次幂等 |
| 7. 时间段重叠校验 | `service.py:256-268` | 命中则不占名额、不扣次 |
| 8. 原子占名额 | `service.py:270-272` → `schedule/repository.py:216-242` | `FOR UPDATE SKIP LOCKED` + `booked_count < capacity`；失败快速返回 False |
| 9. 创建预约 | `service.py:288-310` | `IntegrityError` 映射重复预约/容量约束 |
| 10. 扣次 | `service.py:312-358` | 次卡按排期日扣；期卡 PENDING 校验；失败整体 rollback |
| 11. 写幂等记录 | `service.py:363-390` | 同事务 flush；唯一冲突则 rollback 并重放先到者 |
| 12. 提交 | `service.py:392` | 预约 + 扣次 + 幂等记录一起提交 |
| 13. 提交后副作用 | `service.py:397-400` | 同步排期任务、发布变更信号（不在事务内） |

### 3.1 关键设计事实（面试可直接讲）
- 幂等记录与业务数据**同事务**提交，靠 `(tenant_id, scope, key)` 唯一索引兜底并发。
- `request_hash` 识别「同 key 不同参数」，返回 409。
- 名额控制不是纯 SQL 条件更新，而是「条件 + 行锁 + SKIP LOCKED」：**被锁时快速失败**，不是排队等待。
- 业务唯一约束（同一学员同一排期有效预约唯一）与请求幂等键是两套机制，不能互相替代。
- Redis 不参与名额扣减；项目没有 Redis Lua 库存脚本。

### 3.2 需要你评估的取舍
- `SKIP LOCKED` 在热门课程高并发下会把「可预约但正被锁」的请求直接判为失败，可能出现「其实还有名额却提示已满」。
- 取消预约未接 `Idempotency-Key`：重复取消不会重复副作用，但不会重放首次结果。

## 4. 三层状态必须分开

| 层 | 本项目现状 | 存储 | 说明 |
|---|---|---|---|
| Agent Task | **未实现**（无 agent_tasks 表） | — | 目标：PENDING/RUNNING/SUCCESS/FAILED |
| Tool Call | **未持久化**（仅内存循环 + 日志） | — | 目标：SUCCEEDED/FAILED/TIMEOUT/UNKNOWN |
| Booking（业务） | 已实现 | PostgreSQL `bookings.status` | BOOKED/CANCELLED/CHECKED_IN/COMPLETED/NO_SHOW |
| Session | 已实现 | Redis | 对话历史 + 中间状态，不是业务状态 |

典型不一致：Tool 超时 ≠ Booking 失败；Booking 已提交 ≠ 用户已收到响应。

## 5. 目标流程（未实现，仅训练用）

```mermaid
sequenceDiagram
    participant RT as AgentRuntime
    participant TX as tool_execution(目标)
    participant SVC as Service
    participant DB as PostgreSQL
    participant TASK as Agent Task(目标)

    RT->>TASK: 创建任务 PENDING
    RT->>TASK: 认领 → RUNNING（含 lease_version）
    RT->>TX: 写入 tool_call 记录 RUNNING + 幂等键
    RT->>SVC: 执行预约（复用现有幂等）
    SVC->>DB: 提交 booking + idempotency_keys
    DB-->>SVC: booking_id
    SVC-->>RT: 结果
    RT->>TX: 更新 SUCCEEDED + booking_id
    RT->>TASK: 更新 SUCCESS
    Note over RT: 若中途崩溃：重启后按 task_id 查 TX 与幂等记录，已成功则回放结果
```

## 6. 现状边界总结

- 已能保证：**单次 HTTP 请求级**的预约幂等与并发安全。
- 尚不能保证：**跨请求/跨进程**的 Agent 任务恢复、工具结果重放、多 Worker 接管。
- 因此 Day08～Day12 的实战都建立在「不破坏现有预约幂等」的前提下，以独立原型/测试为主。
