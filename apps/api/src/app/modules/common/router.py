"""通用模块路由 - 健康检查等无业务依赖的接口.

S-4：旧的上传入口 ``POST /common/upload/image`` 已下线，统一走
``POST /upload/image``（modules/upload，含内容嗅探与 object_key 契约）。
"""

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.deps.auth import get_redis_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/common", tags=["Common"])


# ============================================================
# 健康检查
# ============================================================


@router.get(
    "/health",
    summary="健康检查",
    description="检查服务、数据库与 Redis 连通性；任一依赖不可用返回 503（供容器 healthcheck / 负载均衡使用）",
)
async def health(
    db: AsyncSession = Depends(get_session),
    redis_client=Depends(get_redis_client),
) -> dict:
    """健康检查接口（O-2：必须覆盖 DB，DB 宕机时返回 503）"""
    checks: dict[str, str] = {"database": "connected", "redis": "connected"}

    # 数据库探测：连接池拿到连接并执行最简单的查询
    try:
        await db.execute(text("SELECT 1"))
    except Exception as e:
        # 细节只进日志，响应只给状态字符串
        logger.error("健康检查 DB 探测失败: %s: %s", type(e).__name__, e)
        checks["database"] = "disconnected"

    # Redis 探测：显式 ping（黑名单/限流/会话都依赖它）
    try:
        await redis_client.ping()
    except Exception as e:
        logger.error("健康检查 Redis 探测失败: %s: %s", type(e).__name__, e)
        checks["redis"] = "disconnected"

    unhealthy = [name for name, state in checks.items() if state != "connected"]
    payload = {"status": "unhealthy" if unhealthy else "healthy", **checks}
    if unhealthy:
        # /health 被容器 healthcheck 与 nginx 上游探测直接判定，
        # 用 503 让编排系统摘流量/重启，而不是返回 200 的假健康
        raise HTTPException(status_code=503, detail=payload)

    return payload
