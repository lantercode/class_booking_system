# Project Rules — 已知技术债务

> 本文件集中记录跨规则引用的项目级技术债务，供后续统一治理。
> 被以下规则引用：
> - `.trae/rules/security/authorization.md` §禁止 bypass
> - `.trae/rules/security/tenant-isolation.md` §多租户隔离

---

## 1. PERMISSION_CHECK_BYPASS（auth 模块）

**位置**：`app.modules.auth.config.PERMISSION_CHECK_BYPASS`

**现状**：当前默认为 `True`，所有端点跳过 RBAC 装饰器校验。

**规则立场**：**不是可依赖的行为**。新代码一律按"bypass 不存在"的标准编写：
- 写/管端点必须显式 `@require_permissions`
- 不得因为"当前 bypass"而省略权限校验装饰器
- 禁止新增类似的放行开关

**后续治理**：改为 `False`，逐个端点 verify RBAC 覆盖。

---

## 2. SKIP_TENANT_PATHS 含 `/api/v1/courses` 通配

**位置**：`app.middleware.tenant_middleware.SKIP_TENANT_PATHS`

**现状**：`/api/v1/courses` 被通配跳过租户识别，所有租户共享同一课程列表。

**规则立场**：禁止为调试方便扩大跳过路径；新代码不得效仿。

**后续治理**：确认课程是否应该租户隔离 → 若是则移除通配 → 迁移种子 → 验证生产数据。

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
