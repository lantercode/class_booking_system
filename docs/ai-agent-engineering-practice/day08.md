# Day08 学习记录：Agent 工具调用可靠性与状态管理

> 资料：`Day08_AI_Agent工具调用可靠性与状态管理.md`

## 1. 学习目标

- 能定义 Tool 的输入 Schema、输出结构、错误结构与执行状态。
- 能区分对话 Session、工具执行记录、业务数据三类存储。
- 能解释「工具已成功但结果丢失」为什么必须靠幂等与可重放记录。
- 能在项目中定位工具注册、校验、执行与确认链路。

## 2. 资料要点（保留原技术结论）

1. Tool 必须有明确 schema、超时、错误分类与幂等键。
2. 工具执行状态建议：PENDING / RUNNING / SUCCEEDED / FAILED / TIMEOUT / UNKNOWN。
3. Redis Session 适合短期上下文；关键执行结果应持久化，不能只放 Redis。
4. 重复执行识别依赖「稳定幂等键 + 持久记录 + 业务唯一约束」三者配合。
5. 失败恢复不能假设「没返回就是没执行」；要查持久记录与业务事实。
6. 身份必须由运行时注入，不能来自模型输出。

## 3. 项目真实实现映射（部分行号待亲手复核）

| 能力 | 位置 | 结论 |
|---|---|---|
| `/ai/chat` 入口 | `modules/ai/router.py`（约 L63-81） | 身份来自 `get_current_user`，请求体只传 message/session_id |
| Agent 主流程 | `ai/agent/runtime.py:108-179` | 会话加锁、读状态、记录消息、选择链路 |
| 工具循环 | `ai/agent/loop.py:79-209` | 最大轮次、总预算、每轮工具数、参数校验、写确认、只读重试 |
| 限制参数 | `ai/agent/loop.py:33-35`；`core/config.py:64-78` | 总工具调用 5、循环 4、总预算 15s、单次 6s |
| 工具注册与清单 | `ai/mcp_server.py:288-381` | 7 个工具，按角色/只读开关过滤 |
| 四关校验 | `ai/mcp_server.py:397-451` | 认证→授权→租户→入参 |
| 写操作确认 | `modules/ai/router.py:101-156`；`ai/agent/action_token.py:39-92` | action token，5 分钟过期，防篡改 |
| Redis 会话 | `ai/agent/session.py:18-57` | `ai:session` TTL 3600s、`ai:state` TTL 600s、`ai:lock` |
| 写工具开关 | `core/config.py` | 默认 `AI_LLM_READONLY_ONLY=True`、`AI_LLM_WRITE_TOOLS=False` |
| 工具执行记录 | — | **未实现**：无 tool_execution 表/无结果重放 |

## 4. 需要你亲手复核的点

1. `ai/mcp_server.py` 的工具是进程内函数调用，还是真正经 FastMCP 协议传输？两条路径的权限边界不同。
2. `execute_tool` 是否真正完成租户校验（而不只是取 tenant_id 传参）。
3. 写工具被禁用时，模型是否仍能看到工具名（只读过滤实现）。
4. `action_token` 是否绑定 `user_id + tenant_id + payload`，能否重放到另一用户。

## 5. 三个异常场景

- **F08-01 模型重复调用同一工具**：验证业务幂等挡住第二次。
- **F08-02 工具成功但返回丢失**：验证当前无自动恢复能力（暴露缺口，不粉饰）。
- **F08-03 Session 状态丢失**：验证不影响已提交业务，只影响多轮上下文。

## 6. 本轮实战任务（只做一个）

**任务**：先画「一次 create_booking 工具调用」的完整时序（含确认令牌），再设计 `tool_execution` 记录的最小字段与唯一约束，写出 `start_execution / finish_execution / find_replay` 的接口与测试计划。

**先回答**：
1. 幂等键应该由谁生成、存在哪里？
2. 唯一索引应建在哪几列？为什么不是只建在 `execution_id`？
3. 状态从 SUCCEEDED 是否允许回退到 FAILED？为什么？

**编码骨架**：`05-coding-exercises.md` 练习 3。实现由你写。

## 6.1 已实现部分影子重建（Task B）

- **R08-1**：重写 `_gate` 四关校验与拒绝分支（重点是身份只能来自可信上下文）。
- **R08-2**：重写 `AgentLoop.run` 的终止条件、预算与 `_should_retry`。
- **R08-3**：重写 `SessionManager` 的 key 隔离、TTL、锁与异常降级。

验收看「越权是否触达 Service」「是否超轮次/预算」「Redis 故障是否阻断主流程」，不看内部写法。

## 7. 验收标准

- [ ] 能画出 Agent 请求→工具→Service→DB 的时序。
- [ ] 能指出四关校验的代码位置。
- [ ] 能解释 Redis Session 与 PG 执行记录的职责差异。
- [ ] 能说明「结果丢失」时如何判断是否已执行。
- [ ] 能说出当前写工具默认关闭的原因与风险。

## 8. 面试复述与追问

自述：Agent 如何安全地执行一次预约写操作。

第一道追问：
> Tool 调用超时后，模型收到错误并决定再调用一次 `create_booking`。从 Tool 层到数据库层，分别有哪几道机制防止重复预约？如果其中一道缺失会怎样？

## 9. 归档

补：时序图、字段设计、测试输出、未解决项。
