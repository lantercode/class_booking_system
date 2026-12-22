# 06 · 重要决策记录

> 审计日期：2026-12-15 ｜ 决策格式：编号 / 决策 / 理由 / 影响 / 替代方案

---

## D01：支付/订单模块保持轻量（选 B）

| 字段 | 内容 |
|------|------|
| **编号** | D01 |
| **决策** | payment/order 模块不补全，承认"机构直收会员费、系统只做课时管理"定位 |
| **理由** | 支付主链路未实现（order 只有 models，payment 只有 callback service）。对接真实支付渠道（微信/支付宝 SDK）改动量 ~1500 行 + 涉及资金安全必须充分测试。当前业务流程下机构直接收会员费是合法路径，系统只需管理课时扣次/回补，不需要在线支付闭环。 |
| **影响** | payment/service.py 保持 callback-only；order/models.py 保留但不挂载 router；未来需要在线支付时再补 |
| **替代方案** | 选 A：补全 order service + payment service + SDK 对接 + router 挂载（~1500 行，高风险，当前不做） |
| **触发条件** | 机构要求在线支付入口时再做 |

## D02：RAG Retriever 标记 deprecated（选 A）

| 字段 | 内容 |
|------|------|
| **编号** | D02 |
| **决策** | ai/rag/retriever.py 和 embedder.py 标记 deprecated，静态知识（课程介绍、规章制度）直接拼进 system prompt |
| **理由** | 当前 FAQ/规章制度量小（< 100 条），system prompt 直接硬编码更可控、零运维成本（不用 Milvus/Qdrant/pgvector）。retriever.py 里已经是硬编码 stub（返回假数据），embedder.py 只有 TODO 注释。真正需要 RAG 的场景（教师专属知识库、机构动态 FAQ）还没出现。 |
| **影响** | retriever.py / embedder.py 加 deprecated 注释；prompts.py SYSTEM_PROMPT 继续维护静态知识 |
| **替代方案** | 选 B：接入 pgvector（~200 行 + migration + embedding 调用），当前无业务收益 |
| **触发条件** | FAQ > 100 条或需要动态更新知识库时再接入 |

## D03：Agent 不接 LangChain / LlamaIndex

| 字段 | 内容 |
|------|------|
| **编号** | D03 |
| **决策** | 继续用自研 Agent Runtime（`ai/agent/`），不引入 LangChain / LlamaIndex |
| **理由** | 自研实现满足需求：Provider 抽象、SessionManager、FastMCP 四关校验、写工具不直接执行、多轮循环 + max_loops。引入 LangChain 会增加学习成本和版本冲突风险，且 LangChain 的抽象层在 Agent 可靠性（退避、幂等、租约）方面没有比我们自研的更好的开箱即用方案。 |
| **影响** | 继续维护 `ai/agent/runtime.py`、`ai/agent/loop.py` 等自研模块 |
| **替代方案** | 引入 LangChain，但当前无明确收益 |

## D04：单 API 进程 + APScheduler 启动 Worker

| 字段 | 内容 |
|------|------|
| **编号** | D04 |
| **决策** | 当前单 uvicorn 进程（无 --workers），APScheduler + JobWorker 在 API lifespan 内启动 |
| **理由** | 单实例够用。如果起多个 API 实例，每个实例启一个 Worker——JobQueue + SKIP LOCKED 天然互斥，不会重复认领。唯一问题是 Notify/SSE 用进程内 queue，多实例之间消息不互通（需要 Redis Pub/Sub 跨实例，当前单实例不需要）。 |
| **影响** | 生产部署保持单实例；未来扩多实例时 Notify 改 Redis Pub/Sub |
| **替代方案** | Worker 独立进程 + Redis Pub/Sub 跨实例，但当前无性能压力 |

## D05：OpenAI-compatible 协议但变量名用 AI_LLM_* + ARK_API_KEY

| 字段 | 内容 |
|------|------|
| **编号** | D05 |
| **决策** | 不跟随 OpenAI 生态标准命名（OPENAI_API_KEY / OPENAI_BASE_URL），保持当前 `ARK_API_KEY` + `AI_LLM_*` 前缀 |
| **理由** | 当前只用 Ark 一个供应商时，用厂商名更清晰。OpenAI SDK 官方虽然认 OPENAI_API_KEY，但我们用 httpx 直连不依赖 SDK。已做 Provider 抽象（factory.get_llm_provider(name)），加新供应商时只需新增 provider + config 字段，不改变量名。 |
| **影响** | pyproject.toml 无 openai SDK 依赖，继续用 httpx 直连 |
| **替代方案** | 切到生态标准命名（OPENAI_API_KEY）+ 加 openai SDK（~5 个依赖，当前收益不明确） |

---

## 暂缓建设事项

### S01：微服务拆分
- **暂缓理由**：18 模块单进程 + Redis Pub/Sub 跨实例够用
- **触发条件**：单 API CPU 持续 > 70% 或团队 5+ 人独立维护

### S02：Kafka / RabbitMQ
- **暂缓理由**：JobQueue + SKIP LOCKED + Redis Pub/Sub 够支撑当前吞吐量
- **触发条件**：后台任务 > 1000/s 或需要消息持久化重放

### S03：LangGraph / 自研 DAG
- **暂缓理由**：AgentLoop while 循环 + max_loops 够用，无复杂分支/并行/条件路由需求
- **触发条件**：需要多 Agent 并行协作或复杂状态机

### S04：多 Agent 运行时协作
- **暂缓理由**：Trae 客户端侧的多 Agent 是开发体验，运行时只需要意图识别 + 工具调用
- **触发条件**：需要 Agent 跨 Session 长期协作（当前无此业务需求）

### S05：Docker Compose 多实例 + Nginx upstream
- **暂缓理由**：单实例够用，多实例需要 Notify 改 Redis Pub/Sub 跨实例同步
- **触发条件**：API 实例数 > 1

### S06：SSE 流式对话
- **暂缓理由**：当前一次性 JSON 响应够用，Agent 回复短且结构化
- **触发条件**：需要打字机效果或长回复场景

### S07：前端自动化测试
- **暂缓理由**：三端前端质量尚可，手动 E2E 能覆盖
- **触发条件**：前端团队扩展到 5 人+ 或改动频率 > 每周 5 PR

### S08：数据库分表/归档 + 只读副本
- **暂缓理由**：数据量小，单节点 PG 够用
- **触发条件**：DB 数据量 > 100GB 或查询持续 > 1s

---

## 待确认事项（审计时无法核实）

| 编号 | 问题 | 当前观察 | 需要核实 |
|------|------|---------|---------|
| Q01 | 4 个全量测试失败原因 | test_ai_agent_handler（日期范围）/ test_status_check_constraints（种子数据）/ test_user_api（405） | 跑全量测试看具体 traceback |
| Q02 | main.py 限流路径 only_path_limits 设计 | 只对部分路径限流，其他路径无 per-endpoint 限流 | 是否有意为之？ |
| Q03 | Redis 持久化配置 | docker-compose 里 Redis 没开 AOF/RDB | 生产是否有持久化？ |
| Q04 | Nginx 配置 | 没找到项目内的 Nginx conf 文件（可能在 infra/ 下或者外部运维） | SSE/WebSocket upgrade 是否正确配置？ |
| Q05 | 登录失败锁定 | auth/service.py 无 failed attempts 计数 | 是否靠 Nginx fail2ban 实现？ |

---

## 已知技术债（project_rules.md 同步）

| # | 债务 | 状态 | 治理优先级 | 计划 |
|---|------|------|:----:|------|
| 1 | `PERMISSION_CHECK_BYPASS` 默认 False | ✅ 已关闭 | — | — |
| 2 | ~~`SKIP_TENANT_PATHS` 含 `/api/v1/courses` 通配~~ | ✅ **勘误：不成立**（`tenant_middleware.py:24-37` 不含 courses） | — | 真实风险转「租户 fail-open」，见 project-audit S-1/T-1 |
| 3 | `get_current_user` 黑名单检查 | ✅ 已核实（auth.py:59 已调） | — | — |
| 4 | `ai/rag/retriever.py` stub | ✅ 已标记 deprecated | — | D02 决策保持 |
| 5 | mark_done/mark_failed/mark_dead 无终态校验（已修复） | ✅ 已修复 | — | Day08-12 训练后已修复 |
| 6 | mark_* 无 Fencing Token（已修复） | ✅ 已修复 | — | 同上 |
