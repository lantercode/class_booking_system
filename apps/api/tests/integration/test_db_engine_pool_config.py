"""E-7：应用 engine 的连接池参数与 statement_timeout 生效校验。

覆盖：
- pool_size / max_overflow / pool_timeout / pool_recycle 与 Settings 的 DB_* 一致
- pool_pre_ping 保留
- 连接上生效的 statement_timeout == DB_STATEMENT_TIMEOUT_MS（经 asyncpg server_settings 下发）

运行方式：
    cd apps/api
    TEST_DATABASE_URL=postgresql+asyncpg://dance:dance_dev_pass@localhost:5432/dance_saas_test \
        PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_db_engine_pool_config.py -q
"""

from datetime import timedelta

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.database import create_app_engine

settings = get_settings()


@pytest.mark.asyncio
async def test_pool_parameters_match_settings(monkeypatch):
    """连接池参数来自配置，而不是硬编码默认值。

    测试环境默认 ``DB_POOL_DISABLED=true``（NullPool，见 conftest），
    这里临时开启池化另建 engine 校验参数映射，不影响全局 engine。
    """
    monkeypatch.setattr(settings, "DB_POOL_DISABLED", False)
    probe_engine = create_app_engine()
    try:
        pool = probe_engine.pool
        assert pool.size() == settings.DB_POOL_SIZE
        assert pool._max_overflow == settings.DB_MAX_OVERFLOW
        assert pool._timeout == settings.DB_POOL_TIMEOUT
        assert pool._recycle == settings.DB_POOL_RECYCLE
        # pool_pre_ping 保留（断连自愈）
        assert pool._pre_ping is True
    finally:
        await probe_engine.dispose()


@pytest.mark.asyncio
async def test_statement_timeout_applied_on_connection():
    """每条连接建立时下发 statement_timeout（会话级生效）。

    用 ``create_app_engine()`` 另建 engine（与生产同一构造入口）：模块级全局
    engine 在整包运行时会先被 live_server 所在事件循环使用，跨循环复用其连接池
    会报 asyncpg "attached to a different loop"。
    """
    probe_engine = create_app_engine()
    try:
        async with probe_engine.connect() as conn:
            raw = await conn.scalar(text("SHOW statement_timeout"))
            as_interval = await conn.scalar(
                text("SELECT current_setting('statement_timeout')::interval")
            )
    finally:
        await probe_engine.dispose()

    assert raw is not None and str(raw).strip() != "0", f"statement_timeout 未生效: {raw!r}"
    assert as_interval == timedelta(milliseconds=settings.DB_STATEMENT_TIMEOUT_MS), (
        f"期望 {settings.DB_STATEMENT_TIMEOUT_MS}ms，实际 {raw!r}"
    )
