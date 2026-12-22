"""
S-1 / TASK-P0-01 · Token 类型混淆漏洞复现测试

漏洞描述（已由代码复核验证成立）：
  - access token 不写入 ``type`` 字段，refresh token 写入 ``type="refresh"``。
  - ``decode_token`` 不校验 ``type``，``get_current_user`` 解码后直接
    ``set_tenant_id(payload.get("tenant_id"))``。
  - refresh token payload 只有 ``user_id``，没有 ``tenant_id`` → 租户被置空。
  - ``tenant_query.py`` 与 ``schedule.repository.py`` 在 ``tenant_id`` 为空时
    都采取 fail-open（跳过租户过滤）。
  - ``GET /api/v1/schedules`` 没有 ``@require_permissions`` 装饰器，只依赖
    ``get_current_user``。因此 refresh token 可以当 access token 使用，
    并且绕过租户隔离拿到全部排期数据。

同时 ``refresh_token`` service 也不校验 ``type``，access token 可以当
refresh token 换取新令牌对，导致令牌无限续期。

本测试在**修复前应全部失败**（红），修复后全部通过（绿）。
"""

from httpx import AsyncClient

# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

STUDENT_PHONE = "13900139001"
STUDENT_PASSWORD = "Test@123456"
TENANT_SLUG = "dance-school"


async def _login(client: AsyncClient, *, phone: str, password: str, tenant_slug: str):
    """登录并返回 (access_token, refresh_token, user_id)"""
    resp = await client.post(
        "/api/v1/auth/login",
        json={"tenant_slug": tenant_slug, "phone": phone, "password": password},
    )
    assert resp.status_code == 200, f"登录失败: {resp.status_code} {resp.text}"
    data = resp.json()["data"]
    return data["access_token"], data["refresh_token"], data["user"]["id"]

class TestTokenTypeConfusion:
    """S-1 / TASK-P0-01：refresh token 可当 access token 使用"""

    async def test_refresh_token_as_access_token_on_schedule_list(
        self, client: AsyncClient
    ):
        """
        用 refresh token 作为 Bearer 访问 ``GET /api/v1/schedules``。

        - 修复前：服务器把 refresh token 当成 access token 解，
          tenant_id 被置为 None，ORM 与 repository 都 fail-open，
          返回 200 且 data 非空。本用例会**失败**（assert 401 实际得到 200）。
        - 修复后：服务器校验 token type 为 "access"，不建立任何
          用户/租户上下文，返回 401。本用例**通过**。
        """
        _access, refresh, _uid = await _login(
            client,
            phone=STUDENT_PHONE,
            password=STUDENT_PASSWORD,
            tenant_slug=TENANT_SLUG,
        )

        # 故意用 refresh token 作为 Authorization
        resp = await client.get(
            "/api/v1/schedules",
            headers={
                "Authorization": f"Bearer {refresh}",
                "x-tenant-slug": TENANT_SLUG,
            },
        )

        # —— 这条断言就是漏洞的"红灯"——
        # 修复前 status_code == 200 且 data 非空 → 本测试失败
        # 修复后 status_code == 401 → 本测试通过
        assert resp.status_code == 401, (
            f"漏洞存在：refresh token 被当作 access token 接受，"
            f"status_code={resp.status_code}，响应={resp.text[:200]}"
        )

    async def test_access_token_as_refresh_token(self, client: AsyncClient):
        """
        用 access token 调用 ``POST /api/v1/auth/refresh-token``。

        - 修复前：service 不校验 ``type``，access token 被当成 refresh
          token 解码并换取新令牌对 → 返回 200。本用例会**失败**。
        - 修复后：service 校验 ``type == "refresh"``，拒绝 access token
          → 返回 401。本用例**通过**。
        """
        access, _refresh, _uid = await _login(
            client,
            phone=STUDENT_PHONE,
            password=STUDENT_PASSWORD,
            tenant_slug=TENANT_SLUG,
        )

        # 故意把 access token 当 refresh token 传
        resp = await client.post(
            "/api/v1/auth/refresh-token",
            headers={"x-tenant-slug": TENANT_SLUG},
            json={"refresh_token": access},
        )

        assert resp.status_code == 401, (
            f"漏洞存在：access token 被当作 refresh token 接受，"
            f"status_code={resp.status_code}，响应={resp.text[:200]}"
        )
