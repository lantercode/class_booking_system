"""
MCP Server 入口（P1：Tool 平台化）

职责：
  1. 统一注册全部 Tool（FastMCP stdio）
  2. 统一执行入口 ``execute_tool``：四关校验 + 错误封套
  3. Tool 只调用业务 Service，禁止直接访问 Repository / SQL / Redis

身份来源（不可违反）：
  - user_id / tenant_id 只能来自已认证的可信上下文（``ToolContext``，由
    ``AgentRuntime`` 从 ``get_current_user`` 注入），不接受 LLM 或用户消息。
  - 外部 MCP 客户端（stdio 独立运行）没有可信上下文，一律拒绝执行；
    绝不退化为主机全表/跨租户查询。

Tool 契约清单（name / 所需权限码 / 写操作 / 入参 / 返回）：

  | Tool             | 权限码（任一）                 | 写 | 入参                                   | 返回 |
  |------------------|------------------------------|----|----------------------------------------|------|
  | query_courses    | student/teacher/admin/super  | 否 | keyword, category, level               | 课程列表文本 |
  | query_schedules  | student/teacher/admin/super  | 否 | date(YYYY-MM-DD), keyword, days(1-30)  | 排期列表文本 |
  | get_my_bookings  | student/teacher/admin/super  | 否 | status(booked/cancelled/...)           | 本人预约列表文本 |
  | get_my_balance   | student                      | 否 | 无                                     | 课时余额文本 |
  | create_booking   | student                      | 是 | schedule_id, membership_card_id(可选)  | 预约结果文本 |
  | cancel_booking   | student                      | 是 | booking_id, reason(<=200)              | 取消结果文本 |
  | query_expiring_cards | teacher/admin/super_admin | 否 | days(1-90), credits_threshold(0-100), limit(1-50) | 续费预警清单 |

返回契约（对用户可见）：
  - 成功：业务文本（最小化字段，不含手机号等 PII）
  - 业务错误：可理解的中文提示（不含 SQL / 堆栈 / 表名 / 内部主机名）
  - 系统错误：统一兜底提示，内部细节只写日志

四关顺序（不可调换）：
  Authentication → Authorization → Tenant Validation → Input Validation
"""

from __future__ import annotations

import inspect
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastmcp import FastMCP

from app.ai.harness.redaction import mask_person_name
from app.core.database import SessionLocal
from app.core.exceptions import BusinessException, DanceSaasException
from app.core.rbac import get_user_permissions, get_user_role_codes
from app.core.tenant_context import get_tenant_id
from app.core.tenant_context import tenant_id as _tenant_id_var
from app.core.tenant_context import user_id as _user_id_var
from app.modules.booking.models import BookingStatus
from app.modules.booking.schemas import BookingCreate, BookingRescheduleRequest
from app.modules.booking.service import BookingService
from app.modules.course.service import CourseService
from app.modules.membership.models import CardStatus
from app.modules.membership.service import MembershipCardService
from app.modules.schedule.service import ScheduleService
from app.modules.tenant.service import TenantService
from app.modules.user.service import UserService

logger = logging.getLogger(__name__)

# 创建 MCP Server 实例
mcp = FastMCP("dance-saas-agent")

# ============================================================
# 统一返回 / 错误封套
# ============================================================

GENERIC_ERROR_TEXT = "操作失败，请稍后重试或联系客服"
LOGIN_REQUIRED_TEXT = "请先登录后再使用该功能"

ToolKind = Literal["success", "business_error", "system_error"]

# 出现以下内容一律视为内部细节，不得回显给用户
_INTERNAL_PATTERN = re.compile(
    r"(select\s|insert\s+into|update\s+\w+\s+set|delete\s+from"
    r"|traceback|sqlalchemy|asyncpg|psycopg|password|secret|token"
    r"|://|file \"|line \d+)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """Tool 统一执行结果：成功 / 业务错误 / 系统错误三类。"""

    kind: ToolKind
    text: str
    code: int = 0
    error_type: str | None = None
    data: dict[str, Any] | None = None  # 机器可读结果（避免 Runtime 从不可信文本反解析）
    # 落库 / 审计用的摘要文本（可选）：含第三方 PII 的工具只落摘要，不落原文
    audit_text: str | None = None

    @property
    def ok(self) -> bool:
        return self.kind == "success"

    @property
    def storage_text(self) -> str:
        """持久化用文本：优先摘要，其次原文（记录器还会二次脱敏手机号）。"""
        return self.audit_text or self.text


class ToolBusinessError(Exception):
    """Tool 业务失败信号：必须抛异常，禁止用返回文本表示失败（否则会被包装成 success）。"""

    def __init__(self, message: str, code: int = 400, error_type: str = "ToolBusinessError"):
        super().__init__(message)
        self.message = message
        self.code = code
        self.error_type = error_type

@dataclass(frozen=True, slots=True)
class ToolContext:
    """可信调用上下文：只允许由已认证的 Runtime / 宿主注入。"""

    user_id: int
    tenant_id: int
    role_id: int | None = None
    # 写操作幂等键：由已认证宿主（confirm_action 取 JWT jti）注入，
    # 透传给 Service 层做幂等重放判定，Tool 不自行生成幂等键。
    idempotency_key: str | None = None


_tool_ctx: ContextVar[ToolContext | None] = ContextVar("mcp_tool_context", default=None)


def current_tool_context() -> ToolContext | None:
    """返回当前可信上下文；stdio 独立运行时为 None。"""
    return _tool_ctx.get()


@contextmanager
def tool_context(context: ToolContext):
    """绑定可信上下文，并显式同步租户 / 用户 ContextVar（退出时复位）。

    FastMCP stdio 独立运行没有 HTTP 请求上下文，必须由宿主显式使用本上下文
    管理器注入身份；否则 Tool 会拒绝执行。
    """
    ctx_token: Token = _tool_ctx.set(context)
    tenant_token: Token = _tenant_id_var.set(context.tenant_id)
    user_token: Token = _user_id_var.set(context.user_id)
    try:
        yield context
    finally:
        _user_id_var.reset(user_token)
        _tenant_id_var.reset(tenant_token)
        _tool_ctx.reset(ctx_token)


# ============================================================
# Tool 注册元数据（单一事实源）
# ============================================================


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    handler_name: str
    # 仅用于 tools[] 清单可见性（catalog 过滤），不参与执行期授权判定
    required_roles: frozenset[str]
    is_write: bool
    input_fields: frozenset[str]
    # 供 LLM 工具清单使用的元数据；parameters.properties 必须与 input_fields 一致
    description: str = ""
    parameters: dict[str, Any] = field(default_factory=dict)
    # 第四关 Input Validation：必填业务入参（必须 ⊆ input_fields）
    required_fields: frozenset[str] = frozenset()
    # 第二关 Authorization：RBAC 权限码（任一命中即通过，复用 core/rbac）
    required_permissions: frozenset[str] = frozenset()


_READ_ROLES = frozenset({"student", "teacher", "admin", "super_admin"})
_STUDENT_ONLY = frozenset({"student"})

# ============================================================
# 权限码映射（复用现有 permissions 表数据，不新增权限体系）
#   - 业务读取：booking:view（学员）/ course:create、schedule:create（教学与管理角色）
#   - 学员自助写：booking:view（写工具另需学员主体身份，见 _require_student_role）
#   - 机构级续费提醒：booking:manage（教师 / 管理员）
# 现有权限码粒度无法区分「学员写」与「学员读」，据此以 booking:view 表达，
# 数据范围仍由 Tool 只取本人 + Service 层归属校验兜底。
# ============================================================
_READ_PERMISSIONS = frozenset({"booking:view", "course:create", "schedule:create"})
_SELF_SERVICE_PERMISSIONS = frozenset({"booking:view"})
_STAFF_ALERT_PERMISSIONS = frozenset({"booking:manage"})

# 各 Tool 的 JSON Schema（枚举 / 范围必须与 Handler 的 _validate_* 口径一致）
_QUERY_COURSES_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "keyword": {
            "type": "string",
            "maxLength": 50,
            "description": "搜索关键词，如'瑜伽'、'街舞'、'芭蕾'",
        },
        "category": {
            "type": "string",
            "enum": ["yoga", "dance", "fitness", "kids", "other"],
            "description": "课程分类",
        },
        "level": {
            "type": "string",
            "enum": ["beginner", "intermediate", "advanced"],
            "description": "难度等级",
        },
    },
    "additionalProperties": False,
}

_QUERY_SCHEDULES_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "date": {
            "type": "string",
            "description": "起始日期，格式 YYYY-MM-DD，默认今天",
        },
        "keyword": {
            "type": "string",
            "maxLength": 50,
            "description": "课程名称关键词",
        },
        "days": {
            "type": "integer",
            "minimum": 1,
            "maximum": 30,
            "default": 7,
            "description": "查询未来 N 天（1-30），默认 7 天",
        },
    },
    "additionalProperties": False,
}

_GET_MY_BOOKINGS_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": ["booked", "cancelled", "checked_in", "completed", "no_show"],
            "description": "预约状态筛选",
        },
    },
    "additionalProperties": False,
}

_GET_MY_BALANCE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

_MY_CARDS_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

_CREATE_BOOKING_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "schedule_id": {
            "type": "integer",
            "minimum": 1,
            "description": "排期 ID",
        },
        "membership_card_id": {
            "type": "integer",
            "minimum": 1,
            "description": "会员卡 ID（私教课必填，普通课可空）",
        },
    },
    "required": ["schedule_id"],
    "additionalProperties": False,
}

_CANCEL_BOOKING_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "booking_id": {
            "type": "integer",
            "minimum": 1,
            "description": "预约 ID",
        },
        "reason": {
            "type": "string",
            "maxLength": 200,
            "description": "取消原因（<=200 字）",
        },
    },
    "required": ["booking_id"],
    "additionalProperties": False,
}

_QUERY_EXPIRING_CARDS_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "days": {
            "type": "integer",
            "minimum": 1,
            "maximum": 90,
            "description": "未来 N 天内到期，默认 7 天",
        },
        "credits_threshold": {
            "type": "integer",
            "minimum": 0,
            "maximum": 100,
            "description": "剩余课时不超过该值时预警，默认 3",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 50,
            "description": "返回条数上限，默认 20",
        },
    },
    "additionalProperties": False,
}

_RESCHEDULE_BOOKING_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "booking_id": {
            "type": "integer",
            "minimum": 1,
            "description": "原预约 ID",
        },
        "new_schedule_id": {
            "type": "integer",
            "minimum": 1,
            "description": "目标排期 ID（与原排期相同=同排期改派）",
        },
        "new_membership_card_id": {
            "type": "integer",
            "minimum": 1,
            "description": "目标会员卡 ID；不传=沿用原卡",
        },
        "reason": {
            "type": "string",
            "maxLength": 200,
            "description": "改期/改派原因（<=200 字）",
        },
    },
    "required": ["booking_id", "new_schedule_id"],
    "additionalProperties": False,
}

_GET_MY_CARD_TRANSACTIONS_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "card_id": {
            "type": "integer",
            "minimum": 1,
            "description": "会员卡 ID；不传则聚合本人全部卡的流水",
        },
        "operation_type": {
            "type": "string",
            "enum": ["issue", "consume", "restore", "recharge", "refund", "adjust", "expire"],
            "description": "流水操作类型筛选",
        },
        "page": {
            "type": "integer",
            "minimum": 1,
            "maximum": 1000,
            "default": 1,
            "description": "页码，默认 1",
        },
        "page_size": {
            "type": "integer",
            "minimum": 1,
            "maximum": 50,
            "default": 20,
            "description": "每页条数，默认 20，最大 50",
        },
    },
    "additionalProperties": False,
}

_RECOMMEND_CARD_FOR_SCHEDULE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "schedule_id": {
            "type": "integer",
            "minimum": 1,
            "description": "排期 ID",
        },
    },
    "required": ["schedule_id"],
    "additionalProperties": False,
}

_GET_SCHEDULE_DETAIL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "schedule_id": {
            "type": "integer",
            "minimum": 1,
            "description": "排期 ID",
        },
    },
    "required": ["schedule_id"],
    "additionalProperties": False,
}

_GET_BOOKING_POLICY_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

_MANAGE_MY_CARD_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "card_id": {
            "type": "integer",
            "minimum": 1,
            "description": "会员卡 ID",
        },
        "op": {
            "type": "string",
            "enum": ["activate", "unfreeze"],
            "description": "操作类型：activate=激活 / unfreeze=解冻",
        },
    },
    "required": ["card_id", "op"],
    "additionalProperties": False,
}

TOOL_SPECS: dict[str, ToolSpec] = {
    "query_courses": ToolSpec(
        "query_courses",
        "query_courses_impl",
        _READ_ROLES,
        False,
        frozenset({"keyword", "category", "level"}),
        description="搜索课程列表，支持按关键词、分类、难度等级筛选",
        parameters=_QUERY_COURSES_PARAMETERS,
        required_permissions=_READ_PERMISSIONS,
    ),
    "query_schedules": ToolSpec(
        "query_schedules",
        "query_schedules_impl",
        _READ_ROLES,
        False,
        frozenset({"date", "keyword", "days"}),
        description="查询指定日期范围内的排期列表",
        parameters=_QUERY_SCHEDULES_PARAMETERS,
        required_permissions=_READ_PERMISSIONS,
    ),
    "get_my_bookings": ToolSpec(
        "get_my_bookings",
        "get_my_bookings_impl",
        _READ_ROLES,
        False,
        frozenset({"status"}),
        description="查询当前用户的预约记录",
        parameters=_GET_MY_BOOKINGS_PARAMETERS,
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "get_my_balance": ToolSpec(
        "get_my_balance",
        "get_my_balance",
        _STUDENT_ONLY,
        False,
        frozenset(),
        description="查询当前用户的课时余额",
        parameters=_GET_MY_BALANCE_PARAMETERS,
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "get_my_cards": ToolSpec(
        "get_my_cards",
        "get_my_cards_impl",
        _READ_ROLES,
        False,
        frozenset(),
        description="查询当前用户本人的会员卡列表（次卡课时、期限卡有效期），只返回本人数据",
        parameters=_MY_CARDS_PARAMETERS,
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "create_booking": ToolSpec(
        "create_booking",
        "create_booking",
        _STUDENT_ONLY,
        True,
        frozenset({"schedule_id", "membership_card_id"}),
        description="为当前用户预约指定排期的课程",
        parameters=_CREATE_BOOKING_PARAMETERS,
        required_fields=frozenset({"schedule_id"}),
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "cancel_booking": ToolSpec(
        "cancel_booking",
        "cancel_booking",
        _STUDENT_ONLY,
        True,
        frozenset({"booking_id", "reason"}),
        description="取消当前用户的指定预约",
        parameters=_CANCEL_BOOKING_PARAMETERS,
        required_fields=frozenset({"booking_id"}),
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "query_expiring_cards": ToolSpec(
        "query_expiring_cards",
        "query_expiring_cards",
        frozenset({"teacher", "admin", "super_admin"}),
        False,
        frozenset({"days", "credits_threshold", "limit"}),
        description=(
            "查询机构内即将到期或剩余课时不足的会员卡（含学员姓名），"
            "仅供教师（限本人可管理学员）与管理员做续费提醒；"
            "不可用于回答「我的会员卡/我的年卡」等本人自查询"
        ),
        parameters=_QUERY_EXPIRING_CARDS_PARAMETERS,
        required_permissions=_STAFF_ALERT_PERMISSIONS,
    ),
    "get_schedule_detail": ToolSpec(
        "get_schedule_detail",
        "get_schedule_detail_impl",
        _STUDENT_ONLY,
        False,
        frozenset({"schedule_id"}),
        description="查询指定排期的详情（课程、老师、教室、时间、容量、已约、剩余名额）",
        parameters=_GET_SCHEDULE_DETAIL_PARAMETERS,
        required_fields=frozenset({"schedule_id"}),
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "get_booking_policy": ToolSpec(
        "get_booking_policy",
        "get_booking_policy",
        _STUDENT_ONLY,
        False,
        frozenset(),
        description="查询当前机构的预约规则（取消提前分钟数、可预约提前天数、普通课最少人数、普通课取消提前分钟数）",
        parameters=_GET_BOOKING_POLICY_PARAMETERS,
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "get_my_card_transactions": ToolSpec(
        "get_my_card_transactions",
        "get_my_card_transactions_impl",
        _STUDENT_ONLY,
        False,
        frozenset({"card_id", "operation_type", "page", "page_size"}),
        description="查询当前用户会员卡的消费流水（可按卡 ID / 操作类型筛选）",
        parameters=_GET_MY_CARD_TRANSACTIONS_PARAMETERS,
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "recommend_card_for_schedule": ToolSpec(
        "recommend_card_for_schedule",
        "recommend_card_for_schedule_impl",
        _STUDENT_ONLY,
        False,
        frozenset({"schedule_id"}),
        description="为指定排期推荐当前用户可用的会员卡，并返回不可用原因",
        parameters=_RECOMMEND_CARD_FOR_SCHEDULE_PARAMETERS,
        required_fields=frozenset({"schedule_id"}),
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "reschedule_booking": ToolSpec(
        "reschedule_booking",
        "reschedule_booking",
        _STUDENT_ONLY,
        True,
        frozenset({"booking_id", "new_schedule_id", "new_membership_card_id", "reason"}),
        description="改期或改派当前用户的指定预约（换排期 / 同排期换卡）",
        parameters=_RESCHEDULE_BOOKING_PARAMETERS,
        required_fields=frozenset({"booking_id", "new_schedule_id"}),
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
    "manage_my_card": ToolSpec(
        "manage_my_card",
        "manage_my_card",
        _STUDENT_ONLY,
        True,
        frozenset({"card_id", "op"}),
        description="管理当前用户本人的会员卡状态：activate 激活 / unfreeze 解冻",
        parameters=_MANAGE_MY_CARD_PARAMETERS,
        required_fields=frozenset({"card_id", "op"}),
        required_permissions=_SELF_SERVICE_PERMISSIONS,
    ),
}


async def list_tool_definitions(
    ctx: ToolContext,
    *,
    readonly_only: bool = True,
) -> list[dict[str, Any]]:
    """返回当前用户可用的 tools[]（角色过滤后的只读工具清单）。

    只复用 ``get_user_role_codes`` 做角色查询，不做任何业务查询；
    角色查询异常时返回空列表（fail closed），执行期仍由 ``_authorize`` 二次校验。
    """
    # 延迟导入：tool_schema 依赖本模块的 TOOL_SPECS，避免模块级循环导入
    from app.ai.agent.tool_schema import allowed_tool_names, build_openai_tools

    try:
        async with SessionLocal() as db:
            roles = await get_user_role_codes(db, user_id=ctx.user_id, tenant_id=ctx.tenant_id)
    except Exception as exc:  # noqa: BLE001 - 角色查询失败必须 fail closed
        logger.warning(
            "[MCP] list_tool_definitions role lookup failed: error_type=%s",
            type(exc).__name__,
        )
        return []

    allowed = allowed_tool_names(roles, readonly_only=readonly_only)
    # 按 TOOL_SPECS 注册顺序输出，保证 tools[] 顺序稳定
    ordered_names = [name for name in TOOL_SPECS if name in allowed]
    return build_openai_tools(ordered_names)


def _sanitize_business_message(message: str) -> str:
    """业务异常转用户可见文本；命中内部细节特征时退化为统一兜底提示。"""
    cleaned = (message or "").strip()
    if not cleaned or len(cleaned) > 200 or _INTERNAL_PATTERN.search(cleaned):
        return GENERIC_ERROR_TEXT
    return cleaned


# ============================================================
# 四关校验辅助
# ============================================================


async def _authorize(db, ctx: ToolContext, spec: ToolSpec) -> None:
    """第二关 Authorization：RBAC 权限码（复用 core/rbac，不新建权限体系）。

    判定口径：用户权限码与 ``spec.required_permissions`` 有交集即通过（OR）。
    角色码不参与授权判定（``required_roles`` 仅用于 tools[] 清单可见性）；
    权限查询失败按拒绝处理（fail closed），不使用 PERMISSION_CHECK_BYPASS。
    """
    if not spec.required_permissions:
        # 注册表漂移：未声明权限码的工具一律拒绝，避免裸奔
        logger.error("[MCP] tool without required_permissions: tool=%s", spec.name)
        raise BusinessException("该功能暂不可用，请联系管理员", code=403)

    try:
        permissions = await get_user_permissions(
            db, None, user_id=ctx.user_id, tenant_id=ctx.tenant_id
        )
    except Exception:  # noqa: BLE001 - 权限查询失败必须 fail closed
        logger.warning(
            "[MCP] permission lookup failed: tool=%s, user=%s, tenant=%s",
            spec.name,
            ctx.user_id,
            ctx.tenant_id,
        )
        raise BusinessException("权限校验失败，请稍后重试", code=403) from None

    if not spec.required_permissions & set(permissions or ()):
        raise BusinessException("当前账号无权使用该功能，请联系管理员开通权限", code=403)


async def _gate(
    db,
    *,
    spec: ToolSpec,
    user_id: int | None = None,
    tenant_id: int | None = None,
) -> ToolContext:
    """四关校验统一入口（Authentication → Authorization → Tenant → Input）。

    注意：Input Validation 由各 Tool 在 ``_gate`` 之后继续执行。
    """
    # 第一关 Authentication：可信上下文必须存在
    ctx = _tool_ctx.get()
    if ctx is None:
        raise BusinessException(
            "当前工具调用缺少可信登录上下文，请通过已登录的 AI 助手使用。",
            code=401,
        )
    if _invalid_positive_int(ctx.user_id):
        raise BusinessException("登录状态无效，请重新登录", code=401)
    if _invalid_positive_int(ctx.tenant_id):
        raise BusinessException("当前登录未绑定有效机构，请联系管理员", code=403)

    # 兼容旧调用方的显式身份参数：只允许与可信上下文一致，绝不接受他人身份
    if user_id is not None and user_id != ctx.user_id:
        raise BusinessException("无权访问其他用户的业务数据", code=403)
    if tenant_id is not None and tenant_id != ctx.tenant_id:
        raise BusinessException("无权访问其他机构的业务数据", code=403)

    # 第二关 Authorization
    await _authorize(db, ctx, spec)

    # 第三关 Tenant Validation（显式比对 + 用户归属校验，不只依赖 ContextVar 隐式注入）
    if get_tenant_id() != ctx.tenant_id:
        raise BusinessException("租户上下文校验失败，请重新登录", code=403)
    if not await UserService().is_user_in_tenant(db, ctx.user_id, ctx.tenant_id):
        raise BusinessException("无权访问当前机构数据", code=403)

    return ctx


def _invalid_positive_int(value: Any) -> bool:
    return not isinstance(value, int) or isinstance(value, bool) or value <= 0


# 入参中文名：只用于用户可读的参数错误提示，不参与业务判断
FIELD_LABELS: dict[str, str] = {
    "schedule_id": "排期 ID",
    "membership_card_id": "会员卡 ID",
    "booking_id": "预约 ID",
    "reason": "取消原因",
    "date": "日期",
    "keyword": "关键词",
    "days": "查询天数",
    "status": "预约状态",
    "credits_threshold": "课时阈值",
    "limit": "返回条数",
    "category": "课程分类",
    "level": "难度等级",
    "new_schedule_id": "目标排期 ID",
    "new_membership_card_id": "目标会员卡 ID",
    "card_id": "会员卡 ID",
    "operation_type": "操作类型",
    "page": "页码",
    "page_size": "每页条数",
    "op": "操作",
}

_JSON_TYPE_LABELS = {"integer": "整数", "string": "文本", "boolean": "布尔值"}
_JSON_TYPE_TO_PY = {"integer": int, "string": str, "boolean": bool}


def _require_input(spec: ToolSpec, arguments: dict[str, Any]) -> None:
    """第四关 Input Validation：必填存在性 + 基础类型（必须在 ``_gate`` 之后调用）。

    只做"能否进入业务逻辑"的判定，枚举 / 范围 / 日期等细粒度校验仍由各 Tool
    既有 ``_validate_*`` 完成；缺失或类型不符返回用户可读的参数错误，
    不允许把 ``TypeError`` 漏成 system_error。
    """
    properties = spec.parameters.get("properties") or {}
    for name in sorted(spec.required_fields):
        if arguments.get(name) is None:
            label = FIELD_LABELS.get(name, name)
            raise ToolBusinessError(
                f"缺少必填参数：{label}，请补充后重试",
                code=400,
                error_type="InputValidationError",
            )

    for name, value in arguments.items():
        if value is None:
            continue
        expected = (properties.get(name) or {}).get("type")
        if not isinstance(expected, str):
            continue
        expected_py = _JSON_TYPE_TO_PY.get(expected)
        if expected_py is None:
            continue
        if expected_py is int and (isinstance(value, bool) or not isinstance(value, int)):
            raise ToolBusinessError(
                f"{FIELD_LABELS.get(name, name)}格式无效，请使用{_JSON_TYPE_LABELS['integer']}",
                code=400,
                error_type="InputValidationError",
            )
        if expected_py is not int and not isinstance(value, expected_py):
            raise ToolBusinessError(
                f"{FIELD_LABELS.get(name, name)}格式无效，"
                f"请使用{_JSON_TYPE_LABELS.get(expected, '正确格式')}",
                code=400,
                error_type="InputValidationError",
            )


def _validate_id(value: Any, name: str) -> int:
    """第四关 Input Validation：ID 必须为正整数。"""
    if _invalid_positive_int(value):
        raise BusinessException(f"{name}无效，请重新选择", code=400)
    return value


def _validate_text(value: Any, name: str, max_length: int = 50, allow_empty: bool = True) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise BusinessException(f"{name}格式无效，请重新输入", code=400)
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise BusinessException(f"{name}过长，请精简后重试", code=400)
    if not cleaned:
        return None if allow_empty else ""
    return cleaned


def _validate_enum(value: Any, name: str, allowed: set[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise BusinessException(f"{name}无效，请重新选择", code=400)
    normalized = value.strip().lower()
    if normalized not in allowed:
        raise BusinessException(f"{name}无效，请重新选择", code=400)
    return normalized


def _parse_date(value: Any) -> datetime | None:
    """解析 YYYY-MM-DD，并做范围校验（今天前 30 天 ~ 今天后 90 天）。"""
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise BusinessException("日期格式无效，请使用 YYYY-MM-DD 格式", code=400)
    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise BusinessException("日期无效，请检查年月日是否正确", code=400) from exc

    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if parsed < today - timedelta(days=30) or parsed > today + timedelta(days=90):
        raise BusinessException("日期超出可查询范围，请选择近 90 天内的日期", code=400)
    return parsed


def _validate_days(value: Any) -> int:
    if value is None:
        return 7
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 30:
        raise BusinessException("查询天数无效，请使用 1-30 之间的整数", code=400)
    return value


def _validate_int_range(
    value: Any, name: str, minimum: int, maximum: int, default: int
) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise BusinessException(
            f"{name}无效，请使用 {minimum}-{maximum} 之间的整数", code=400
        )
    return value


async def _require_student_role(
    db, user_id: int, action: str, tenant_id: int | None = None
) -> None:
    """第二关 Authorization（写操作专用）：仅学员角色可用。"""
    roles = await get_user_role_codes(db, user_id=user_id, tenant_id=tenant_id)
    if "student" not in roles:
        raise BusinessException(
            f"当前账号没有学员身份，无法{action}。请使用学员账号登录后再试。",
            code=403,
        )


# ============================================================
# 查询类 Tool
# ============================================================

STATUS_LABELS = {
    BookingStatus.BOOKED.value: "已预约",
    BookingStatus.CANCELLED.value: "已取消",
    BookingStatus.CHECKED_IN.value: "已签到",
    BookingStatus.COMPLETED.value: "已完成",
    BookingStatus.NO_SHOW.value: "未到场",
}

_COURSE_CATEGORIES = {"yoga", "dance", "fitness", "kids", "other"}
_COURSE_LEVELS = {"beginner", "intermediate", "advanced"}
_COURSE_CATEGORY_LABELS = {
    "yoga": "瑜伽",
    "dance": "舞蹈",
    "fitness": "健身",
    "kids": "少儿",
    "other": "其他",
}
_COURSE_LEVEL_LABELS = {
    "beginner": "入门",
    "intermediate": "进阶",
    "advanced": "高阶",
}
_BOOKING_STATUSES = {
    "booked": BookingStatus.BOOKED.value,
    "cancelled": BookingStatus.CANCELLED.value,
    "checked_in": BookingStatus.CHECKED_IN.value,
    "completed": BookingStatus.COMPLETED.value,
    "no_show": BookingStatus.NO_SHOW.value,
}

_TXN_OPERATION_TYPES = {
    "issue", "consume", "restore", "recharge", "refund", "adjust", "expire",
}
_CARD_OPS = {"activate", "unfreeze"}

_CARD_STATUS_LABELS = {
    CardStatus.PENDING.value: "未激活",
    CardStatus.ACTIVE.value: "正常",
    CardStatus.EXPIRED.value: "已过期",
    CardStatus.FROZEN.value: "已冻结",
    CardStatus.CANCELLED.value: "已作废",
}


@mcp.tool(name="query_courses", exclude_args=["user_id", "tenant_id"])
async def query_courses(
    keyword: str = "",
    category: str | None = None,
    level: str | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """MCP 客户端入口：只返回文本；Runtime 走 query_courses_impl 获取结构化 data。"""
    outcome = await query_courses_impl(
        keyword=keyword, category=category, level=level,
        user_id=user_id, tenant_id=tenant_id, idempotency_key=idempotency_key,
    )
    return outcome.text


async def query_courses_impl(
    keyword: str = "",
    category: str | None = None,
    level: str | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> ToolOutcome:
    """
    搜索课程列表，支持按关键词、分类、难度等级筛选

    Args:
        keyword: 搜索关键词，如'瑜伽'、'街舞'、'芭蕾'
        category: 舞蹈分类，可选值：yoga, dance, fitness, kids, other
        level: 难度等级，可选值：beginner, intermediate, advanced
    """
    async with SessionLocal() as db:
        await _gate(db, spec=TOOL_SPECS["query_courses"], user_id=user_id, tenant_id=tenant_id)
        _require_input(
            TOOL_SPECS["query_courses"],
            {"keyword": keyword, "category": category, "level": level},
        )

        keyword = _validate_text(keyword, "关键词", 50) or ""
        category = _validate_enum(category, "分类", _COURSE_CATEGORIES)
        level = _validate_enum(level, "难度等级", _COURSE_LEVELS)

        service = CourseService()
        result = await service.list_courses(
            db,
            keyword=keyword or None,
            category=category,
            level=level,
            status=1,
            page=1,
            page_size=10,
        )
        if not result.items:
            return ToolOutcome("success", "未找到匹配的课程", data={"items": []})

        lines = [f"共 {result.total} 门课程："]
        items: list[dict[str, Any]] = []
        for c in result.items:
            cat_label = _COURSE_CATEGORY_LABELS.get(c.category or "", "未分类")
            lvl_label = _COURSE_LEVEL_LABELS.get(c.level or "", "未知难度")
            duration = c.duration_minutes or 0
            price = c.price or 0
            lines.append(
                f"- {c.name}（{cat_label}·{lvl_label}）{duration}分钟 ¥{price}"
            )
            items.append(
                {
                    "course_id": int(c.id),
                    "name": str(c.name),
                    "category": cat_label,
                    "level": lvl_label,
                    "duration_minutes": int(duration),
                    "price": float(price),
                }
            )
        return ToolOutcome(
            "success", "\n".join(lines), data={"items": items, "total": result.total}
        )


async def query_schedules_impl(
    date: str | None = None,
    keyword: str = "",
    days: int = 7,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> ToolOutcome:
    """
    查询指定日期范围内的排期列表

    Args:
        date: 起始日期，格式 YYYY-MM-DD，默认今天
        keyword: 课程名称关键词
        days: 查询未来 N 天（1-30），默认 7 天
    """
    async with SessionLocal() as db:
        await _gate(db, spec=TOOL_SPECS["query_schedules"], user_id=user_id, tenant_id=tenant_id)
        _require_input(
            TOOL_SPECS["query_schedules"],
            {"date": date, "keyword": keyword, "days": days},
        )

        parsed_date = _parse_date(date)
        keyword_text = _validate_text(keyword, "关键词", 50) or ""
        days_value = _validate_days(days)

        service = ScheduleService()
        start_from = parsed_date or datetime.now()
        start_to = start_from + timedelta(days=days_value)

        result = await service.list_schedules(
            db,
            course_name=keyword_text or None,
            status=1,  # NORMAL
            start_from=start_from,
            start_to=start_to,
            page=1,
            page_size=20,
        )

        if not result.items:
            return ToolOutcome(
                "success",
                f"{start_from.strftime('%Y-%m-%d')} 至 {start_to.strftime('%Y-%m-%d')} 暂无排期",
                data={"schedules": []},
            )

        lines = [
            f"{start_from.strftime('%Y-%m-%d')} 至 {start_to.strftime('%Y-%m-%d')} "
            f"共 {result.total} 个排期："
        ]
        schedules: list[dict[str, Any]] = []
        # 输出格式必须与 AgentRuntime._parse_schedules 保持一致（Tool 文本契约）
        for s in result.items:
            date_str = s.start_at.strftime("%Y-%m-%d") if s.start_at else "待定"
            start_time = s.start_at.strftime("%H:%M") if s.start_at else "待定"
            end_time = s.end_at.strftime("%H:%M") if s.end_at else "待定"
            teacher = _safe_cell(s.teacher_name)
            remaining = max(int(s.capacity) - int(s.booked_count), 0)
            course_name = _safe_cell(s.course_name, default="课程")
            lines.append(
                f"- ID:{s.id} | {date_str} | {start_time}-{end_time} | "
                f"{teacher} | 剩余:{remaining} | {course_name}"
            )
            schedules.append(
                {
                    "id": s.id,
                    "date": date_str,
                    "time": f"{start_time}-{end_time}",
                    "teacher": teacher,
                    "remaining": remaining,
                    "course_name": course_name,
                }
            )
        # Runtime 优先消费 data；text 保留给 MCP 客户端与旧链路
        return ToolOutcome("success", "\n".join(lines), data={"schedules": schedules})


@mcp.tool(name="query_schedules", exclude_args=["user_id", "tenant_id"])
async def query_schedules(
    date: str | None = None,
    keyword: str = "",
    days: int = 7,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """MCP 客户端入口：只返回文本；Runtime 走 query_schedules_impl 获取结构化 data。"""
    outcome = await query_schedules_impl(
        date=date, keyword=keyword, days=days, user_id=user_id, tenant_id=tenant_id,
        idempotency_key=idempotency_key,
    )
    return outcome.text


@mcp.tool(name="get_my_bookings", exclude_args=["user_id", "tenant_id"])
async def get_my_bookings(
    status: str | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """
    查询当前用户的预约记录

    Args:
        status: 状态筛选，可选值：booked, cancelled, checked_in, completed, no_show
    """
    outcome = await get_my_bookings_impl(
        status=status, user_id=user_id, tenant_id=tenant_id, idempotency_key=idempotency_key,
    )
    return outcome.text


async def get_my_bookings_impl(
    status: str | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> ToolOutcome:
    async with SessionLocal() as db:
        ctx = await _gate(
            db, spec=TOOL_SPECS["get_my_bookings"], user_id=user_id, tenant_id=tenant_id
        )
        _require_input(TOOL_SPECS["get_my_bookings"], {"status": status})

        status_value = _validate_enum(status, "状态", set(_BOOKING_STATUSES))
        status_int = _BOOKING_STATUSES.get(status_value) if status_value else None

        service = BookingService()
        # self_only=True：即使 admin/teacher 调用，也只返回本人作为学员的预约
        result = await service.list_bookings(
            db,
            current_user={"user_id": ctx.user_id, "tenant_id": ctx.tenant_id},
            status=status_int,
            page=1,
            page_size=20,
            self_only=True,
        )

        if not result.items:
            return ToolOutcome("success", "暂无预约记录", data={"items": []})

        lines = [f"共 {result.total} 条预约记录："]
        items: list[dict[str, Any]] = []
        for b in result.items:
            status_label = STATUS_LABELS.get(b.status, f"状态{b.status}")
            course = _safe_cell(b.course_name, default="未知课程")
            time_str = ""
            if b.start_at:
                time_str = b.start_at.strftime("%m/%d %H:%M")
                if b.end_at:
                    time_str += f"-{b.end_at.strftime('%H:%M')}"
            teacher = f" 教师：{_safe_cell(b.teacher_name)}" if b.teacher_name else ""
            lines.append(f"- [{status_label}] {time_str} {course}{teacher}（预约ID: {b.id}）")
            items.append(
                {
                    "booking_id": int(b.id),
                    "course_name": course,
                    "start_at": b.start_at.isoformat() if b.start_at else None,
                    "status": status_label,
                }
            )
        return ToolOutcome(
            "success", "\n".join(lines), data={"items": items, "total": result.total}
        )


@mcp.tool(name="get_my_balance", exclude_args=["user_id", "tenant_id"])
async def get_my_balance(
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """查询当前用户的课时余额（数据由 membership Service 提供，Tool 不直连数据库）。"""
    async with SessionLocal() as db:
        ctx = await _gate(
            db, spec=TOOL_SPECS["get_my_balance"], user_id=user_id, tenant_id=tenant_id
        )

        balance = await MembershipCardService().get_user_balance(
            db,
            student_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
        )
        text = (
            f"您的课时余额（仅统计次卡）：\n总购买：{balance['total']} 课时\n"
            f"已消耗：{balance['used']} 课时\n剩余：{balance['remaining']} 课时"
        )
        unlimited = int(balance.get("unlimited_count") or 0)
        if unlimited:
            text += f"\n另有 {unlimited} 张期限卡（不限次数），可用「我的会员卡」查看有效期"
        return text


@mcp.tool(name="get_my_cards", exclude_args=["user_id", "tenant_id"])
async def get_my_cards(
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """查询当前用户本人的有效会员卡（含次卡课时与期限卡有效期）。"""
    outcome = await get_my_cards_impl(
        user_id=user_id, tenant_id=tenant_id, idempotency_key=idempotency_key,
    )
    return outcome.text


async def get_my_cards_impl(
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> ToolOutcome:
    async with SessionLocal() as db:
        ctx = await _gate(
            db, spec=TOOL_SPECS["get_my_cards"], user_id=user_id, tenant_id=tenant_id
        )

        cards = await MembershipCardService().list_my_active_cards(
            db, student_id=ctx.user_id, tenant_id=ctx.tenant_id
        )
        if not cards:
            return ToolOutcome(
                "success", "您当前没有有效期内的会员卡", data={"items": []}
            )

        now = datetime.now(UTC)
        lines = [f"您当前有 {len(cards)} 张有效会员卡："]
        items: list[dict[str, Any]] = []
        for card in cards:
            name = _safe_cell(card.get("product_name"), default="会员卡")
            parts = [name]
            card_no = _safe_cell(card.get("card_no"), default="")
            if card_no:
                parts.append(f"卡号 {card_no}")
            remaining = card.get("remaining_credits")
            if remaining is None:
                parts.append("不限次数")
            else:
                parts.append(f"剩余 {remaining} 课时")
            expire_at = card.get("expire_at")
            expire_at_str = None
            if expire_at is not None:
                cmp_now = now if expire_at.tzinfo else now.replace(tzinfo=None)
                days_left = max((expire_at - cmp_now).days, 0)
                expire_at_str = expire_at.strftime("%Y-%m-%d")
                parts.append(f"有效期至 {expire_at_str}（剩 {days_left} 天）")
            lines.append("- " + " · ".join(parts))
            items.append(
                {
                    "card_id": int(card.get("id") or 0),
                    "card_name": name,
                    "remaining_credits": remaining,
                    "expire_at": expire_at_str,
                }
            )
        return ToolOutcome(
            "success", "\n".join(lines), data={"items": items}
        )


@mcp.tool(name="get_schedule_detail", exclude_args=["user_id", "tenant_id"])
async def get_schedule_detail(
    schedule_id: int | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """查询指定排期的详情：课程名、老师、教室、时间、容量、已约、剩余名额。"""
    outcome = await get_schedule_detail_impl(
        schedule_id=schedule_id, user_id=user_id, tenant_id=tenant_id,
        idempotency_key=idempotency_key,
    )
    return outcome.text


async def get_schedule_detail_impl(
    schedule_id: int | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> ToolOutcome:
    async with SessionLocal() as db:
        ctx = await _gate(
            db,
            spec=TOOL_SPECS["get_schedule_detail"],
            user_id=user_id,
            tenant_id=tenant_id,
        )
        _require_input(
            TOOL_SPECS["get_schedule_detail"], {"schedule_id": schedule_id}
        )
        schedule_id = _validate_id(schedule_id, "排期")

        schedule = await ScheduleService().get_schedule_by_id(db, schedule_id)
        if schedule.tenant_id != ctx.tenant_id:
            # 跨租户不泄露存在性，统一为不存在
            raise ToolBusinessError("排期不存在", code=404, error_type="ScheduleNotFound")

        remaining = max(int(schedule.capacity) - int(schedule.booked_count), 0)
        start = schedule.start_at.strftime("%Y-%m-%d %H:%M") if schedule.start_at else "待定"
        end = schedule.end_at.strftime("%H:%M") if schedule.end_at else "待定"
        course_name = _safe_cell(schedule.course_name, default="课程")
        teacher = _safe_cell(schedule.teacher_name, default="待定")
        classroom = _safe_cell(schedule.classroom_name, default="待定")
        lines = [
            f"排期 {schedule.id} 详情：",
            f"课程：{course_name}",
            f"老师：{teacher}",
            f"教室：{classroom}",
            f"时间：{start} - {end}",
            f"容量：{schedule.capacity} 人",
            f"已约：{schedule.booked_count} 人",
            f"剩余名额：{remaining} 人",
        ]
        data = {
            "schedule_id": int(schedule.id),
            "course_name": course_name,
            "teacher_name": teacher,
            "classroom_name": classroom,
            "start_at": start,
            "end_at": end,
            "capacity": int(schedule.capacity),
            "booked_count": int(schedule.booked_count),
            "remaining": remaining,
        }
        return ToolOutcome("success", "\n".join(lines), data=data)


@mcp.tool(name="get_booking_policy", exclude_args=["user_id", "tenant_id"])
async def get_booking_policy(
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """查询当前机构的预约规则。"""
    async with SessionLocal() as db:
        ctx = await _gate(
            db,
            spec=TOOL_SPECS["get_booking_policy"],
            user_id=user_id,
            tenant_id=tenant_id,
        )

        settings = await TenantService().get_settings(db, ctx.tenant_id)
        cancel_minutes = settings.get("booking_cancel_minutes", 90)
        advance_days = settings.get("booking_advance_days", 14)
        min_students = settings.get("regular_min_students", 4)
        regular_cancel = settings.get("regular_cancel_minutes", 90)
        lines = [
            f"预约提前天数：{advance_days} 天内可预约",
            f"取消提前分钟数：开课前 {cancel_minutes} 分钟前可取消",
            f"普通课最少开班人数：{min_students} 人",
            f"普通课取消提前分钟数：开课前 {regular_cancel} 分钟前可取消",
        ]
        return "\n".join(lines)


@mcp.tool(name="get_my_card_transactions", exclude_args=["user_id", "tenant_id"])
async def get_my_card_transactions(
    card_id: int | None = None,
    operation_type: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """查询当前用户会员卡的消费流水（可按卡 ID / 操作类型筛选）。"""
    outcome = await get_my_card_transactions_impl(
        card_id=card_id, operation_type=operation_type, page=page, page_size=page_size,
        user_id=user_id, tenant_id=tenant_id, idempotency_key=idempotency_key,
    )
    return outcome.text


async def get_my_card_transactions_impl(
    card_id: int | None = None,
    operation_type: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> ToolOutcome:
    async with SessionLocal() as db:
        ctx = await _gate(
            db,
            spec=TOOL_SPECS["get_my_card_transactions"],
            user_id=user_id,
            tenant_id=tenant_id,
        )
        _require_input(
            TOOL_SPECS["get_my_card_transactions"],
            {
                "card_id": card_id,
                "operation_type": operation_type,
                "page": page,
                "page_size": page_size,
            },
        )

        if card_id is not None:
            card_id = _validate_id(card_id, "会员卡")
        operation_type = _validate_enum(operation_type, "操作类型", _TXN_OPERATION_TYPES)
        page_value = _validate_int_range(page, "页码", 1, 1000, 1)
        page_size_value = _validate_int_range(page_size, "每页条数", 1, 50, 20)

        result = await MembershipCardService().list_transactions_for_requester(
            db,
            ctx.tenant_id,
            requester_user_id=ctx.user_id,
            card_id=card_id,
            operation_type=operation_type,
            page=page_value,
            page_size=page_size_value,
        )

        items = result.get("items", []) or []
        # 单页最多 50 行，这里再防御性截断，避免异常大结果
        items = items[:50]
        total = int(result.get("total") or 0)
        if not items:
            return ToolOutcome("success", "暂无消费流水记录", data={"items": [], "total": 0})

        op_labels = {
            "issue": "开卡", "consume": "扣课", "restore": "回补",
            "recharge": "充值", "refund": "退款", "adjust": "调整", "expire": "过期",
        }
        lines = [f"共 {total} 条流水（第 {page_value} 页）："]
        block_items: list[dict[str, Any]] = []
        for txn in items:
            op = _safe_cell(str(getattr(txn, "operation_type", "")), default="")
            label = op_labels.get(op, op)
            amount = getattr(txn, "change_amount", None)
            amount_str = f"{amount}" if amount is not None else "0"
            balance = getattr(txn, "balance_after", None)
            balance_str = f" 余额:{balance}" if balance is not None else ""
            created = getattr(txn, "created_at", None)
            time_str = ""
            if created:
                try:
                    time_str = created.strftime("%m/%d %H:%M")
                except AttributeError:
                    time_str = str(created)[:16]
            remark = _safe_cell(getattr(txn, "remark", None), default="")
            lines.append(
                f"- [{label}] {time_str} 变动:{amount_str}{balance_str}"
                + (f" 备注:{remark}" if remark else "")
            )
            block_items.append(
                {
                    "time": time_str,
                    "operation_type": label,
                    "change_amount": amount if amount is not None else 0,
                    "balance_after": balance,
                    "card_name": _safe_cell(getattr(txn, "card_name", None), default=""),
                }
            )
        return ToolOutcome(
            "success", "\n".join(lines),
            data={"items": block_items, "total": total, "page": page_value},
        )


@mcp.tool(name="recommend_card_for_schedule", exclude_args=["user_id", "tenant_id"])
async def recommend_card_for_schedule(
    schedule_id: int | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """为指定排期推荐当前用户可用的会员卡，并返回不可用原因。"""
    outcome = await recommend_card_for_schedule_impl(
        schedule_id=schedule_id, user_id=user_id, tenant_id=tenant_id,
        idempotency_key=idempotency_key,
    )
    return outcome.text


async def recommend_card_for_schedule_impl(
    schedule_id: int | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> ToolOutcome:
    async with SessionLocal() as db:
        ctx = await _gate(
            db,
            spec=TOOL_SPECS["recommend_card_for_schedule"],
            user_id=user_id,
            tenant_id=tenant_id,
        )
        _require_input(
            TOOL_SPECS["recommend_card_for_schedule"], {"schedule_id": schedule_id}
        )
        schedule_id = _validate_id(schedule_id, "排期")

        result = await MembershipCardService().recommend_card_for_schedule(
            db, ctx.user_id, ctx.tenant_id, schedule_id
        )

        recommended_id = result.get("recommended_card_id")
        available = result.get("available_cards") or []
        message = result.get("message") or ""

        if recommended_id and available:
            card = available[0]
            name = _safe_cell(getattr(card, "product_name", None) or "会员卡", default="会员卡")
            remaining = getattr(card, "remaining_credits", None)
            remaining_str = "不限次数" if remaining is None else f"剩余 {remaining} 课时"
            lines = [
                f"推荐使用：{name}（卡ID:{recommended_id}，{remaining_str}）",
            ]
            if message:
                lines.append(message)
            expire_at_val = getattr(card, "expire_at", None)
            if expire_at_val is None:
                expire_at_str = None
            elif isinstance(expire_at_val, str):
                expire_at_str = expire_at_val[:10]
            else:
                expire_at_str = expire_at_val.strftime("%Y-%m-%d")
            data = {
                "card_id": int(recommended_id),
                "card_name": name,
                "remaining_credits": remaining,
                "expire_at": expire_at_str,
                "available_reason": message or "该卡可用于此排期",
            }
            return ToolOutcome("success", "\n".join(lines), data=data)

        return ToolOutcome(
            "success",
            message or "没有可用于该排期的会员卡",
            data={"available_reason": message or "没有可用于该排期的会员卡"},
        )


# ============================================================
# 操作类 Tool（幂等依赖 Service 层事务 / 行锁，不在 Tool 层另造写法）
# ============================================================


@mcp.tool(name="create_booking", exclude_args=["user_id", "tenant_id"])
async def create_booking(
    schedule_id: int | None = None,
    membership_card_id: int | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """
    为当前用户预约指定排期的课程

    Args:
        schedule_id: 排期 ID
        membership_card_id: 会员卡 ID（私教课必填，普通课可空）
    """
    async with SessionLocal() as db:
        ctx = await _gate(
            db, spec=TOOL_SPECS["create_booking"], user_id=user_id, tenant_id=tenant_id
        )
        # 写操作以本人学员身份落账：主体身份约束（非 RBAC 功能授权）
        await _require_student_role(db, ctx.user_id, "预约课程", tenant_id=ctx.tenant_id)
        _require_input(
            TOOL_SPECS["create_booking"],
            {"schedule_id": schedule_id, "membership_card_id": membership_card_id},
        )

        schedule_id = _validate_id(schedule_id, "排期")
        if membership_card_id is not None:
            membership_card_id = _validate_id(membership_card_id, "会员卡")

        auto_card_note = ""
        if membership_card_id is None:
            # 私教课必须使用私教次卡：卡是否可用与排序由 Service 判定，这里只做转交
            schedule = await ScheduleService().get_schedule_by_id(db, schedule_id)
            if schedule.tenant_id != ctx.tenant_id:
                raise ToolBusinessError("排期不存在", code=404, error_type="ScheduleNotFound")
            if schedule.course_type_code == "private":
                recommend = await MembershipCardService().recommend_card_for_schedule(
                    db, ctx.user_id, ctx.tenant_id, schedule_id
                )
                recommended_card_id = recommend.get("recommended_card_id")
                if not recommended_card_id:
                    raise ToolBusinessError(
                        recommend.get("message") or "没有可用于该课程的会员卡",
                        code=400,
                        error_type="NoUsableCard",
                    )
                membership_card_id = recommended_card_id
                auto_card_note = "\n（已自动使用匹配的私教卡）"

        booking_data = BookingCreate(
            schedule_id=schedule_id,
            source="self",
            membership_card_id=membership_card_id,
        )
        result = await BookingService().create_booking(
            db,
            data=booking_data,
            student_id=ctx.user_id,
        )
        time_str = ""
        if result.start_at:
            time_str = result.start_at.strftime("%m/%d %H:%M")
        return (
            f"预约成功！\n课程：{result.course_name}\n时间：{time_str}\n"
            f"预约ID：{result.id}{auto_card_note}"
        )


@mcp.tool(name="cancel_booking", exclude_args=["user_id", "tenant_id"])
async def cancel_booking(
    booking_id: int | None = None,
    reason: str | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """
    取消当前用户的指定预约

    Args:
        booking_id: 预约 ID
        reason: 取消原因（<=200 字）
    """
    async with SessionLocal() as db:
        ctx = await _gate(
            db, spec=TOOL_SPECS["cancel_booking"], user_id=user_id, tenant_id=tenant_id
        )
        await _require_student_role(db, ctx.user_id, "取消预约", tenant_id=ctx.tenant_id)
        _require_input(
            TOOL_SPECS["cancel_booking"],
            {"booking_id": booking_id, "reason": reason},
        )

        booking_id = _validate_id(booking_id, "预约")
        reason = _validate_text(reason, "取消原因", 200)

        result = await BookingService().cancel_booking(
            db,
            booking_id=booking_id,
            student_id=ctx.user_id,
            reason=reason,
        )
        return f"取消成功！\n课程：{result.course_name}\n预约ID：{result.id}"


@mcp.tool(name="reschedule_booking", exclude_args=["user_id", "tenant_id"])
async def reschedule_booking(
    booking_id: int | None = None,
    new_schedule_id: int | None = None,
    new_membership_card_id: int | None = None,
    reason: str | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """
    改期或改派当前用户的指定预约

    Args:
        booking_id: 原预约 ID
        new_schedule_id: 目标排期 ID（与原排期相同=同排期改派）
        new_membership_card_id: 目标会员卡 ID；不传=沿用原卡
        reason: 改期/改派原因（<=200 字）
    """
    async with SessionLocal() as db:
        ctx = await _gate(
            db,
            spec=TOOL_SPECS["reschedule_booking"],
            user_id=user_id,
            tenant_id=tenant_id,
        )
        await _require_student_role(db, ctx.user_id, "改期预约", tenant_id=ctx.tenant_id)
        _require_input(
            TOOL_SPECS["reschedule_booking"],
            {
                "booking_id": booking_id,
                "new_schedule_id": new_schedule_id,
                "new_membership_card_id": new_membership_card_id,
                "reason": reason,
            },
        )

        booking_id = _validate_id(booking_id, "预约")
        new_schedule_id = _validate_id(new_schedule_id, "目标排期")
        if new_membership_card_id is not None:
            new_membership_card_id = _validate_id(new_membership_card_id, "目标会员卡")
        reason = _validate_text(reason, "改期原因", 200)

        # 归属 / 状态 / 容量 / 冲突 / 幂等重放全部由 Service 层事务内校验，
        # Tool 不自行判断归属、不绕过事务。
        data = BookingRescheduleRequest(
            new_schedule_id=new_schedule_id,
            new_membership_card_id=new_membership_card_id,
            reason=reason,
        )
        result = await BookingService().reschedule_booking(
            db,
            booking_id=booking_id,
            data=data,
            current_user={"user_id": ctx.user_id, "tenant_id": ctx.tenant_id},
            idempotency_key=idempotency_key,
        )

        booking = result.booking
        time_str = ""
        if booking.start_at:
            time_str = booking.start_at.strftime("%m/%d %H:%M")
            if booking.end_at:
                time_str += f"-{booking.end_at.strftime('%H:%M')}"
        mode_label = "改期成功" if result.mode == "reschedule" else "改派成功"
        course_name = _safe_cell(booking.course_name, default="课程")
        return (
            f"{mode_label}！\n课程：{course_name}\n时间：{time_str}\n"
            f"新预约ID：{booking.id}"
        )


@mcp.tool(name="manage_my_card", exclude_args=["user_id", "tenant_id"])
async def manage_my_card(
    card_id: int | None = None,
    op: str | None = None,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> str:
    """
    管理当前用户本人的会员卡状态

    Args:
        card_id: 会员卡 ID
        op: 操作类型，activate=激活 / unfreeze=解冻
    """
    async with SessionLocal() as db:
        ctx = await _gate(
            db,
            spec=TOOL_SPECS["manage_my_card"],
            user_id=user_id,
            tenant_id=tenant_id,
        )
        await _require_student_role(db, ctx.user_id, "管理会员卡", tenant_id=ctx.tenant_id)
        _require_input(
            TOOL_SPECS["manage_my_card"],
            {"card_id": card_id, "op": op},
        )

        card_id = _validate_id(card_id, "会员卡")
        # op 非法值直接在 Tool 层拒绝，不进 Service（避免无效写请求占用事务）
        if op not in _CARD_OPS:
            raise ToolBusinessError(
                "操作类型无效，仅支持 activate（激活）或 unfreeze（解冻）",
                code=400,
                error_type="InputValidationError",
            )

        service = MembershipCardService()
        if op == "activate":
            card = await service.activate_card(db, card_id, ctx.tenant_id, student_id=ctx.user_id)
            action = "激活"
        else:
            card = await service.student_unfreeze_card(
                db, card_id, ctx.tenant_id, student_id=ctx.user_id
            )
            action = "解冻"
        await db.commit()

        status_label = _CARD_STATUS_LABELS.get(int(card.status), f"状态{card.status}")
        name = _safe_cell(
            getattr(card, "product_name", None) or "会员卡", default="会员卡"
        )
        remaining = getattr(card, "remaining_credits", None)
        remaining_str = ""
        if remaining is not None:
            remaining_str = f"，剩余 {remaining} 课时"
        return f"{action}成功！\n会员卡：{name}\n状态：{status_label}{remaining_str}"


@mcp.tool(name="query_expiring_cards", exclude_args=["user_id", "tenant_id"])
async def query_expiring_cards(
    days: int = 7,
    credits_threshold: int = 3,
    limit: int = 20,
    user_id: int | None = None,
    tenant_id: int | None = None,
    idempotency_key: str | None = None,
) -> ToolOutcome:
    """
    查询即将到期或剩余课时不足的会员卡（续费提醒用）

    Args:
        days: 未来 N 天内到期，1-90，默认 7
        credits_threshold: 剩余课时不超过该值即预警，0-100，默认 3
        limit: 返回条数上限，1-50，默认 20
    """
    async with SessionLocal() as db:
        ctx = await _gate(
            db,
            spec=TOOL_SPECS["query_expiring_cards"],
            user_id=user_id,
            tenant_id=tenant_id,
        )
        _require_input(
            TOOL_SPECS["query_expiring_cards"],
            {"days": days, "credits_threshold": credits_threshold, "limit": limit},
        )

        days_value = _validate_int_range(days, "预警天数", 1, 90, 7)
        threshold = _validate_int_range(credits_threshold, "课时阈值", 0, 100, 3)
        limit_value = _validate_int_range(limit, "返回条数", 1, 50, 20)

        # 数据范围（不是授权）：管理员看全租户，教师只看自己排期下的学员
        scope_ids = await _renewal_alert_scope(db, ctx)
        if scope_ids == []:
            return ToolOutcome("success", "暂无需要续费提醒的会员卡", data={"items": []})

        from app.modules.membership.service import membership_card_service

        items = await membership_card_service.list_renewal_alerts(
            db,
            ctx.tenant_id,
            days=days_value,
            credits_threshold=threshold,
            limit=limit_value,
            student_ids=scope_ids,
        )
        if not items:
            return ToolOutcome("success", "暂无需要续费提醒的会员卡", data={"items": []})

        lines = [f"共 {len(items)} 张会员卡需要关注："]
        for item in items:
            remaining = item.get("remaining_credits")
            days_left = item.get("days_left")
            parts = [
                f"- {_safe_cell(item.get('student_name'))}",
                _safe_cell(item.get("product_name")),
            ]
            parts.append("剩余不限课时" if remaining is None else f"剩余 {remaining} 课时")
            if days_left is not None:
                parts.append(f"{days_left} 天后到期")
            lines.append(" · ".join(parts))

        safe_items = [
            {
                "card_id": item["card_id"],
                "student_id": item["student_id"],
                # 结构化结果会进入 tool_executions / 复用缓存：姓名只保留脱敏形式
                "student_name": mask_person_name(item.get("student_name")),
                "product_name": item["product_name"],
                "remaining_credits": item.get("remaining_credits"),
                "days_left": item.get("days_left"),
            }
            for item in items
        ]
        # 落库只存摘要：第三方学员姓名 / 卡明细不进入 tool_executions.result_text
        audit_text = (
            f"续费预警清单已生成：共 {len(items)} 张会员卡需要关注（明细不落库），"
            f"卡ID：{','.join(str(item['card_id']) for item in items[:20])}"
        )
        return ToolOutcome(
            "success", "\n".join(lines), data={"items": safe_items}, audit_text=audit_text
        )


async def _renewal_alert_scope(db, ctx: ToolContext) -> list[int] | None:
    """续费预警的数据范围（不是授权，授权已由 ``_authorize`` 完成）。

    - 管理员 / 超级管理员：``None`` 表示全租户；
    - 教师：仅本人排期下出现过的学员（``BookingService`` 提供归属查询）；
    - 其他角色：空列表（无数据可返回，视同空结果）。
    """
    roles = await get_user_role_codes(db, user_id=ctx.user_id, tenant_id=ctx.tenant_id)
    if roles & {"admin", "super_admin"}:
        return None
    if "teacher" in roles:
        return await BookingService().list_teacher_student_ids(
            db, teacher_id=ctx.user_id, tenant_id=ctx.tenant_id
        )
    return []


# ============================================================
# 统一执行入口（Runtime / MCP 客户端唯一调用路径）
# ============================================================


def _safe_cell(value: str | None, default: str = "待定", limit: int = 40) -> str:
    """把数据库字段安全嵌入单行文本协议：去换行、避免竖线伪造列分隔、限制长度。"""
    text = (value or "").strip().replace("\r", " ").replace("\n", " ")
    text = text.replace("|", "｜")
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:limit] or default


def _filter_arguments(spec: ToolSpec, arguments: dict[str, Any]) -> dict[str, Any]:
    """只接受契约声明的业务入参，忽略身份字段等未声明参数。"""
    return {key: value for key, value in arguments.items() if key in spec.input_fields}


def _is_argument_binding_error(handler, args: dict[str, Any]) -> bool:
    """判断 TypeError 是否由"参数与签名不匹配"引起（缺参 / 多参 / 参数名漂移）。

    只有绑定失败才降级为入参错误；handler 内部逻辑抛出的 TypeError 仍按系统错误处理，
    避免把真实缺陷误记成用户入参问题。
    """
    try:
        signature = inspect.signature(handler)
    except (TypeError, ValueError):  # pragma: no cover - 内建/装饰器不可内省
        return False
    try:
        signature.bind(**args, user_id=None, tenant_id=None, idempotency_key=None)
    except TypeError:
        return True
    return False


async def execute_tool(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> ToolOutcome:
    """统一执行入口：调 Tool → 统一错误封套。

    身份信任边界：
      - 本函数不接受 user_id / tenant_id / ToolContext 等身份参数；
      - 可信身份只能由已认证宿主（AgentRuntime / 测试）通过 ``tool_context``
        绑定到 ContextVar 后传入，避免模型、前端或任意调用方伪造身份；
      - 未绑定可信上下文时一律拒绝执行，绝不回退全表 / 跨租户查询。

    失败不抛异常：业务错误 / 系统错误都转成对用户安全的文本，
    Runtime 据此记录 trace 状态。
    """
    spec = TOOL_SPECS.get(tool_name)
    if spec is None:
        return ToolOutcome("system_error", GENERIC_ERROR_TEXT, error_type="UnknownTool")

    ctx = _tool_ctx.get()
    if ctx is None:
        # stdio 独立运行且宿主未注入可信上下文：拒绝执行，绝不回退全表/跨租户
        return ToolOutcome(
            "business_error", LOGIN_REQUIRED_TEXT, code=401, error_type="AuthenticationError"
        )
    if _invalid_positive_int(ctx.user_id) or _invalid_positive_int(ctx.tenant_id):
        return ToolOutcome(
            "business_error", LOGIN_REQUIRED_TEXT, code=401, error_type="AuthenticationError"
        )

    # 绑定前就已存在的用户 / 租户上下文（HTTP 请求由 get_current_user 写入）必须与
    # ToolContext 一致，否则拒绝：防止上层上下文被污染后静默覆盖成他人身份。
    # stdio 独立运行时两者均为 None，由宿主显式注入，不做比对。
    request_tenant = get_tenant_id()
    request_user = _user_id_var.get()
    if request_tenant is not None and request_tenant != ctx.tenant_id:
        logger.warning("[MCP] tenant context mismatch: ctx=%s request=%s", ctx.tenant_id, request_tenant)
        return ToolOutcome(
            "business_error",
            "租户上下文校验失败，请重新登录",
            code=403,
            error_type="TenantMismatch",
        )
    if request_user is not None and request_user != ctx.user_id:
        logger.warning("[MCP] user context mismatch: ctx=%s request=%s", ctx.user_id, request_user)
        return ToolOutcome(
            "business_error",
            "用户上下文校验失败，请重新登录",
            code=403,
            error_type="UserMismatch",
        )

    args = _filter_arguments(spec, arguments or {})
    handler = globals().get(spec.handler_name)
    if handler is None or not callable(handler):
        # 注册表与实现漂移：宁可失败也不静默跳过（避免绕过四关）
        logger.error(
            "[MCP] tool handler missing: tool=%s, handler=%s",
            tool_name,
            spec.handler_name,
        )
        return ToolOutcome(
            "system_error", GENERIC_ERROR_TEXT, error_type="ToolHandlerMissing"
        )

    with tool_context(ctx):
        try:
            result = await handler(
                **args,
                user_id=ctx.user_id,
                tenant_id=ctx.tenant_id,
                idempotency_key=ctx.idempotency_key,
            )
            if isinstance(result, ToolOutcome):
                return result
            return ToolOutcome("success", result)
        except ToolBusinessError as exc:
            # Tool 主动表达的业务失败：转成 business_error，Runtime 不再走成功分支
            return ToolOutcome(
                "business_error",
                _sanitize_business_message(exc.message),
                code=exc.code,
                error_type=exc.error_type,
            )
        except DanceSaasException as exc:
            # 业务异常（含 NotFound / Validation / Permission）→ 可读文本，不回显内部细节
            return ToolOutcome(
                "business_error",
                _sanitize_business_message(exc.msg),
                code=exc.code,
                error_type=type(exc).__name__,
            )
        except TypeError as exc:
            # 入参兜底（A-3）：handler 偏移导致缺参/多参时抛 TypeError，
            # 这里是参数问题而不是系统故障，必须记 business_error（InputValidationError）。
            if _is_argument_binding_error(handler, args):
                logger.warning(
                    "[MCP] tool arguments rejected by signature: tool=%s", tool_name
                )
                return ToolOutcome(
                    "business_error",
                    "参数不完整或格式不正确，请补充后重试",
                    code=400,
                    error_type="InputValidationError",
                )
            logger.error(
                "[MCP] tool failed with TypeError inside handler: tool=%s", tool_name
            )
            return ToolOutcome(
                "system_error", GENERIC_ERROR_TEXT, error_type=type(exc).__name__
            )
        except Exception as exc:
            # 系统错误：内部细节只进日志，用户侧只看到统一兜底提示
            logger.error(
                "[MCP] tool execution failed: tool=%s, error_type=%s",
                tool_name,
                type(exc).__name__,
            )
            return ToolOutcome(
                "system_error", GENERIC_ERROR_TEXT, error_type=type(exc).__name__
            )


if __name__ == "__main__":
    # stdio 独立运行：没有可信上下文，所有 Tool 会返回“请先登录”，不会退化为全表查询
    mcp.run(transport="stdio")
