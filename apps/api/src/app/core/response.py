"""统一响应包装 - 所有 API 返回 { code, data, msg, request_id }."""

from typing import Any, TypeVar

from pydantic import BaseModel, Field

from app.core.logging import ensure_request_id

T = TypeVar("T")


def _current_request_id() -> str:
    """O-1：响应体 request_id 必须与日志中的 request_id 一致。

    不在请求上下文（后台任务/脚本直接调用）时兜底生成，保证字段非空。
    """
    return ensure_request_id()


class StandardResponse[T](BaseModel):
    code: int = 0
    data: T | None = None
    msg: str = "ok"
    request_id: str = Field(default_factory=_current_request_id)


def success(data: Any = None, msg: str = "ok") -> dict:
    return {
        "code": 0,
        "data": data,
        "msg": msg,
        "request_id": _current_request_id(),
    }


def fail(code: int, msg: str, errors: list[dict] | None = None) -> dict:
    return {
        "code": code,
        "data": None,
        "msg": msg,
        "request_id": _current_request_id(),
        **({"errors": errors} if errors else {}),
    }
