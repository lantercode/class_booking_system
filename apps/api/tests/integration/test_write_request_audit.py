"""E-6：管理端写操作通用审计（audit_logs）集成测试。

覆盖：
- 管理端写请求（POST）产生且仅产生 1 条 audit_logs（含 tenant/user/method/path/
  status_code/request_id/耗时）
- 读请求（GET）不产生审计
- 排除路径（/api/v1/auth 等）不产生审计
- 审计写入失败只记 warning，不影响主请求（业务仍成功）

运行方式：
    cd apps/api
    TEST_DATABASE_URL=postgresql+asyncpg://dance:dance_dev_pass@localhost:5432/dance_saas_test \
        PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_write_request_audit.py -q
"""

import asyncio
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.core.tenant_context import set_tenant_id
from app.modules.course.models import CourseType
from app.modules.notification.models import AuditLog
from app.modules.user.models import User
from tests.membership_support import (
    BASE,
    SUPER_ADMIN,
    db_factory,
    get_seed_ids,
    headers,
    login,
)

COURSE_TYPES_PATH = "/api/v1/courses/types"
HTTP_AUDIT_ACTION = "http.post"


@pytest.fixture(scope="function")
async def env():
    async with db_factory() as factory:
        ids = await get_seed_ids(factory)
        async with factory() as session:
            set_tenant_id(ids["tenant_id"])
            admin = (
                await session.execute(
                    select(User).where(User.phone == SUPER_ADMIN["phone"])
                )
            ).scalar_one()
            ids["admin_id"] = admin.id
        yield factory, ids


async def _http_audits(factory, tenant_id: int, admin_id: int) -> list[AuditLog]:
    async with factory() as session:
        set_tenant_id(tenant_id)
        return list(
            (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.tenant_id == tenant_id,
                        AuditLog.user_id == admin_id,
                        AuditLog.target_type == "http_request",
                    )
                )
            )
            .scalars()
            .all()
        )


async def _wait_http_audits(
    factory, tenant_id: int, admin_id: int, *, expected: int, timeout: float = 3.0
) -> list[AuditLog]:
    """审计是响应后写入，轮询等待（最多 timeout 秒）。"""
    deadline = asyncio.get_event_loop().time() + timeout
    rows: list[AuditLog] = []
    while asyncio.get_event_loop().time() < deadline:
        rows = await _http_audits(factory, tenant_id, admin_id)
        if len(rows) >= expected:
            return rows
        await asyncio.sleep(0.05)
    return rows


async def _cleanup(
    factory, tenant_id: int, admin_id: int, code: str | None = None
) -> None:
    """清理本次用例产生的通用审计行（以及可选的课程类型）。"""
    async with factory() as session:
        set_tenant_id(tenant_id)
        await session.execute(
            delete(AuditLog).where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.user_id == admin_id,
                AuditLog.target_type == "http_request",
            )
        )
        if code:
            await session.execute(
                delete(CourseType).where(
                    CourseType.tenant_id == tenant_id, CourseType.code == code
                )
            )
        await session.commit()


@pytest.mark.asyncio
async def test_admin_write_request_creates_single_audit(client: AsyncClient, env):
    """管理端 POST 写请求：产生 1 条 http.post 审计，字段完整。"""
    factory, ids = env
    token = await login(client, SUPER_ADMIN)
    code = f"audit-{uuid4().hex[:8]}"

    try:
        resp = await client.post(
            f"{BASE}/courses/types",
            json={"name": "E-6 审计测试类型", "code": code},
            headers=headers(token),
        )
        assert resp.status_code == 201, resp.text
        request_id = resp.headers.get("X-Request-ID")
        assert request_id, "响应必须回写 X-Request-ID（O-1）"

        rows = await _wait_http_audits(
            factory, ids["tenant_id"], ids["admin_id"], expected=1
        )
        # 按本次请求的 request_id 精确匹配并轮询等待：同一路径可能被其他用例写过，
        # 只统计本条请求产生的审计，避免跨用例污染与竞态。
        deadline = asyncio.get_event_loop().time() + 3.0
        matched = [
            row for row in rows if (row.payload or {}).get("request_id") == request_id
        ]
        while not matched and asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.05)
            rows = await _http_audits(factory, ids["tenant_id"], ids["admin_id"])
            matched = [
                row
                for row in rows
                if (row.payload or {}).get("request_id") == request_id
            ]
        assert len(matched) == 1, f"写请求应只有 1 条审计，实际: {len(matched)} 条"

        audit = matched[0]
        assert audit.action == HTTP_AUDIT_ACTION
        payload = audit.payload or {}
        assert payload["status_code"] == 201
        assert payload["request_id"], "审计必须带 request_id 以便与日志串联"
        assert payload["elapsed_ms"] >= 0
    finally:
        await _cleanup(factory, ids["tenant_id"], ids["admin_id"], code)


@pytest.mark.asyncio
async def test_read_request_creates_no_audit(client: AsyncClient, env):
    """读请求不产生审计行。"""
    factory, ids = env
    token = await login(client, SUPER_ADMIN)

    try:
        before = len(await _http_audits(factory, ids["tenant_id"], ids["admin_id"]))
        resp = await client.get(COURSE_TYPES_PATH, headers=headers(token))
        assert resp.status_code == 200, resp.text
        await asyncio.sleep(0.4)  # 给响应后审计留出执行窗口

        after = len(await _http_audits(factory, ids["tenant_id"], ids["admin_id"]))
        assert after == before, "GET 请求不应产生审计"
    finally:
        await _cleanup(factory, ids["tenant_id"], ids["admin_id"], "")


@pytest.mark.asyncio
async def test_excluded_prefix_is_not_audited(client: AsyncClient, env):
    """/api/v1/auth 属于排除路径：登录（POST）不产生 http.post 审计。"""
    factory, ids = env

    try:
        await login(client, SUPER_ADMIN)  # POST /api/v1/auth/login
        await asyncio.sleep(0.4)

        rows = await _http_audits(factory, ids["tenant_id"], ids["admin_id"])
        assert not [
            row
            for row in rows
            if (row.payload or {}).get("path", "").startswith("/api/v1/auth")
        ], "登录等排除路径不应产生通用审计"
    finally:
        await _cleanup(factory, ids["tenant_id"], ids["admin_id"], "")


@pytest.mark.asyncio
async def test_audit_write_failure_does_not_break_request(
    client: AsyncClient, env, monkeypatch
):
    """审计落库异常只记 warning，主请求仍成功。"""
    factory, ids = env
    token = await login(client, SUPER_ADMIN)
    code = f"audit-boom-{uuid4().hex[:8]}"

    async def _boom(*args, **kwargs):
        raise RuntimeError("audit sink down")

    monkeypatch.setattr("app.middleware.audit_log.record_audit", _boom)

    try:
        resp = await client.post(
            f"{BASE}/courses/types",
            json={"name": "E-6 审计失败测试类型", "code": code},
            headers=headers(token),
        )
        assert resp.status_code == 201, resp.text
        await asyncio.sleep(0.4)

        rows = await _http_audits(factory, ids["tenant_id"], ids["admin_id"])
        assert not [
            row
            for row in rows
            if (row.payload or {}).get("path") == COURSE_TYPES_PATH
        ], "审计写入失败时不应落库（但也不应影响主请求）"
    finally:
        await _cleanup(factory, ids["tenant_id"], ids["admin_id"], code)
