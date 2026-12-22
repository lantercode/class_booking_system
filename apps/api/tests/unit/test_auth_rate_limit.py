"""S-3 认证接口 IP 限流测试

验收标准（05-trae-implementation-tasks.md TASK-P1-06）：
- AC-1：同一 IP 超过阈值后返回 429，并带 ``Retry-After`` 头。
- AC-2：不同 IP（``X-Forwarded-For``）各自独立计数，互不影响。
- AC-3：``limit <= 0`` 显式关闭该路径限流（测试环境使用）。
- AC-4：未配置限流的路径不受影响（``only_path_limits=True``）。

说明：直接构造中间件 + 内存后端，不依赖 Redis，也不受测试套件登录流量影响。
"""

from fastapi import FastAPI
from starlette.testclient import TestClient

from app.middleware.rate_limiter import RateLimiterMiddleware


def _build_app(limit: int, window: int = 60) -> FastAPI:
    inner = FastAPI()

    @inner.post("/api/v1/auth/login")
    async def login() -> dict:  # pragma: no cover - 仅作为下游桩
        return {"code": 0, "msg": "ok"}

    @inner.get("/api/v1/courses")
    async def courses() -> dict:  # pragma: no cover
        return {"code": 0, "msg": "ok"}

    inner.add_middleware(
        RateLimiterMiddleware,
        limit=100,
        window=window,
        only_path_limits=True,
        path_limits={"/api/v1/auth/login": (limit, window)},
    )
    return inner


class TestAuthRateLimit:
    def test_exceeding_limit_returns_429(self):
        client = TestClient(_build_app(limit=2))

        assert client.post("/api/v1/auth/login").status_code == 200
        assert client.post("/api/v1/auth/login").status_code == 200

        blocked = client.post("/api/v1/auth/login")
        assert blocked.status_code == 429
        assert blocked.json()["code"] == 429
        assert int(blocked.headers["Retry-After"]) >= 1
        assert blocked.headers["X-RateLimit-Remaining"] == "0"

    def test_different_forwarded_ip_has_separate_bucket(self):
        client = TestClient(_build_app(limit=1))

        first = client.post(
            "/api/v1/auth/login", headers={"X-Forwarded-For": "203.0.113.10"}
        )
        assert first.status_code == 200

        same_ip = client.post(
            "/api/v1/auth/login", headers={"X-Forwarded-For": "203.0.113.10"}
        )
        assert same_ip.status_code == 429

        other_ip = client.post(
            "/api/v1/auth/login", headers={"X-Forwarded-For": "198.51.100.7"}
        )
        assert other_ip.status_code == 200, "不同客户端 IP 必须使用独立计数"

    def test_zero_limit_disables_rate_limiting(self):
        client = TestClient(_build_app(limit=0))

        for _ in range(5):
            assert client.post("/api/v1/auth/login").status_code == 200

    def test_unlisted_path_not_limited(self):
        client = TestClient(_build_app(limit=1))

        assert client.post("/api/v1/auth/login").status_code == 200
        assert client.post("/api/v1/auth/login").status_code == 429
        # 未在 path_limits 中声明的路径不受影响
        assert client.get("/api/v1/courses").status_code == 200
