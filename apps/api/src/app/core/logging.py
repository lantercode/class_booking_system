"""结构化日志与 request_id 贯通（O-1）

设计要点：
- 每条日志一行 JSON：``timestamp / level / logger / message / request_id``，
  可直接被 Loki / ELK / CloudWatch 采集，不再依赖人工解析文本。
- ``request_id`` 由 ``RequestIDMiddleware`` 优先取请求头 ``X-Request-ID``，
  否则生成 ``req_<16 hex>``；通过 ContextVar 同时供日志、响应体、返回头使用，
  做到"一个请求的所有日志 + 客户端看到的 id"完全一致。
- 日志配置幂等，可在应用导入期调用一次；``logging.json`` 为 uvicorn
  ``--log-config`` 使用的同一份配置，避免两套格式不一致。
"""

import json
import logging
import logging.config
import os
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

REQUEST_ID_HEADER = "x-request-id"
REQUEST_ID_RESPONSE_HEADER = "X-Request-ID"

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)


def new_request_id() -> str:
    """生成新的请求 ID（与响应体 request_id 同格式）。"""
    return f"req_{uuid4().hex[:16]}"


def set_request_id(value: str | None) -> None:
    request_id_ctx.set(value)


def get_request_id() -> str | None:
    return request_id_ctx.get()


def ensure_request_id() -> str:
    """返回当前请求 ID；不在请求上下文时生成一个（保证响应体字段非空）。"""
    current = request_id_ctx.get()
    if current:
        return current
    return new_request_id()


class JsonFormatter(logging.Formatter):
    """把 LogRecord 序列化为单行 JSON。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": get_request_id(),
        }
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(extra_fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def build_logging_config(level: str = "INFO") -> dict[str, Any]:
    """构造 dictConfig（与 logging.json 保持一致）。"""
    level = level.upper()
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "json": {"()": "app.core.logging.JsonFormatter"},
        },
        "handlers": {
            "default": {
                "class": "logging.StreamHandler",
                "formatter": "json",
                "stream": "ext://sys.stdout",
            },
        },
        "root": {"level": level, "handlers": ["default"]},
        "loggers": {
            # uvicorn 自带 logger 默认不传播且用文本格式，这里统一改成 JSON
            "uvicorn": {"level": level, "handlers": ["default"], "propagate": False},
            "uvicorn.error": {"level": level, "handlers": ["default"], "propagate": False},
            "uvicorn.access": {"level": level, "handlers": ["default"], "propagate": False},
            # 降噪：连接池/调度器的 DEBUG 在 INFO 下不输出
            "sqlalchemy.engine": {"level": "WARNING", "propagate": True},
            "apscheduler": {"level": "WARNING", "propagate": True},
            "httpx": {"level": "WARNING", "propagate": True},
        },
    }


def setup_logging(level: str | None = None) -> None:
    """应用日志初始化（幂等）。

    Args:
        level: 日志级别；缺省取环境变量 ``LOG_LEVEL``，再缺省 INFO。
    """
    resolved = (level or os.getenv("LOG_LEVEL") or "INFO").upper()
    config = build_logging_config(resolved)
    logging.config.dictConfig(config)

    # 测试环境不要污染第三方库日志（pytest 自己接管输出）
    if os.getenv("PYTEST_CURRENT_TEST"):
        logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


class RequestIDMiddleware:
    """纯 ASGI 中间件：为每个请求建立 request_id 上下文并回写响应头。

    - 入站：优先使用客户端/网关传入的 ``X-Request-ID``（便于跨服务串联），否则生成；
    - 出站：在响应头回写 ``X-Request-ID``，客户端报错时可凭此检索日志；
    - 结束时重置 ContextVar，避免污染同进程后续任务。
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        incoming_id = ""
        for name, value in scope.get("headers") or []:
            if name == b"x-request-id":
                incoming_id = value.decode("latin-1").strip()
                break

        request_id = incoming_id or new_request_id()
        token = request_id_ctx.set(request_id)

        async def send_with_request_id(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append(
                    (REQUEST_ID_RESPONSE_HEADER.lower().encode(), request_id.encode("latin-1"))
                )
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            request_id_ctx.reset(token)


def install_logging_from_file(path: str | Path | None = None) -> None:
    """加载 logging.json（供需要显式加载文件的场景使用）。"""
    config_path = Path(path) if path else Path(__file__).resolve().parents[3] / "logging.json"
    if not config_path.exists():
        setup_logging()
        return
    with config_path.open("r", encoding="utf-8") as fh:
        logging.config.dictConfig(json.load(fh))
