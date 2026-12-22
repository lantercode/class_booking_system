"""E-6：管理端写操作审计（纯 ASGI 中间件）

为什么选中间件而不是逐端点装饰器：
1) 中间件是唯一收口点：新增管理端写接口无需逐个补装饰器，不存在「漏写装饰器 →
   漏审计」的问题；装饰器方案要求每个 Router 函数签名与 ``@require_permissions``
   顺序配合，新接口一旦忘记加装饰器就静默失去审计能力。
2) 能记录「失败尝试」：权限校验失败（403）、参数校验失败（422）、业务异常（400/409）
   都发生在装饰器/依赖内部，装饰器方案天然拿不到这些结果；中间件能统一记录
   status_code，审计价值更高。
3) 只改 ``main.py`` 一处注册，不影响既有 Router 的调用链与事务边界。

边界（必须遵守）：
- 复用现有 ``audit_logs`` 表与 ``notification.service.record_audit``，
  不新建表、不新建第二套记录器；AI 侧审计（``ai/harness/recorder.py``）保持原样。
- 身份只从 ``get_current_user`` 已写入的 ContextVar 读取（``get_user_id`` /
  ``get_tenant_id``），**不重复解析 Token、不绕过认证依赖**。
- 写审计失败只记 warning，绝不影响主请求（业务已提交，审计是旁路）。
"""

import asyncio
import logging
import time
from ipaddress import ip_address

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import get_settings
from app.core.logging import get_request_id
from app.core.tenant_context import get_tenant_id, get_user_id
from app.modules.notification.service import record_audit

logger = logging.getLogger(__name__)

# 只有写方法才审计；GET/HEAD/OPTIONS 属读操作，不产生审计行
AUDIT_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# 排除路径：
# - /auth：登录/注册/刷新自带限流与失败审计口径，写库会造成高频噪声（含匿名请求）；
# - /ai：写操作已由 ai/harness/recorder 落 audit_logs（含确认来源），避免重复记账；
# - /asr：语音转写，无业务状态变更；
# - /upload：文件上传有独立存储审计口径，且体积/频率高；
# - /notify：SSE/WebSocket 握手与长连接，无 REST 写语义。
AUDIT_EXCLUDED_PREFIXES = (
    "/api/v1/auth",
    "/api/v1/ai",
    "/api/v1/asr",
    "/api/v1/upload",
    "/api/v1/notify",
)

# 审计落库的硬超时（秒）：连接池排队等情况下不能让旁路拖住连接回收
AUDIT_WRITE_TIMEOUT_SECONDS = 5.0


def audited_action(method: str) -> str:
    """审计动作名，与 AI 侧 ``ai.create_booking`` 风格保持一致。"""
    return f"http.{method.lower()}"


class AuditLogMiddleware:
    """在响应结束后写一条 ``audit_logs``（who / what / 结果 / 耗时）。

    放置位置要求（见 ``main.py`` 注册顺序）：
    - 必须在 ``TenantASGIMiddleware`` 内侧：它会在请求结束后清理 tenant ContextVar，
      审计中间件若在外侧就读不到 tenant_id；
    - 必须在 ``RequestIDMiddleware`` 内侧：request_id 需要已建立。

    纯 ASGI 实现而非 ``BaseHTTPMiddleware``：后者把下游放进独立 Task，
    ``get_current_user`` 写入的 ContextVar 不会回传，审计中间件将拿不到 user_id。
    """

    def __init__(self, app: ASGIApp, session_factory=None) -> None:
        self.app = app
        self._session_factory = session_factory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "")).upper()
        path = str(scope.get("path", ""))
        if method not in AUDIT_WRITE_METHODS or not self._should_audit(path):
            await self.app(scope, receive, send)
            return

        # 下游抛未捕获异常时没有 http.response.start，按 500 记录
        status_code = 500
        started = time.perf_counter()

        async def send_with_status(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 500))
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            await self._record(scope, method, path, status_code, elapsed_ms)

    def _should_audit(self, path: str) -> bool:
        """是否为需要审计的写路径。"""
        if not getattr(get_settings(), "AUDIT_WRITE_REQUESTS_ENABLED", True):
            return False
        if not path.startswith("/api/v1/"):
            return False
        return not any(path.startswith(prefix) for prefix in AUDIT_EXCLUDED_PREFIXES)

    async def _record(
        self,
        scope: Scope,
        method: str,
        path: str,
        status_code: int,
        elapsed_ms: float,
    ) -> None:
        """写审计；任何失败只记 warning，不影响主请求。"""
        # 身份来自认证依赖写入的 ContextVar（不重复解析 Token）
        user_id = get_user_id()
        if not user_id:
            # 未认证请求（401/接口无鉴权）不记：没有可信 who，记了也无法追责
            return
        tenant_id = get_tenant_id()
        if tenant_id is None:
            # 无租户上下文（如公开接口）时无法归属审计记录，跳过
            return

        try:
            await asyncio.wait_for(
                self._write(user_id, tenant_id, method, path, status_code, elapsed_ms, scope),
                timeout=AUDIT_WRITE_TIMEOUT_SECONDS,
            )
        except Exception as e:  # noqa: BLE001 - 审计是旁路，绝不冒泡影响业务
            logger.warning(
                f"[审计] 写操作审计落库失败，已忽略: {type(e).__name__}: {e}"
            )

    async def _write(
        self,
        user_id: int,
        tenant_id: int,
        method: str,
        path: str,
        status_code: int,
        elapsed_ms: float,
        scope: Scope,
    ) -> None:
        if self._session_factory is None:
            from app.core.database import SessionLocal

            factory = SessionLocal
        else:  # pragma: no cover - 便于测试替换会话工厂
            factory = self._session_factory

        async with factory() as db:
            await record_audit(
                db,
                tenant_id=tenant_id,
                user_id=user_id,
                action=audited_action(method),
                target_type="http_request",
                payload={
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                    "request_id": get_request_id(),
                    "elapsed_ms": round(elapsed_ms, 1),
                },
                ip=_client_ip(scope),
                user_agent=_user_agent(scope),
            )
            await db.commit()


def _client_ip(scope: Scope) -> str | None:
    """取客户端 IP；非法值返回 None（audit_logs.ip 是 INET，写坏值会整条失败）。"""
    client = scope.get("client")
    if not client:
        return None
    try:
        return str(ip_address(client[0]))
    except (ValueError, TypeError):
        return None


def _user_agent(scope: Scope) -> str | None:
    for name, value in scope.get("headers") or []:
        if name == b"user-agent":
            try:
                return value.decode("latin-1")[:500]
            except Exception:
                return None
    return None
