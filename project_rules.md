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

## 3. get_current_user 未集成黑名单检查

**位置**：`app.deps.auth.get_current_user`

**现状**：仅验签 + 解析 JWT 主体；**未**查 Redis `blacklist:{jti}`。

**风险**：用户登出后旧 token 在 TTL 内仍可使用，刷新令牌轮换期间 jti 黑名单不生效。

**规则立场**：新增认证逻辑必须理解此缺陷，登出/轮换的黑名单验证不应依赖 `get_current_user` 之外的旁路。

**后续治理**：在 `get_current_user` 内加 Redis 黑名单查询。

---

## 4. ai/rag/retriever.py 是 stub

**位置**：`app.ai.rag.retriever`

**现状**：返回硬编码的几条课程介绍，**禁止把它当作真实检索扩展业务**。

**规则立场**：Embedding/RAG 只承载静态知识（课程介绍、规则、FAQ），不用于查询实时余额/排期/预约。

**后续治理**：接入真实向量库（pgvector / Qdrant），仅承载静态知识。
