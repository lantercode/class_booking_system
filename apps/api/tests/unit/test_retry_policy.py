"""练习 5 单测：异常分类与退避。

验收：
- HTTP 200 但业务 FAILED 不重试
- 写操作无幂等键不重试
- 超预算不重试
"""

import pytest

from app.ai.reliability.retry_policy import next_delay, should_retry


async def test_next_delay_grows_exponentially():
    d1 = next_delay(1, base=1.0, cap=30.0)
    d3 = next_delay(3, base=1.0, cap=30.0)
    assert d3 > d1
    assert d1 >= 1.0  # 至少 base
    assert d3 <= 30.0 + 1.0  # cap + jitter


async def test_non_retryable_returns_false():
    # TODO(你): 用项目里的实际业务异常类替换下面的 ValueError
    exc = ValueError("名额已满")
    result = should_retry(
        exc=exc, attempt=1, max_attempts=3, elapsed=0, deadline=10,
        is_write=True, idempotent=True,
    )
    assert result is False


async def test_write_without_idempotent_no_retry():
    # TODO(你): 用项目里的实际可重试异常类
    exc = TimeoutError("timeout")
    result = should_retry(
        exc=exc, attempt=1, max_attempts=3, elapsed=0, deadline=10,
        is_write=True, idempotent=False,  # 写操作无幂等键
    )
    assert result is False


async def test_over_budget_no_retry():
    exc = TimeoutError("timeout")
    result = should_retry(
        exc=exc, attempt=5, max_attempts=10, elapsed=25, deadline=25,  # 已超时
        is_write=False, idempotent=True,
    )
    assert result is False


async def test_read_operation_retryable():
    exc = TimeoutError("timeout")
    result = should_retry(
        exc=exc, attempt=1, max_attempts=3, elapsed=0, deadline=10,
        is_write=False, idempotent=False,  # 读操作不需要幂等键
    )
    assert result is True
