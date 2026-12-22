class DanceSaasException(Exception):
    def __init__(self, code: int, msg: str, errors: list[str] | None = None):
        self.code = code
        self.msg = msg
        self.errors = errors or []


class AuthException(DanceSaasException):
    def __init__(self, msg: str = "认证失败，请先登录", errors: list[str] | None = None):
        super().__init__(401, msg, errors)


class PermissionException(DanceSaasException):
    def __init__(self, msg: str = "无权限访问", errors: list[str] | None = None):
        super().__init__(403, msg, errors)


class ValidationException(DanceSaasException):
    def __init__(self, msg: str = "参数验证失败", errors: list[str] | None = None):
        super().__init__(400, msg, errors)


class NotFoundException(DanceSaasException):
    def __init__(self, msg: str = "资源不存在", errors: list[str] | None = None):
        super().__init__(404, msg, errors)


class BusinessException(DanceSaasException):
    def __init__(self, msg: str = "业务错误", code: int = 500, errors: list[str] | None = None):
        super().__init__(code, msg, errors)


class TenantContextException(DanceSaasException):
    """租户上下文缺失（T-1 fail-closed）。

    缺失租户 Header 的请求已被 ``TenantASGIMiddleware`` 拦截为 400/40001；
    能走到这里说明服务端不变式被破坏（后台任务/新代码漏设 ContextVar）。
    用 500 而非 403：这不是权限不足，而是服务端缺陷，必须暴露而不能静默降级为全表查询。
    """

    def __init__(self, msg: str = "租户上下文缺失，请求已被拒绝", errors: list[str] | None = None):
        super().__init__(500, msg, errors)


class ServiceUnavailableException(DanceSaasException):
    """依赖的基础设施不可用（O-3）。

    Redis 等外部依赖故障属于"服务暂时不可用"（503），不能表达成 401：
    前端只对 401 清登录态，把基础设施抖动升级成"被迫重新登录"是可用性事故。

    消息固定为通用文案，异常类型/主机/端口等细节只写日志，不回传客户端。
    """

    def __init__(self, msg: str = "服务暂时不可用，请稍后重试", errors: list[str] | None = None):
        super().__init__(503, msg, errors)
