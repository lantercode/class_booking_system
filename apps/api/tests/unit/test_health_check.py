"""O-2 健康检查测试

验收标准（05-trae-implementation-tasks.md TASK-P1-10）：
- AC-1：DB 与 Redis 均可用 → 200 + ``status=healthy``。
- AC-2：DB 探测失败 → 503（不能返回 200 的假健康）。
- AC-3：Redis 探测失败 → 503。
- AC-4：响应体只含状态字符串，不泄露异常细节。
"""

import pytest
from fastapi import HTTPException
from httpx import AsyncClient

from app.modules.common.router import health


class _OkDB:
    async def execute(self, *args, **kwargs):
        return None


class _FailDB:
    async def execute(self, *args, **kwargs):
        raise ConnectionError("db down: postgresql://secret-host:5432/app")


class _OkRedis:
    async def ping(self):
        return True


class _FailRedis:
    async def ping(self):
        raise ConnectionError("redis down: redis://secret-host:6379")


class TestHealthEndpoint:
    async def test_all_dependencies_healthy(self):
        payload = await health(db=_OkDB(), redis_client=_OkRedis())

        assert payload["status"] == "healthy"
        assert payload["database"] == "connected"
        assert payload["redis"] == "connected"

    async def test_database_down_returns_503(self):
        with pytest.raises(HTTPException) as exc_info:
            await health(db=_FailDB(), redis_client=_OkRedis())

        assert exc_info.value.status_code == 503
        detail = exc_info.value.detail
        assert detail["database"] == "disconnected"
        assert detail["status"] == "unhealthy"
        assert "secret-host" not in str(detail)

    async def test_redis_down_returns_503(self):
        with pytest.raises(HTTPException) as exc_info:
            await health(db=_OkDB(), redis_client=_FailRedis())

        assert exc_info.value.status_code == 503
        assert exc_info.value.detail["redis"] == "disconnected"

    @pytest.mark.asyncio
    async def test_live_server_health_is_200(self, client: AsyncClient):
        response = await client.get("/api/v1/common/health")

        assert response.status_code == 200, response.text
        assert response.json()["status"] == "healthy"
