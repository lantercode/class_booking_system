# 小程序学员端 Agent 功能增强 · 整体方案

> 版本：2026-12-21 ｜ 基线：`4051c22` ｜ 范围：只做学员端，不做教师端、不做客服知识库
> 原则：只调用现有 Service；不新增数据库表、不引入新中间件；规则链与 LLM 链同时支持；写操作必须确认。

## 1. 现状（已核对）

| 层 | 现状 | 位置 |
|----|------|------|
| 前端入口 | 仅学员端 `pages/student/ai-assistant/index.vue`，使用 `components/AiChatPanel.vue` | `apps/miniapp/src` |
| 前端消息模型 | `Message { role, content, pendingAction?, pendingHandled? }`；确认卡片文案用 `describePendingAction` 拼的是 `排期 ID / 会员卡 ID / 预约 ID` | `AiChatPanel.vue:271-277, 406-420` |
| 快捷问题 | 写死 4 条：查课程 / 约古典舞 / 查余额 / 查预约 | `AiChatPanel.vue:386-391` |
| 会话 | 每次进入页面用 `entryTs` 新建 sessionId | `pages/student/ai-assistant/index.vue:38-39` |
| 后端接口 | `POST /ai/chat`、`POST /ai/actions/confirm`、`GET/DELETE /ai/history`、`GET /ai/intents` | `modules/ai/router.py` |
| 响应结构 | `{response, session_id, timestamp, has_pending_state, latency_ms, pending_action?}` | `apps/miniapp/src/api/index.ts:91-110` |
| 工具（8 个） | `query_courses`、`query_schedules`、`get_my_bookings`、`get_my_balance`、`get_my_cards`、`create_booking`、`cancel_booking`、`query_expiring_cards` | `ai/mcp_server.py:322-410` |
| 规则链意图（8 个） | `cancel_booking`、`get_my_cards`、`get_my_balance`、`get_my_bookings`、`create_booking`、`card_rule`、`query_schedules`、`query_courses` | `ai/agent/intent.py:26-45` |
| 写操作确认 | 规则链 `create_booking` 已走 `_propose_booking_confirm`（`confirming_write`）；`cancel_booking` 有 `confirming_cancel`；确认接口幂等键含 `jti`，失败会释放 | `ai/agent/runtime.py:430-470, 663-740`、`modules/ai/router.py` |
| 会话隔离 | key `ai:session:{user_id}:{session_id}`、`ai:state:...`、`ai:lock:...` | `ai/agent/session.py:39-57` |
| LLM 链 | `AI_LLM_ENABLED=False` 默认走规则链；写工具另受 `AI_LLM_WRITE_TOOLS` 控制 | `core/config.py:105,141` |

**已有但 Agent 未接入的学员能力（本次可直接复用）**：
- 改期：`BookingService.reschedule_booking`（`modules/booking/service.py:565`），路由 `POST /bookings/{booking_id}/reschedule`，入参 `BookingRescheduleRequest{new_schedule_id, new_membership_card_id?, reason?}`
- 推荐会员卡：`MembershipCardService.recommend_card_for_schedule`（`:1216`），路由 `GET /membership/recommend-card`
- 消费流水：`MembershipCardService.list_transactions_for_requester`（`:1335`），路由 `GET /membership/transactions`
- 激活 / 学员解冻：`activate_card`（`:2192`）、`student_unfreeze_card`（`:1734`）
- 租户预约规则：`TenantService.get_settings` 返回 `booking_cancel_minutes / booking_advance_days / regular_min_students / regular_cancel_minutes`

## 2. 目标

让学员在小程序里通过对话完成：**查课 → 看详情/名额 → 选卡 → 预约 → 改期 → 取消 → 查流水 → 激活/解冻卡 → 问规则**；交互从纯文本升级为「结构化结果 + 人类可读确认卡片 + 下一步建议」。

不做：教师端、客服 FAQ、向量 RAG、流式输出、多 Agent、新数据库表。

## 3. 分期

### 一期：工具补齐（最高优先，约 1 周）

新增 6 个工具，全部复用现有 Service：

| 工具 | 写 | 参数（必填加 *） | 调用的 Service | 说明 |
|------|----|-----------------|---------------|------|
| `reschedule_booking` | 是 | `booking_id*`, `new_schedule_id*`, `new_membership_card_id?`, `reason?` | `BookingService.reschedule_booking` | 最高频缺口；必须走确认；`idempotency_key` 透传 |
| `get_my_card_transactions` | 否 | `card_id?`, `operation_type?`, `page?`, `page_size?` | `MembershipCardService.list_transactions_for_requester` | 只返回本人流水；传他人 card_id 由 Service 403 |
| `recommend_card_for_schedule` | 否 | `schedule_id*` | `MembershipCardService.recommend_card_for_schedule` | 返回推荐卡 + 不可用原因 |
| `get_schedule_detail` | 否 | `schedule_id*` | `ScheduleService.get_schedule_by_id` | 课程名/老师/教室/时间/容量/已约/剩余名额 |
| `get_booking_policy` | 否 | 无 | `TenantService.get_settings` | 取消截止分钟、可提前预约天数、最低开班人数 |
| `manage_my_card` | 是 | `card_id*`, `op*`(enum: activate / unfreeze) | `activate_card` / `student_unfreeze_card` | **学员不能自助冻结卡**（已确认），`op` 不含 `freeze`；如需冻结由管理员操作 |

同时：
- 规则链增加意图与关键词：`reschedule_booking`、`get_my_card_transactions`、`recommend_card_for_schedule`、`get_schedule_detail`、`get_booking_policy`；`manage_my_card` 可先只走 LLM 链或自然语言关键词（“激活卡”“解冻卡”）。
- 注意意图匹配顺序：`query_schedules` 含“时间表/什么时候/几点”等宽词，“改期/换时间”关键词要放在它之前或做更精确的匹配，避免被 `query_schedules` 抢先命中。
- `get_my_balance` 与 `get_my_cards` 已有，不重复做。

### 二期：交互升级（约 1 周）

1. **确认卡片人类可读**
   - 后端 `pending_action` 增加可选 `summary` / `display` 字段（课程名、时间、老师、卡名、剩余次数、原因），由 Runtime 在生成确认令牌时从 Service 查询后填入；不改 token 绑定内容。
   - 前端 `describePendingAction` 优先用 `display`，旧字段兜底，避免破坏兼容。
2. **结构化结果卡片**
   - `ChatResponse.data` 增加可选 `blocks: Block[]`，类型：`schedule_list`、`booking_list`、`card_list`、`card_recommendation`、`transaction_list`、`path_links`（如“去改期”“去会员卡页”）。
   - 小程序 `AiChatPanel` 按 block 类型渲染简洁卡片；无 blocks 时保持现有纯文本渲染。**不新增页面**，点击可复用已有页面（`pages/student/schedule/index`、`booking-confirm/index`、`membership/detail`）。
3. **动态快捷问题**
   - `quickActions` 从写死改为按 `blocks` / 会话状态生成，或后端在响应中返回 `suggestions: string[]`；无建议时回退现有 4 条。
4. **会话保留**
   - 进入页面改用“最近一次会话 ID”（存 storage，退出不立即清空；清空历史按钮不变），避免“刚才那节还有别的老师吗”断掉。
   - 已确认：保留范围与后端会话 TTL 一致（1 小时）；超过 TTL 自动回到新会话。

### 三期（本方案内一并做）：质量保障

- 每个新工具在 `tests/ai_eval/cases/` 增黄金用例（规则链 fake provider 回放）。
- 规则链 / LLM 链双路径测试：学员本人可调、他人数据被拒、写操作必须确认。
- 确认卡片显示字段快照测试。

## 4. 关键约束（Trae 必须遵守）

1. **分层**：工具 handler 在 `ai/mcp_server.py`（或拆到 `ai/tools/student.py`，视现有规模）只做：校验参数 → 调 Service → 返回标准结构；禁止直连 Repository、禁止写 SQL。
2. **身份**：身份只来自 `ToolContext`（`tenant_id`, `user_id`），从参数剥离 `user_id/tenant_id/card_id` 之外的归属字段；学员工具 `required_permissions` 使用 `_SELF_SERVICE_PERMISSIONS`（现有 `booking:view`），角色限制 `_STUDENT_ONLY` 或 `_READ_ROLES`（按现有工具口径）。
3. **写工具**：`is_write=True`，`required_fields` 必须写，`ActionToken` 确认后才能执行；`idempotency_key = jti` 透传 Service；失败释放幂等键（现有逻辑已支持）。
4. **不改** `users / bookings / membership_cards` 等表结构；本次不需要 Alembic 迁移。
5. **不改** `.trae/rules/`；不新增第三方依赖。
6. **兼容**：默认对话（无 blocks、无 display）与现有前端完全兼容；LLM 关闭时规则链仍可用。
7. **测试用真实 Uvicorn:8765 + PG + Redis**（沿用 `tests/conftest.py`）。

## 5. 验收总览

- 学员说“帮我把明天那节街舞改到周五”→ 规则链与 LLM 链都能列出本人预约、选择、确认后改期成功；未确认不写库。
- “我上次扣了几次课”→ 返回本人流水，传他人 card_id 被拒（403/404）。
- “约这节用什么卡？”→ 返回推荐卡和原因。
- “现在取消还来得及吗”→ 返回租户取消规则。
- 确认卡片显示课程名/时间/老师，不显示裸 ID。
- 原有 8 个工具与对话流程回归通过；新增工具全部有单测 + 集成测试 + 评测用例。

## 6. 任务索引

详细 Trae 任务见 `02-trae-tasks.md`：
- T-MA-01 ToolSpec 元数据 + 参数 Schema（先定义，统一注册）
- T-MA-02 读工具：`get_schedule_detail`、`get_booking_policy`、`get_my_card_transactions`、`recommend_card_for_schedule`
- T-MA-03 写工具：`reschedule_booking`
- T-MA-04 写工具：`manage_my_card`（activate / unfreeze）
- T-MA-05 规则链意图与关键词（含顺序）
- T-MA-06 确认卡片可读化（后端 display + 前端渲染）
- T-MA-07 结构化 blocks 响应与前端渲染（含 suggestions）
- T-MA-08 动态快捷问题 + 会话保留
- T-MA-09 测试与评测用例
