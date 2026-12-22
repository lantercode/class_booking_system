from contextvars import ContextVar

from app.core.exceptions import TenantContextException

tenant_id: ContextVar[int | None] = ContextVar("tenant_id", default=None)
user_id: ContextVar[int | None] = ContextVar("user_id", default=None)
role_id: ContextVar[str | None] = ContextVar("role_id", default=None)
# T-1：当前执行流是否已处于"必须携带租户"的作用域。
# 由 middleware（已解析租户的 HTTP 请求）与认证依赖置位，用于让
# tenant_query.py 只在该作用域内 fail-closed，避免登录/启动期/裸 SQL 误伤。
tenant_scope_required: ContextVar[bool] = ContextVar("tenant_scope_required", default=False)


def get_tenant_id() -> int | None:
    """
    获取当前租户 ID

    Returns:
        当前租户 ID（如果存在），否则返回 None
    """
    return tenant_id.get()


def get_user_id() -> int | None:
    """
    获取当前用户 ID

    Returns:
        当前用户 ID（如果存在），否则返回 None
    """
    return user_id.get()


def get_role_id() -> str | None:
    """
    获取当前角色 ID

    Returns:
        当前角色 ID（如果存在），否则返回 None
    """
    return role_id.get()


def set_tenant_id(value: int | None) -> None:
    """
    设置当前租户 ID

    Args:
        tenant_id: 要设置的租户 ID
    """
    tenant_id.set(value)


def get_tenant_scope_required() -> bool:
    """当前执行流是否已进入"必须携带租户"的作用域。"""
    return tenant_scope_required.get()


def set_tenant_scope_required(value: bool = True) -> None:
    """标记当前执行流已进入租户作用域（middleware / 认证依赖 / 后台任务）。"""
    tenant_scope_required.set(value)


def require_tenant_id() -> int:
    """获取当前租户 ID，缺失时 fail-closed（T-1）。

    与 ``get_tenant_id()`` 的区别：后者返回 None 调用方自行判断，历史上大量
    写法是 ``if tenant_id: add_filter`` —— 空租户时静默退化为全表查询。
    所有持有租户数据的查询一律改用本函数，缺失即抛错。

    Raises:
        TenantContextException: 当前执行流没有租户上下文
    """
    tid = tenant_id.get()
    if not tid:
        raise TenantContextException()
    return tid


def set_user_id(value: int | None) -> None:
    """
    设置当前用户 ID

    Args:
        user_id: 要设置的用户 ID
    """
    user_id.set(value)


def set_role_id(value: str | None) -> None:
    """
    设置当前角色 ID

    Args:
        role_id: 要设置的角色 ID
    """
    role_id.set(value)
