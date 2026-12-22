# 05 · Agent 升级路线图

> 前置（平台级，来自 `docs/ai-workflow/project-audit/`）：**TASK-P0-01 token 类型隔离**必须先完成；O-1 日志/request_id 建议同期。
> 复杂度：S（≤1 天）/ M（2–4 天）/ L（≥1 周）。

## 依赖总览

```mermaid
flowchart LR
  P0["平台 P0-01<br/>token 类型隔离"] --> F
  subgraph S1["第一阶段 · 工程化基础"]
    F["AG-101 ToolSpec 元数据+SceneProfile"]
    V["AG-102 Pydantic 入参校验"]
    R["AG-103 权限码授权+PII"]
    C["AG-104 确认幂等 jti"]
    RC["AG-105 规则链确认+统一审计"]
    L["AG-106 ai_llm_calls 成本记录"]
    PV["AG-107 Prompt 版本化"]
    EV["AG-108 回归评估集+confirm 集成测试"]
    CL["AG-109 清理 reliability/锁修复"]
    BS["AG-110 批量排课并发修复"]
  end
  subgraph S2["第二阶段 · 业务型 Agent"]
    AC["AG-201 智能教务"]
    AN["AG-202 指标注册表+经营分析"]
    MO["AG-203 会员运营"]
    SC["AG-204 智能排课"]
    UI["AG-205 admin-web AI 面板"]
  end
  subgraph S3["第三阶段 · 主动运营与高级能力"]
    IN["AG-301 Insights 待办中心"]
    WR["AG-302 自动周报"]
    TE["AG-303 教学反馈记录"]
    ST["AG-304 SSE 流式（视数据）"]
    VA["AG-305 动作分析可行性 PoC（可选）"]
  end
  F --> V & R
  R --> AC & AN & MO
  F --> AC
  C & RC --> SC
  BS --> SC
  AN --> WR
  MO --> IN
  AC & AN --> UI
  IN --> WR
```

## 第一阶段：Agent 工程化基础（约 2 周）

| 任务 | 内容 | 依赖 | 复杂度 | 可独立 |
|------|------|------|--------|-------|
| AG-101 | `ToolSpec` 增加 permission/scenes/risk/result_pii；`scenes.py`；`/ai/chat` 可选 `scene`（缺省 student） | 平台 P0-01 | M | — |
| AG-102 | 工具入参 Pydantic 模型化，Schema 自动生成与校验 | AG-101 | M | — |
| AG-103 | `_gate` 改为 RBAC 权限码；教师范围限制；PII 结果不落原文 | AG-101 | M | — |
| AG-104 | 确认幂等改为 jti、失败释放、独立 action 密钥 | 无 | S | ✅ |
| AG-105 | 规则链预约确认态；`execute_tool` 统一写操作审计 | 无 | S | ✅ |
| AG-106 | `ai_llm_calls` 表 + 写入 + 按租户/日聚合只读端点 | 无（迁移） | M | ✅ |
| AG-107 | Prompt 按场景拆分 + 版本号 + 写开关后缀 | 无 | S | ✅ |
| AG-108 | `tests/ai_eval` 黄金对话（fake provider 回放）+ `/ai/actions/confirm` 8765 集成测试 | 无 | M | ✅ |
| AG-109 | 删除 `ai/reliability`、空目录；会话锁 uuid + 写路径 fail-closed；续接回合写历史 | 无 | S | ✅ |
| AG-110 | `batch_create_schedules` 改 SERIALIZABLE + 重试 | 无 | S | ✅ |

**验收标准**
- 现有 student 场景行为不变（黄金对话全部通过）。
- 任一工具缺参/错类型返回 business_error；无权限码返回 403；教师无法查询他人数据。
- confirm：失败可重试、成功重放不重复写；规则链与 LLM 链写操作均有 `audit_logs`。
- 每次 LLM 调用在 `ai_llm_calls` 有一行（含 tokens、prompt_version、scene）。
- 并发批量建排期不产生重叠（集成测试）。

## 第二阶段：业务型 Agent（约 3–4 周）

| 任务 | 内容 | 依赖 | 复杂度 | 可独立 |
|------|------|------|--------|-------|
| AG-201 | 智能教务 5 工具（03 C-01）+ Scene `academic` | AG-101/102/103 | M | ✅（阶段内） |
| AG-202 | `modules/analytics` 指标注册表 8 指标 + `query_metric/list_metrics` + Scene `analytics` | AG-101/102/103 | L | ✅ |
| AG-203 | 会员风险规则查询 + 活跃度 + 草稿/发送（确认）+ Scene `member_ops` | AG-103、AG-104/105 | M | ✅ |
| AG-204 | `propose_schedule_plan` / `apply_schedule_plan` + Scene `scheduling` | AG-104/105/110 | L | — |
| AG-205 | admin-web AI 面板（场景切换、确认卡片、表格结果渲染、四态） | AG-201 或 AG-202 | M | — |

**验收标准**
- 需求中列出的教务 5 问、分析 6 问（校区对比除外，明确回复“暂不支持”）在黄金集中命中正确工具与参数。
- 指标数值与构造数据断言一致；跨租户为空；非法 metric/维度被拒；单查询 ≤3s。
- 排课：缺信息时追问；方案不含冲突；确认后原子创建；确认前资源被占时返回冲突并可重新生成。
- 会员运营：规则结果可解释（每条附触发原因）；发送前必须确认；发送写审计。

## 第三阶段：主动运营与高级智能（按需）

| 任务 | 内容 | 依赖 | 复杂度 |
|------|------|------|--------|
| AG-301 | `ai_insights` + `modules/insight` + 每日检测（会员风险、低预约、教师排课异常、预约率异常）+ 待办端点 + admin 待办页 | AG-202/203 | L |
| AG-302 | 每周经营周报（指标组合 + LLM 叙述 + 模板降级） | AG-202、AG-301 | M |
| AG-303 | `student_learning_notes`（教师文字/语音反馈，复用 ASR）+ 学员学习摘要工具 | AG-101 | M |
| AG-304 | `/ai/chat/stream` SSE（仅当分析类回答 P95 >5s 或有用户反馈） | AG-205 | M |
| AG-305 | 动作分析可行性 PoC（离线评估姿态估计在舞蹈视频上的效果；不进生产） | 产品决策 | L |

**验收标准**
- 检测任务按租户隔离、幂等（同一 dedupe_key 不重复）、单租户失败不影响其他租户。
- insight 可确认/忽略/完成，状态流转有审计。
- 周报在 LLM 不可用时仍按模板发出。

## 建议执行顺序

1. 平台 P0-01（若尚未完成）
2. 可并行：AG-104、AG-105、AG-106、AG-107、AG-108、AG-109、AG-110
3. AG-101 → AG-102 → AG-103
4. AG-201（最快见效）∥ AG-202
5. AG-205 → AG-203 → AG-204
6. 第三阶段按业务反馈启动
