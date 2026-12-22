# 数据库连接和会话管理的核心模块，为整个Fast API应用提供统一的数据库访问层
# import
from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

# 模块级单例（engine + sessionmaker）
settings = get_settings()


def _statement_timeout_connect_args(database_url: str) -> dict[str, Any]:
    """E-7：为 asyncpg 下发会话级 statement_timeout。

    只有 postgresql+asyncpg 才支持 server_settings；其它驱动（本地 sqlite 等）
    直接返回空 connect_args，避免把 postgres 参数传给不认识的驱动。
    """
    if not database_url.startswith("postgresql+asyncpg"):
        return {}
    return {
        "server_settings": {
            "statement_timeout": f"{settings.DB_STATEMENT_TIMEOUT_MS}ms",
        }
    }


def create_app_engine(database_url: str | None = None):
    """按当前配置构造应用 engine（唯一构造入口）。

    E-7：连接池参数与语句超时全部走配置（见 core/config.py 的 DB_* 项）。
    statement_timeout 通过 asyncpg 的 server_settings 在会话建立时下发，
    值是 PostgreSQL 时长字符串（"30000ms"），0 表示不限制。
    该 connect_args 只挂在应用 engine 上；alembic/env.py 用 alembic 自己的 engine，
    迁移不会被这个超时截断。

    抽成函数而非内联：测试需要在不共享 live_server 事件循环的情况下，
    用与生产完全一致的参数另建一个 engine 校验 ``SHOW statement_timeout``。
    """
    url = database_url or settings.DATABASE_URL
    pool_kwargs: dict[str, Any] = {}
    if settings.DB_POOL_DISABLED:
        # 无池模式：每条连接用后即关。用于每个用例独立事件循环的测试环境，
        # 避免池化连接跨 loop 复用（asyncpg "attached to a different loop"）。
        pool_kwargs["poolclass"] = NullPool
    else:
        pool_kwargs.update(
            pool_size=settings.DB_POOL_SIZE,
            max_overflow=settings.DB_MAX_OVERFLOW,
            pool_timeout=settings.DB_POOL_TIMEOUT,
            pool_recycle=settings.DB_POOL_RECYCLE,
        )
    return create_async_engine(
        url,
        echo=settings.APP_DEBUG,
        pool_pre_ping=True,
        connect_args=_statement_timeout_connect_args(url),
        **pool_kwargs,
    )


engine = create_app_engine()
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

# fastAPI依赖函数
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
