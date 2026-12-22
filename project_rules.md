# Project Rules — 已知技术债务

> 本文件集中记录跨规则引用的项目级技术债务，供后续统一治理。
> 被以下规则引用：
> - `.trae/rules/security/authorization.md` §禁止 bypass
> - `.trae/rules/security/tenant-isolation.md` §多租户隔离

---

## 1. PERMISSION_CHECK_BYPASS（已迁移并默认关闭）

**位置**：`app.core.config.PERMISSION_CHECK_BYPASS`（`apps/api/src/app/core/config.py:144`）

**现状**：默认 `False`，RBAC 装饰器按真实权限校验（`core/rbac/checker.py:45` 只读该配置）。
早期文档写的 `app.modules.auth.config` 位置与"默认 True"均已过期。

**规则立场**：**不是可依赖的行为**。新代码一律按"bypass 不存在"的标准编写：
- 写/管端点必须显式 `@require_permissions`
- 不得因为"当前 bypass 关闭"而省略权限校验装饰器
- 禁止新增类似的放行开关

**后续治理**：保持 `False`；如需临时排障必须在部署后立即恢复，且不得提交打开该开关的代码。

---

## 2. ~~SKIP_TENANT_PATHS 含 `/api/v1/courses` 通配~~ ✅ 已修复

**状态**：已修复（T-1，2026-12-20 核实）

**真实实现**：`app.middleware.tenant_middleware.SKIP_TENANT_PATHS`（`tenant_middleware.py:25-38`）当前只含
`/docs`、`/redoc`、`/openapi.json`、`/uploads`、`/api/v1/common/health` 与登录/注册/refresh 等公开端点，
**已移除 `/api/v1/courses` 通配**——课程查询与业务数据一样走租户过滤。

**规则立场**：禁止为调试方便扩大跳过路径；新增跳过项必须逐条评审并写注释说明原因。

---

## 3. ~~get_current_user 未集成黑名单检查~~ ✅ 已修复

**状态**：已修复（2026-12-14 核实）

**真实实现**：
- `app.deps.auth.get_current_user` 第 59 行已调 `await is_token_blacklisted(token, redis_client)`
- `app.core.security` 提供 `add_token_to_blacklist` + `is_token_blacklisted` 完整实现
- `ENABLE_TOKEN_BLACKLIST` 配置默认 `True`（`apps/api/src/app/core/config.py:135`）
- `auth/service.py` 登出 + refresh 轮换均调黑名单写入；ASR/WebSocket、Notify/SSE 握手均调黑名单校验

**教训**：原规则内联描述与真实代码脱节，需以 `auth.py` 第 59 行 + `security.py:139` 为准。本条不再是技术债。

---

## 4. ai/rag/retriever.py 是 stub

**位置**：`app.ai.rag.retriever`

**现状**：返回硬编码的几条课程介绍，**禁止把它当作真实检索扩展业务**。

**规则立场**：Embedding/RAG 只承载静态知识（课程介绍、规则、FAQ），不用于查询实时余额/排期/预约。

**后续治理**：接入真实向量库（pgvector / Qdrant），仅承载静态知识。
