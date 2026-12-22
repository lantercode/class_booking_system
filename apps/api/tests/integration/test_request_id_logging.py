"""O-1 结构化日志 + request_id 贯通测试

验收标准（docs/ai-workflow/project-audit/05-trae-implementation-tasks.md TASK-P1-09）：
- AC-1：请求头带 ``X-Request-ID`` 时，响应体 ``request_id`` 与响应头原样回传该值
  （网关/前端报错可凭此检索日志）。
- AC-2：未带请求头时生成 ``req_<16 hex>``，且每次请求不同。
- AC-3：JSON 日志记录包含 ``timestamp / level / logger / message / request_id``。
- AC-4：``setup_logging`` 后 root handler 使用 JsonFormatter（INFO 不再被默认丢弃）。
- AC-5：``src/app`` 内不再有 ``print(`` 调用（日志统一走 logging）。
"""

import json
import logging
import re
from pathlib import Path

import pytest
from httpx import AsyncClient

import app.core.logging as app_logging

# 使用走统一信封（success()）的公开只读端点；health 返回裸 dict，不含 request_id
PUBLIC_PATH = "/api/v1/teachers/"
TENANT_HEADERS = {"x-tenant-slug": "dance-school"}


class TestRequestIdPropagation:
    """AC-1 / AC-2：request_id 从请求头贯通到响应体与响应头。"""

    @pytest.mark.asyncio
    async def test_echoes_incoming_request_id(self, client: AsyncClient):
        incoming = "req_0123456789abcdef"
        response = await client.get(
            PUBLIC_PATH, headers={**TENANT_HEADERS, "X-Request-ID": incoming}
        )

        assert response.status_code == 200, response.text
        assert response.headers.get("X-Request-ID") == incoming
        assert response.json()["request_id"] == incoming, (
            "响应体 request_id 必须与日志中的 request_id 一致"
        )

    @pytest.mark.asyncio
    async def test_generates_request_id_when_absent(self, client: AsyncClient):
        response = await client.get(PUBLIC_PATH, headers=TENANT_HEADERS)

        assert response.status_code == 200, response.text
        request_id = response.json()["request_id"]
        assert re.fullmatch(r"req_[0-9a-f]{16}", request_id), request_id
        assert response.headers.get("X-Request-ID") == request_id

    @pytest.mark.asyncio
    async def test_each_request_gets_distinct_id(self, client: AsyncClient):
        first = await client.get(PUBLIC_PATH, headers=TENANT_HEADERS)
        second = await client.get(PUBLIC_PATH, headers=TENANT_HEADERS)

        assert first.json()["request_id"] != second.json()["request_id"]


class TestJsonLogging:
    """AC-3 / AC-4：日志为单行 JSON 且携带 request_id。"""

    def test_json_formatter_contains_request_id(self):
        token = app_logging.request_id_ctx.set("req_feedfacefeedface")
        try:
            record = logging.LogRecord(
                name="app.test",
                level=logging.INFO,
                pathname=__file__,
                lineno=1,
                msg="hello %s",
                args=("world",),
                exc_info=None,
            )
            payload = json.loads(app_logging.JsonFormatter().format(record))
        finally:
            app_logging.request_id_ctx.reset(token)

        assert payload["level"] == "INFO"
        assert payload["logger"] == "app.test"
        assert payload["message"] == "hello world"
        assert payload["request_id"] == "req_feedfacefeedface"
        assert "timestamp" in payload

    def test_setup_logging_installs_json_formatter(self):
        app_logging.setup_logging("INFO")
        root = logging.getLogger()
        assert root.handlers, "setup_logging 必须为 root 安装 handler"
        assert any(
            isinstance(handler.formatter, app_logging.JsonFormatter)
            for handler in root.handlers
        ), "root handler 必须使用 JsonFormatter"
        assert root.level <= logging.INFO

    def test_request_id_outside_context_falls_back_to_new_id(self):
        token = app_logging.request_id_ctx.set(None)
        try:
            generated = app_logging.ensure_request_id()
        finally:
            app_logging.request_id_ctx.reset(token)

        assert re.fullmatch(r"req_[0-9a-f]{16}", generated), generated


class TestNoPrintLeft:
    """AC-5：src/app 无 print 调用。"""

    def test_no_print_calls_in_src(self):
        src_root = Path(app_logging.__file__).resolve().parents[1]
        pattern = re.compile(r"^\s*print\(")
        offenders = []
        for path in src_root.rglob("*.py"):
            for lineno, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            ):
                if pattern.match(line):
                    offenders.append(f"{path.relative_to(src_root)}:{lineno}")
        assert not offenders, f"仍存在 print 调用（应改用 logging）: {offenders}"
