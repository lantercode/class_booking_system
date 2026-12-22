"""O-3 Redis 故障语义测试

问题（docs/ai-workflow/project-audit/02-technical-audit.md 维度二「Redis 依赖」）：
``deps/auth.py`` 的 ``get_redis_client`` 在 Redis 不可用时抛 ``AuthException``（401），
把"基础设施故障"错误地表达成"用户未登录"：
- 前端拦截器只认 401 → 清除登录态并跳转登录页，Redis 抖动一次就把所有人踢下线；
- 异常文本里拼接了 ``type(e).__name__ - e``，向客户端泄露内部错误细节。

同时，请求中途 Redis 断开（黑名单查询抛 ConnectionError）时没有兜底，
会以未捕获异常返回 500。

验收标准（修复后固化）：
- AC-1：Redis 首次连接失败 → HTTP 503 + 响应体 code=503（不是 401）。
- AC-2：请求处理途中 Redis 断开 → 503（不是 500），且不泄露内部异常细节。
- AC-3：错误消息不包含 ``ConnectionError``、``redis://``、主机端口等内部信息。
- AC-4：Redis 恢复后登录态请求重新正常（故障不粘滞）。
"""

import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from app.core.exceptions import DanceSaasException
from app.deps import auth as auth_deps

settings = get_settings()

INTERNAL_LEAK_MARKERS = ("ConnectionError", "redis://", "127.0.0.1", "Traceback", "asyncpg")


class BrokenRedis:
    """模拟"已建立连接但对话失败"的 Redis 客户端。"""

    def __init__(self, error: Exception | None = None):
        self.error = error or ConnectionError("redis connection lost")

    def __getattr__(self, name):
        async def _raise(*args, **kwargs):
            raise self.error

        return _raise


async def _register_and_get_token(client: AsyncClient) -> str:
    import random
    import time

    timestamp = str(int(time.time() * 1000) % 10000).zfill(4)
    phone = f"138{timestamp}{random.randint(1000, 9999)}"
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "tenant_slug": "dance-school",
            "phone": phone,
            "password": "Test@123456",
            "verify_code": "123456",
            "nickname": "O3故障测试",
        },
    )
    body = response.json()
    assert body.get("code") == 0, f"注册失败: {response.text}"
    return body["data"]["access_token"]


def _assert_no_internal_leak(payload: dict) -> None:
    text = str(payload)
    for marker in INTERNAL_LEAK_MARKERS:
        assert marker not in text, f"错误响应泄露内部信息: {marker} in {text}"


class TestRedisOutage:
    """AC-1/AC-2：Redis 故障必须表达为 503，而非 401/500。"""

    @pytest.mark.asyncio
    async def test_redis_lost_mid_request_returns_503(self, client: AsyncClient):
        """AC-2：请求途中 Redis 断开 → 503。"""
        access_token = await _register_and_get_token(client)

        real_client = auth_deps._redis_client
        auth_deps._redis_client = BrokenRedis()
        try:
            response = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        finally:
            auth_deps._redis_client = real_client

        assert response.status_code == 503, (
            f"Redis 中途故障应返回 503（基础设施不可用），实际 {response.status_code}: "
            f"{response.text[:200]}"
        )
        assert response.json().get("code") == 503

    @pytest.mark.asyncio
    async def test_redis_connect_failure_returns_503(self, client: AsyncClient, monkeypatch):
        """AC-1：Redis 首次连接失败 → 503（当前实现错误地返回 401）。"""
        access_token = await _register_and_get_token(client)

        real_client = auth_deps._redis_client
        auth_deps._redis_client = None

        def _boom(cls, *args, **kwargs):
            raise ConnectionError("Error connecting to redis")

        monkeypatch.setattr("redis.asyncio.Redis.from_url", classmethod(_boom))
        try:
            response = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        finally:
            auth_deps._redis_client = real_client
            monkeypatch.undo()

        assert response.status_code == 503, (
            f"Redis 连接失败应返回 503，不能返回 401（会把用户踢下线）。"
            f"实际 {response.status_code}: {response.text[:200]}"
        )
        payload = response.json()
        assert payload.get("code") == 503
        _assert_no_internal_leak(payload)

    @pytest.mark.asyncio
    async def test_redis_failure_message_has_no_internal_details(self, client: AsyncClient):
        """AC-3：错误消息不泄露内部异常细节。"""
        access_token = await _register_and_get_token(client)

        real_client = auth_deps._redis_client
        auth_deps._redis_client = BrokenRedis(ConnectionError("redis://secret-host:6379 refused"))
        try:
            response = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        finally:
            auth_deps._redis_client = real_client

        _assert_no_internal_leak(response.json())

    @pytest.mark.asyncio
    async def test_redis_recovery_restores_normal_requests(self, client: AsyncClient):
        """AC-4：故障不粘滞，Redis 恢复后登录态请求正常。"""
        access_token = await _register_and_get_token(client)

        real_client = auth_deps._redis_client
        auth_deps._redis_client = BrokenRedis()
        try:
            down = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            assert down.status_code == 503
        finally:
            auth_deps._redis_client = real_client

        recovered = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert recovered.status_code == 200, (
            f"Redis 恢复后应恢复正常，实际 {recovered.status_code}: {recovered.text[:200]}"
        )

    async def test_get_redis_client_raises_service_unavailable(self, monkeypatch):
        """AC-1（依赖层）：连接失败抛出的异常码必须是 503，且不携带异常原文。"""
        real_client = auth_deps._redis_client
        auth_deps._redis_client = None

        def _boom(cls, *args, **kwargs):
            raise ConnectionError("Error connecting to redis: 127.0.0.1:6379")

        monkeypatch.setattr("redis.asyncio.Redis.from_url", classmethod(_boom))
        try:
            with pytest.raises(DanceSaasException) as exc_info:
                await auth_deps.get_redis_client()
        finally:
            auth_deps._redis_client = real_client
            monkeypatch.undo()

        assert exc_info.value.code == 503, (
            f"Redis 连接失败应抛 code=503，实际 code={exc_info.value.code}（{type(exc_info.value).__name__}）"
        )
        for marker in INTERNAL_LEAK_MARKERS:
            assert marker not in exc_info.value.msg, (
                f"异常消息泄露内部信息: {marker} -> {exc_info.value.msg}"
            )
