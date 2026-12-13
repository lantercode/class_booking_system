# 任务状态机、Worker 调度与 Outbox 目标流程

> 四套状态机必须分开看：**JobQueue（已实现）**、**Booking（已实现）**、**Agent Task（未实现）**、**Tool Call（未实现）**。

## 1. JobQueue 状态机【已实现】

```mermaid
stateDiagram-v2
    [*] --> pending: enqueue(run_at)
    pending --> running: claim (run_at<=now, SKIP LOCKED)
    failed --> running: claim (下一 tick)
    running --> done: handler 成功
    running --> failed: handler 异常且 attempts+1 < max
    running --> dead: handler 异常且 attempts+1 >= max
    running --> running: 租约过期被其他 Worker 重新 claim
    done --> [*]
    dead --> [*]
```

| 迁移 | 触发条件 | 代码 |
|---|---|---|
| pending → running | `run_at<=now()` 且被 claim | `task/repository.py:183-205` |
| failed → running | 任何 failed 都可被立即重 claim | 同上（`OR status='failed'`） |
| running → running（接管） | `locked_at + lease <= now()` | `task/repository.py:157` |
| running → done | handler 正常返回 | `worker.py:209-215` |
| running → failed | 异常且未达上限 | `worker.py:216-235` + `repository.py:225-243` |
| running → dead | 异常且达上限 / 未知任务类型 | `repository.py:245-264` |

现状缺口：
- **无退避**：`mark_failed` 不修改 `run_at`，失败任务下一 tick 立刻重试，可能形成短时间高频重试。
- **无独立心跳**：租约只靠 `locked_at`，长任务执行超过 lease 会被其他 Worker 重复认领。
- **无 Fencing Token**：被接管后旧 Worker 若仍在运行，其写回（`mark_done/mark_failed`）不会校验 `locked_by`，可能覆盖新执行者状态。

## 2. Booking 状态机【已实现】

```mermaid
stateDiagram-v2
    [*] --> BOOKED(1): create_booking
    BOOKED --> CANCELLED(2): cancel_booking
    BOOKED --> CHECKED_IN(3): check_in
    CHECKED_IN --> COMPLETED(4): complete
    BOOKED --> NO_SHOW(5): 到点未签到
    CANCELLED --> [*]
    COMPLETED --> [*]
    NO_SHOW --> [*]
```

- 约束：`status IN (1,2,3,4,5)`（`booking/models.py:77-80`）。
- 有效预约唯一：`status IN (1,3,4)` 时 `(schedule_id, student_id)` 唯一（`models.py:81-87`）。
- 注意：取消后重新预约是合法的，所以唯一索引必须是**部分唯一**，不能做全表唯一。

## 3. Agent Task 状态机【目标设计，项目未实现】

```mermaid
stateDiagram-v2
    [*] --> PENDING: 用户请求创建任务
    PENDING --> RUNNING: Worker 原子认领 + lease_version+1
    RUNNING --> SUCCEEDED: 业务成功且结果已回写
    RUNNING --> FAILED: 确定性业务失败
    RUNNING --> RETRY_WAIT: 可重试异常且未超预算
    RETRY_WAIT --> RUNNING: 退避到期重 claim
    RUNNING --> RECOVERING: 租约过期 / 进程崩溃
    RECOVERING --> SUCCEEDED: 查到幂等记录已成功（回放结果）
    RECOVERING --> RUNNING: 确认未执行且可安全重试
    RECOVERING --> FAILED: 超过重试预算或人工判定
    SUCCEEDED --> [*]
    FAILED --> [*]
```

目标字段（建议，**不是项目现状**）：`task_id`、`status`、`current_step`、`lease_version`、`worker_id`、`heartbeat_at`、`lease_until`、`attempt_count`、`idempotency_key`、`error_code`、`updated_at`。

### 3.1 恢复判断（设计逻辑，代码留给你实现）

```mermaid
flowchart TD
    A[发现 RUNNING 且租约过期] --> B{原 Worker 仍持有执行权?}
    B -->|是| C[等待/跳过]
    B -->|否| D[原子接管, lease_version+1]
    D --> E{按 task.idempotency_key 查幂等记录}
    E -->|SUCCESS + booking_id| F[回放结果, Task→SUCCEEDED]
    E -->|RUNNING| G[等待或继续观察, 不重复执行]
    E -->|不存在| H{原业务是否可确认未执行?}
    H -->|是| I[用同一幂等键安全重试]
    H -->|否| J[保持 RECOVERING, 告警人工核查]
```

禁止：仅凭 `booking_id 为空` 或 `Tool 超时` 就判失败/重跑。

## 4. Tool Call 状态【目标设计】

| 状态 | 含义 |
|---|---|
| PENDING | 已决定调用，尚未发出 |
| RUNNING | 已发出，等待结果 |
| SUCCEEDED | 拿到明确业务成功结果 |
| FAILED | 明确业务失败（如名额已满） |
| TIMEOUT | 调用方超时，业务结果未知 |
| UNKNOWN | 无法判定（网络断开、响应丢失） |

关键：TIMEOUT/UNKNOWN 必须再查幂等记录，不能直接重试写操作。

## 5. Worker 调度流程【已实现】

```mermaid
flowchart TD
    S([Worker 启动]) --> L{stop_event?}
    L -->|是| E([退出])
    L -->|否| T[开启 Session]
    T --> C[claim_for_update_skip_locked<br/>batch / lease]
    C -->|无任务| Z[commit + sleep tick]
    C -->|有任务| X[逐条执行 handler]
    X --> R{成功?}
    R -->|是| D[mark_done]
    R -->|否| F{attempts+1 >= max?}
    F -->|是| DEAD[mark_dead]
    F -->|否| FAIL[mark_failed]
    D --> CM[commit]
    DEAD --> CM
    FAIL --> CM
    CM --> Z
    Z --> L
```

启动：`main.py:256-269`，受 `TASK_WORKER_ENABLED` 控制；单进程一个 Worker 实例。

## 6. Outbox 事件投递流程【目标设计，项目未实现】

```mermaid
sequenceDiagram
    participant SVC as Service
    participant DB as PostgreSQL
    participant D as Dispatcher(目标)
    participant MQ as 队列/事件通道(目标)
    participant C as Consumer(目标)
    participant PE as processed_events(目标)

    SVC->>DB: BEGIN
    SVC->>DB: 写 booking
    SVC->>DB: 写 outbox(event_id, type, payload, status=pending)
    SVC->>DB: COMMIT
    D->>DB: claim 待投递事件（SKIP LOCKED + 租约）
    D->>MQ: publish(event)
    D->>DB: 标记 sent / 失败重试
    MQ->>C: deliver(event)
    C->>PE: 检查 event_id（唯一约束）
    alt 未处理
        C->>DB: BEGIN
        C->>DB: 业务更新 + INSERT processed_events
        C->>DB: COMMIT
    else 已处理
        C-->>MQ: ACK（跳过）
    end
```

四个阶段不可混为一谈：
1. 业务事务提交（Booking 成功）
2. 事件投递（Dispatcher 发出）
3. 事件消费（Consumer 处理完成）
4. 用户收到响应（HTTP/通知到达）

## 7. 本项目为什么暂时不需要 Outbox

- 现有异步任务（通知、状态回写）不承担业务正确性，业务状态可由数据派生。
- 变更通知只推「信号」，客户端重查 PostgreSQL；丢信号只影响刷新时效。
- 若未来需要「预约成功后必须可靠触发积分/消息/对账」等跨服务动作，才引入 Outbox。

## 8. 状态设计验收问题（面试自测）

1. 为什么 `RUNNING` 不能证明 Worker 还活着？
2. 为什么 `mark_failed` 不退避会造成什么问题？
3. 为什么 `mark_done` 不校验 `locked_by/lease_version` 有风险？
4. 为什么 Outbox 必须与业务同事务，而通知信号不必？
5. 为什么取消后重约要求唯一索引是部分唯一？
