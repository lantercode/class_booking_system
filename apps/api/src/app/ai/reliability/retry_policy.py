"""练习 5：异常分类与退避。

目标：把异常分成可重试/不可重试/未知，计算指数退避延迟，决定是否重试。
"""

from __future__ import annotations

import asyncio
import random

import httpx
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from app.core.exceptions import (
    AuthException,
    BusinessException,
    DanceSaasException,
    NotFoundException,
    PermissionException,
    ValidationException,
)

# ---------------------------------------------------------------------------
# 可重试异常：网络抖动、连接超时、限流、DB 瞬时故障
# ---------------------------------------------------------------------------
RETRYABLE: tuple[type, ...] = (
    TimeoutError,
    asyncio.TimeoutError,
    httpx.TimeoutException,   # 涵盖 ConnectTimeout/ReadTimeout/WriteTimeout/PoolTimeout
    httpx.ConnectError,
    httpx.NetworkError,
    OperationalError,         # DB 连接断开、死锁等瞬时故障
)

# ---------------------------------------------------------------------------
# 不可重试异常：业务校验失败、权限不足、参数错误、409 幂等冲突
# ---------------------------------------------------------------------------
NON_RETRYABLE: tuple[type, ...] = (
    ValueError,
    DanceSaasException,       # 业务异常基类，覆盖所有子类
    PermissionException,
    ValidationException,
    AuthException,
    NotFoundException,
    BusinessException,
    HTTPException,            # 4xx 客户端错误不重试
)


def classify(exc: BaseException) -> str:
    """返回 'retryable' | 'non_retryable' | 'unknown'。

    先判 non_retryable（业务错误绝不重试），再判 retryable，其余 unknown。
    HTTP 200 但业务返回 FAILED 属于 non_retryable（业务层错误）。
    """
    if isinstance(exc, NON_RETRYABLE):
        return "non_retryable"
    if isinstance(exc, RETRYABLE):
        return "retryable"
    return "unknown"


def next_delay(attempt: int, *, base: float = 1.0, cap: float = 30.0) -> float:
    """指数退避 + 抖动。

    delay = min(cap, base * (2 ** attempt)) + random.uniform(0, base)
    """
    delay = min(cap, base * (2 ** attempt))
    delay += random.uniform(0, base)
    return delay


def should_retry(
    *,
    exc: BaseException,
    attempt: int,
    max_attempts: int,
    elapsed: float,
    deadline: float,
    is_write: bool,
    idempotent: bool,
) -> bool:
    """综合判断是否重试。

    1. non_retryable → False
    2. attempt >= max_attempts → False
    3. elapsed + next_delay(attempt) > deadline → False（超预算）
    4. is_write and not idempotent → False（写操作无幂等键不重试）
    5. 否则 → True
    """
    if classify(exc) == "non_retryable":
        return False
    if attempt >= max_attempts:
        return False
    if elapsed + next_delay(attempt) > deadline:
        return False
    if is_write and not idempotent:
        return False
    return True
