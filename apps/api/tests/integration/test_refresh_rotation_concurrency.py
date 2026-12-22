"""F-1 refresh_token 轮换原子性测试（并发）

问题（docs/ai-workflow/project-audit/02-technical-audit.md F-1）：
``AuthService.refresh_token`` 是 check-then-act——
先 ``is_token_blacklisted()`` 查询、再 ``add_token_to_blacklist()`` 写入。
同一 refresh_token 的多个并发请求可以同时通过"未使用"检查，
各自签发一套新 token，破坏"一次性使用"的轮换语义。

验收标准（修复后固化）：
- AC-1：同一 refresh_token 并发 N 次刷新，**恰好 1 次成功**（200），其余 401。
- AC-2：成功响应签发的 refresh_token 与旧的不同，且只能再被使用一次。
- AC-3：并发失败请求不会影响胜出者签发的 token 可用性。

本用例在修复前应为红灯（多个 200），修复后转绿。
"""

import asyncio
import random
import time

import pytest
from httpx import AsyncClient

CONCURRENT_ROUNDS = 3
CONCURRENT_REQUESTS = 5


def generate_unique_phone() -> str:
    """生成唯一手机号（11 位，匹配 ^1[3-9]\\d{9}$）。"""
    timestamp = str(int(time.time() * 1000) % 10000).zfill(4)
    random_num = str(random.randint(1000, 9999))
    return f"139{timestamp}{random_num}"


async def _register_and_get_refresh_token(client: AsyncClient) -> str:
    payload = {
        "tenant_slug": "dance-school",
        "phone": generate_unique_phone(),
        "password": "Test@123456",
        "verify_code": "123456",
        "nickname": "F1并发测试",
    }
    response = await client.post("/api/v1/auth/register", json=payload)
    body = response.json()
    assert body.get("code") == 0, f"注册失败: {response.text}"
    return body["data"]["refresh_token"]


async def _refresh(client: AsyncClient, refresh_token: str):
    return await client.post(
        "/api/v1/auth/refresh-token",
        json={"refresh_token": refresh_token},
    )


class TestRefreshTokenRotationConcurrency:
    """AC-1/AC-3：并发刷新必须只有一个赢家，且不使用 SKIP/乐观放行。"""

    @pytest.mark.asyncio
    async def test_concurrent_refresh_exactly_one_succeeds(self, client: AsyncClient):
        """同一 refresh_token 并发 5 次，恰好 1 次成功。"""
        for round_index in range(CONCURRENT_ROUNDS):
            refresh_token = await _register_and_get_refresh_token(client)

            responses = await asyncio.gather(
                *[
                    _refresh(client, refresh_token)
                    for _ in range(CONCURRENT_REQUESTS)
                ]
            )

            statuses = [response.status_code for response in responses]
            succeeded = [
                response for response in responses if response.status_code == 200
            ]
            assert len(succeeded) == 1, (
                f"第 {round_index + 1} 轮：并发刷新应当只有 1 个成功，"
                f"实际 {len(succeeded)} 个成功（轮换不是原子的）。状态码: {statuses}"
            )
            for response in responses:
                if response.status_code != 200:
                    assert response.status_code == 401, (
                        f"第 {round_index + 1} 轮：失败请求应返回 401，"
                        f"实际 {response.status_code}: {response.text}"
                    )

    @pytest.mark.asyncio
    async def test_winner_token_remains_usable_after_concurrent_failures(
        self, client: AsyncClient
    ):
        """AC-2/AC-3：胜出者签发的 refresh_token 可再用一次，之后失效。"""
        refresh_token = await _register_and_get_refresh_token(client)

        responses = await asyncio.gather(
            *[
                _refresh(client, refresh_token)
                for _ in range(CONCURRENT_REQUESTS)
            ]
        )
        winners = [r for r in responses if r.status_code == 200]
        assert len(winners) == 1, (
            f"并发刷新应当只有 1 个成功，实际 {len(winners)} 个成功"
        )

        new_refresh_token = winners[0].json()["data"]["refresh_token"]
        assert new_refresh_token != refresh_token, "刷新后必须生成新的 refresh_token"

        # 胜出者的新 token 必须仍然可用（不能被并发失败请求误加入黑名单）
        second = await _refresh(client, new_refresh_token)
        assert second.status_code == 200, (
            f"胜出者签发的 refresh_token 应可用一次，实际 {second.status_code}: "
            f"{second.text}"
        )

        # 再使用一次必须失效
        third = await _refresh(client, new_refresh_token)
        assert third.status_code == 401, (
            f"新 refresh_token 二次使用必须失效，实际 {third.status_code}"
        )
