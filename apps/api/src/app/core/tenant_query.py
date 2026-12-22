"""
多租户查询自动注入 - SQLAlchemy 2.0 do_orm_execute 事件

功能：
- 自动为所有包含 tenant_id 字段的查询添加 WHERE 条件
- 防止开发者遗漏租户过滤导致数据泄露
- 支持跳过特定场景（如管理员跨租户查询）

技术原理：
- 使用 SQLAlchemy 2.0 的 SessionEvents.do_orm_execute 事件
- 在 ORM 查询执行前拦截并修改
- 动态检测查询涉及的实体并注入 WHERE tenant_id = :current_tenant_id 条件

兼容性：
- 仅支持 SQLAlchemy >= 2.0
- 替代已废弃的 before_compile 事件
"""

import logging

from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

from app.core.exceptions import TenantContextException
from app.core.tenant_context import get_tenant_id, get_tenant_scope_required

logger = logging.getLogger(__name__)


def _add_tenant_filter_to_orm_query(orm_context):
    """
    为 ORM 查询添加租户过滤条件（SQLAlchemy 2.0 方式）

    Args:
        orm_context: ORM 执行上下文对象

    注意：
        此函数不应返回值，而是直接修改 orm_context.statement
        因为 SQLAlchemy 会对返回值进行布尔判断，导致 TypeError
    """
    current_tenant_id = get_tenant_id()

    statement = orm_context.statement

    # 获取查询涉及的所有实体类
    entities_to_filter = []

    # 检查 statement 的描述符
    if hasattr(statement, "column_descriptions"):
        for desc in statement.column_descriptions:
            entity = desc.get("entity")
            if entity and hasattr(entity, "tenant_id"):
                entities_to_filter.append(entity)

    # 如果没有找到任何实体（租户表自身、裸 SQL 等），跳过
    if not entities_to_filter:
        return

    # T-1：fail-closed。已进入租户作用域（middleware 解析过租户的 HTTP 请求、
    # 或后台任务显式设置过租户）却拿不到 tenant_id，说明服务端不变式被破坏，
    # 必须拒绝而不是退化为全表查询。未进入作用域的场景（登录/注册、启动期
    # lifespan、seed 脚本、独立 stdio MCP 进程）保持跳过，避免误伤。
    if not current_tenant_id:
        if get_tenant_scope_required():
            logger.error(
                "[Tenant Query] 租户作用域内缺失 tenant_id，拒绝执行查询: %s",
                statement,
            )
            raise TenantContextException()
        logger.debug("[Tenant Query] No current tenant_id, skip injection")
        return

    # 为每个有 tenant_id 的实体应用过滤条件
    modified_statement = statement
    for entity in set(entities_to_filter):  # 去重
        # 注意：tenant_id 必须作为**闭包变量**被 lambda 引用。
        # 不能写成 lambda cls, tid=current_tenant_id: ... —— 默认参数不属于闭包变量，
        # with_loader_criteria 的语句缓存键不会随之变化，会把首个请求的 tenant_id
        # 烘焙进缓存并复用到后续所有租户请求，造成跨租户数据泄露。
        modified_statement = modified_statement.options(
            with_loader_criteria(
                entity,
                lambda cls: cls.tenant_id == current_tenant_id,
                include_aliases=True,
                propagate_to_loaders=True,
            )
        )

    # 直接修改 orm_context，不返回值！
    orm_context.statement = modified_statement

    logger.debug(
        f"[Tenant Query] Injected tenant_id={current_tenant_id} for {len(set(entities_to_filter))} entity(ies)"
    )


def setup_tenant_query_injection(session_factory=None):
    """
    注册多租户查询自动注入事件监听器（SQLAlchemy 2.0 版本）

    应在应用启动时调用一次（如 main.py 中）

    Args:
        session_factory: 可选的数据库会话工厂（用于绑定事件到特定 Session 类）
    """
    if session_factory:
        event.listen(session_factory, "do_orm_execute", _add_tenant_filter_to_orm_query)
    else:
        # 如果没有提供 session_factory，监听全局 Session 类
        event.listen(Session, "do_orm_execute", _add_tenant_filter_to_orm_query)

    logger.info("[Tenant Query] Auto-injection enabled (SQLAlchemy 2.0 mode)")
