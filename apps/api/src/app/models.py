"""
所有 SQLAlchemy 模型的统一导入入口

Alembic 需要导入此文件以检测所有模型。
新增模型时，只需在此处添加导入即可。
"""

# AI Tool 执行审计（依赖 tenants 表先注册）
from app.ai.harness.models import ToolExecution  # noqa: F401

# 核心模型
# 角色权限模型（在 auth 模块中）
from app.modules.auth.models import Permission, Role, RolePermission, UserRole, WechatAccount

# 业务模型
from app.modules.booking.models import Booking, IdempotencyKey
from app.modules.course.models import Classroom, Course

# 首页配置（FK operator_id → users.id，依赖 User 先注册）
from app.modules.home_config.models import HomeConfig

# 会员卡模块
from app.modules.membership.models import (
    MembershipCard,
    MembershipCardFreeze,
    MembershipCardProduct,
    MembershipCardTransaction,
)
from app.modules.notification.models import AuditLog, Notification  # noqa: F401
from app.modules.order.models import Order
from app.modules.payment.models import Payment
from app.modules.schedule.models import CourseSchedule
from app.modules.student.models import StudentProfile

# 异步任务队列（依赖 Tenant 先注册）
from app.modules.task.models import JobQueue  # noqa: F401
from app.modules.teacher.models import TeacherProfile
from app.modules.tenant.models import Tenant

# 文件上传（依赖 users 表先注册）
from app.modules.upload.models import FileObject
from app.modules.user.models import User

__all__ = [
    # 核心
    "Tenant",
    "User",
    # 角色权限
    "Role",
    "Permission",
    "UserRole",
    "RolePermission",
    # 业务
    "Course",
    "CourseSchedule",
    "Classroom",
    "Booking",
    "IdempotencyKey",
    "Order",
    "Payment",
    "TeacherProfile",
    "StudentProfile",
    # 会员卡
    "MembershipCardProduct",
    "MembershipCard",
    "MembershipCardTransaction",
    "MembershipCardFreeze",
    # 其他
    "AuditLog",
    "WechatAccount",
    "FileObject",
    # 异步任务
    "JobQueue",
    # 首页配置
    "HomeConfig",
    # AI 审计
    "ToolExecution",
]
