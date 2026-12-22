"""T-MA-09 学员端 AI 工具跨租户 / 越权集成测试（真实 DB / Redis）。

覆盖：
1. 跨租户：A 租户学员调 B 租户的 schedule_id / card_id / booking_id → 拒绝且不泄露存在性
2. 同租户越权：A 学员调 B 学员（同租户）的 card_id / booking_id → 拒绝
3. 输出安全：错误文本不含 Traceback / SQL / 内部堆栈
4. 未认证（无 ToolContext）→ 401 拒绝

数据隔离：
- 租户 B（slug=ma09-cross-tenant）及其学员 / 卡 / 排期 / 预约由本模块 fixture 自建并清理
- 同租户第二学员（tenant A）同样自建并清理
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.ai.mcp_server import ToolContext, execute_tool, tool_context
from app.core.config import get_settings
from app.core.security import hash_password
from app.core.tenant_context import set_tenant_id
from app.modules.auth.models import Role, UserRole
from app.modules.booking.models import Booking, BookingStatus
from app.modules.course.models import Course
from app.modules.membership.models import (
    CardStatus,
    CardType,
    MembershipCard,
    MembershipCardTransaction,
)
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.tenant.models import Tenant, TenantStatus
from app.modules.user.models import User, UserStatus

settings = get_settings()

TENANT_A_SLUG = "dance-school"
TENANT_B_SLUG = "ma09-cross-tenant"
PASSWORD = "Test@123456"

# 内部细节特征（必须不出现在 Tool 返回文本中）
_LEAK_PATTERNS = ("Traceback", "SELECT ", "INSERT ", "UPDATE ", "DELETE ", "FROM ", "WHERE ")


def _assert_no_leak(text: str) -> None:
    """错误文本不得包含内部堆栈 / SQL 特征。"""
    for pat in _LEAK_PATTERNS:
        assert pat not in text, f"返回文本泄露内部信息: {pat!r}"


@pytest.fixture
async def auth_env():
    """每个用例独立数据：
    - 租户 B：1 学员 + 1 课程 + 1 排期 + 1 张次卡 + 1 预约
    - 租户 A 第二学员：1 张次卡 + 1 预约（用于同租户越权）
    """
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=3, max_overflow=5, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    created: dict[str, list] = {
        "tenant_b_ids": [],
        "tenant_b_users": [],
        "tenant_b_bookings": [],
        "tenant_a_second_user": None,
        "tenant_a_cards": [],
        "tenant_a_bookings": [],
    }
    now = datetime.now(UTC)

    async with session_factory() as session:
        # ---- 租户 A 基线 ----
        tenant_a = (
            await session.execute(select(Tenant).where(Tenant.slug == TENANT_A_SLUG))
        ).scalar_one()
        student_a = (
            await session.execute(select(User).where(User.phone == "13900139001"))
        ).scalar_one()
        student_role_a = (
            await session.execute(
                select(Role).where(Role.tenant_id == tenant_a.id, Role.code == "student")
            )
        ).scalar_one()

        # ---- 租户 A 第二学员（同租户越权目标） ----
        second_phone = f"139{uuid4().int % 100000000:08d}"
        second_student = User(
            tenant_id=tenant_a.id,
            phone=second_phone,
            password_hash=hash_password(PASSWORD),
            nickname="MA09第二学员",
            platform_role="student",
            status=UserStatus.ACTIVE.value,
        )
        session.add(second_student)
        await session.flush()
        session.add(UserRole(user_id=second_student.id, role_id=student_role_a.id))

        second_card = MembershipCard(
            tenant_id=tenant_a.id,
            student_id=second_student.id,
            card_type=CardType.COUNT.value,
            total_credits=20,
            used_credits=1,
            applicable_course_type_code="dance",
            status=CardStatus.ACTIVE.value,
            valid_from=now - timedelta(days=1),
            expire_at=now + timedelta(days=365),
        )
        session.add(second_card)
        await session.flush()
        created["tenant_a_cards"].append(second_card.id)

        # A 租户共享课程 + 排期（第二学员的预约挂在这里）
        course_a = Course(
            tenant_id=tenant_a.id,
            name=f"MA09越权测试课-{uuid4().hex[:6]}",
            category="dance",
            course_type_code="dance",
            level="beginner",
            duration_minutes=60,
            price=0,
            status=1,
        )
        session.add(course_a)
        await session.flush()

        schedule_a = CourseSchedule(
            tenant_id=tenant_a.id,
            course_id=course_a.id,
            teacher_id=student_a.id,
            start_at=now + timedelta(days=3),
            end_at=now + timedelta(days=3, hours=1),
            capacity=10,
            booked_count=0,
            status=ScheduleStatus.NORMAL.value,
        )
        session.add(schedule_a)
        await session.flush()

        second_booking = Booking(
            tenant_id=tenant_a.id,
            schedule_id=schedule_a.id,
            student_id=second_student.id,
            status=BookingStatus.BOOKED.value,
            source="self",
            membership_card_id=second_card.id,
        )
        session.add(second_booking)
        await session.flush()
        created["tenant_a_bookings"].append(second_booking.id)
        created["tenant_a_second_user"] = second_student.id
        created["tenant_a_schedule_id"] = schedule_a.id
        created["tenant_a_course_id"] = course_a.id

        # ---- 租户 B ----
        tenant_b = Tenant(
            name="MA09跨租户隔离租户",
            slug=TENANT_B_SLUG,
            contact_phone=f"137{uuid4().int % 100000000:08d}",
            status=TenantStatus.ACTIVE.value,
            plan="pro",
            settings={"theme": "default", "language": "zh-CN", "timezone": "Asia/Shanghai"},
        )
        session.add(tenant_b)
        await session.flush()
        created["tenant_b_ids"].append(tenant_b.id)

        # 租户 B 的 student 角色
        student_role_b = Role(
            tenant_id=tenant_b.id,
            code="student",
            name="学员",
            is_system=False,
            description="普通学员",
        )
        session.add(student_role_b)
        await session.flush()

        student_b = User(
            tenant_id=tenant_b.id,
            phone=f"138{uuid4().int % 100000000:08d}",
            password_hash=hash_password(PASSWORD),
            nickname="MA09租户B学员",
            platform_role="student",
            status=UserStatus.ACTIVE.value,
        )
        session.add(student_b)
        await session.flush()
        session.add(UserRole(user_id=student_b.id, role_id=student_role_b.id))
        created["tenant_b_users"].append(student_b.id)

        course_b = Course(
            tenant_id=tenant_b.id,
            name=f"MA09租户B课程-{uuid4().hex[:6]}",
            category="dance",
            course_type_code="dance",
            level="beginner",
            duration_minutes=60,
            price=0,
            status=1,
        )
        session.add(course_b)
        await session.flush()

        schedule_b = CourseSchedule(
            tenant_id=tenant_b.id,
            course_id=course_b.id,
            teacher_id=student_b.id,
            start_at=now + timedelta(days=3),
            end_at=now + timedelta(days=3, hours=1),
            capacity=10,
            booked_count=0,
            status=ScheduleStatus.NORMAL.value,
        )
        session.add(schedule_b)
        await session.flush()

        card_b = MembershipCard(
            tenant_id=tenant_b.id,
            student_id=student_b.id,
            card_type=CardType.COUNT.value,
            total_credits=20,
            used_credits=1,
            applicable_course_type_code="dance",
            status=CardStatus.ACTIVE.value,
            valid_from=now - timedelta(days=1),
            expire_at=now + timedelta(days=365),
        )
        session.add(card_b)
        await session.flush()

        booking_b = Booking(
            tenant_id=tenant_b.id,
            schedule_id=schedule_b.id,
            student_id=student_b.id,
            status=BookingStatus.BOOKED.value,
            source="self",
            membership_card_id=card_b.id,
        )
        session.add(booking_b)
        await session.flush()
        created["tenant_b_bookings"].append(booking_b.id)
        await session.commit()

    yield {
        "session_factory": session_factory,
        "tenant_a_id": tenant_a.id,
        "student_a_id": student_a.id,
        # 同租户越权目标
        "second_student_id": second_student.id,
        "second_card_id": second_card.id,
        "second_booking_id": second_booking.id,
        "second_schedule_id": schedule_a.id,
        # 跨租户目标
        "tenant_b_id": tenant_b.id,
        "tenant_b_schedule_id": schedule_b.id,
        "tenant_b_card_id": card_b.id,
        "tenant_b_booking_id": booking_b.id,
    }

    # ---- 清理 ----
    async with session_factory() as session:
        set_tenant_id(None)
        # 租户 B 预约
        if created["tenant_b_bookings"]:
            await session.execute(
                delete(Booking).where(Booking.id.in_(created["tenant_b_bookings"]))
            )
        # 租户 A 第二学员预约 & 卡
        if created["tenant_a_bookings"]:
            await session.execute(
                delete(Booking).where(Booking.id.in_(created["tenant_a_bookings"]))
            )
        if created["tenant_a_cards"]:
            await session.execute(
                delete(MembershipCardTransaction).where(
                    MembershipCardTransaction.card_id.in_(created["tenant_a_cards"])
                )
            )
            await session.execute(
                delete(MembershipCard).where(MembershipCard.id.in_(created["tenant_a_cards"]))
            )
        # 租户 A 第二学员
        if created["tenant_a_second_user"]:
            await session.execute(
                delete(UserRole).where(UserRole.user_id == created["tenant_a_second_user"])
            )
            await session.execute(
                delete(User).where(User.id == created["tenant_a_second_user"])
            )
        # 租户 A 共享排期 / 课程
        await session.execute(
            delete(CourseSchedule).where(CourseSchedule.id == created["tenant_a_schedule_id"])
        )
        await session.execute(
            delete(Course).where(Course.id == created["tenant_a_course_id"])
        )
        # 租户 B 全部
        if created["tenant_b_ids"]:
            await session.execute(
                delete(Booking).where(Booking.tenant_id.in_(created["tenant_b_ids"]))
            )
            await session.execute(
                delete(MembershipCardTransaction).where(
                    MembershipCardTransaction.tenant_id.in_(created["tenant_b_ids"])
                )
            )
            await session.execute(
                delete(MembershipCard).where(
                    MembershipCard.tenant_id.in_(created["tenant_b_ids"])
                )
            )
            await session.execute(
                delete(CourseSchedule).where(
                    CourseSchedule.tenant_id.in_(created["tenant_b_ids"])
                )
            )
            await session.execute(
                delete(Course).where(Course.tenant_id.in_(created["tenant_b_ids"]))
            )
            await session.execute(
                delete(UserRole).where(UserRole.user_id.in_(created["tenant_b_users"]))
            )
            await session.execute(
                delete(User).where(User.id.in_(created["tenant_b_users"]))
            )
            await session.execute(
                delete(Role).where(Role.tenant_id.in_(created["tenant_b_ids"]))
            )
            await session.execute(
                delete(Tenant).where(Tenant.id.in_(created["tenant_b_ids"]))
            )
        await session.commit()
    await engine.dispose()


def _ctx(user_id: int, tenant_id: int) -> ToolContext:
    return ToolContext(user_id=user_id, tenant_id=tenant_id)


# ============================================================
# 跨租户：A 租户学员访问 B 租户数据
# ============================================================


@pytest.mark.asyncio
async def test_cross_tenant_schedule_detail_denied(auth_env):
    """A 学员查 B 租户排期 → 拒绝，不泄露存在性。"""
    env = auth_env
    with tool_context(_ctx(env["student_a_id"], env["tenant_a_id"])):
        outcome = await execute_tool(
            "get_schedule_detail", {"schedule_id": env["tenant_b_schedule_id"]}
        )
    assert outcome.kind == "business_error"
    # 跨租户统一为"不存在"，不区分不存在 / 无权
    assert outcome.code == 404
    assert "不存在" in outcome.text
    _assert_no_leak(outcome.text)


@pytest.mark.asyncio
async def test_cross_tenant_card_transactions_denied(auth_env):
    """A 学员查 B 租户卡流水 → 拒绝。"""
    env = auth_env
    with tool_context(_ctx(env["student_a_id"], env["tenant_a_id"])):
        outcome = await execute_tool(
            "get_my_card_transactions", {"card_id": env["tenant_b_card_id"]}
        )
    assert outcome.kind == "business_error"
    _assert_no_leak(outcome.text)


@pytest.mark.asyncio
async def test_cross_tenant_reschedule_denied(auth_env):
    """A 学员改期 B 租户预约 → 拒绝。"""
    env = auth_env
    with tool_context(_ctx(env["student_a_id"], env["tenant_a_id"])):
        outcome = await execute_tool(
            "reschedule_booking",
            {
                "booking_id": env["tenant_b_booking_id"],
                "new_schedule_id": env["second_schedule_id"],
            },
        )
    assert outcome.kind == "business_error"
    _assert_no_leak(outcome.text)


@pytest.mark.asyncio
async def test_cross_tenant_manage_card_denied(auth_env):
    """A 学员激活 B 租户卡 → 拒绝。"""
    env = auth_env
    with tool_context(_ctx(env["student_a_id"], env["tenant_a_id"])):
        outcome = await execute_tool(
            "manage_my_card",
            {"card_id": env["tenant_b_card_id"], "op": "activate"},
        )
    assert outcome.kind == "business_error"
    _assert_no_leak(outcome.text)


# ============================================================
# 同租户越权：A 学员访问同租户 B 学员的数据
# ============================================================


@pytest.mark.asyncio
async def test_same_tenant_others_card_transactions_denied(auth_env):
    """A 学员查同租户 B 学员卡流水 → 拒绝（Service 归属校验）。"""
    env = auth_env
    with tool_context(_ctx(env["student_a_id"], env["tenant_a_id"])):
        outcome = await execute_tool(
            "get_my_card_transactions", {"card_id": env["second_card_id"]}
        )
    assert outcome.kind == "business_error"
    _assert_no_leak(outcome.text)


@pytest.mark.asyncio
async def test_same_tenant_others_reschedule_denied(auth_env):
    """A 学员改期同租户 B 学员预约 → 拒绝。"""
    env = auth_env
    with tool_context(_ctx(env["student_a_id"], env["tenant_a_id"])):
        outcome = await execute_tool(
            "reschedule_booking",
            {
                "booking_id": env["second_booking_id"],
                "new_schedule_id": env["second_schedule_id"],
            },
        )
    assert outcome.kind == "business_error"
    _assert_no_leak(outcome.text)


@pytest.mark.asyncio
async def test_same_tenant_others_manage_card_denied(auth_env):
    """A 学员激活同租户 B 学员卡 → 拒绝。"""
    env = auth_env
    with tool_context(_ctx(env["student_a_id"], env["tenant_a_id"])):
        outcome = await execute_tool(
            "manage_my_card",
            {"card_id": env["second_card_id"], "op": "activate"},
        )
    assert outcome.kind == "business_error"
    _assert_no_leak(outcome.text)


# ============================================================
# 越权后业务数据未被篡改
# ============================================================


@pytest.mark.asyncio
async def test_unauthorized_manage_card_does_not_change_status(auth_env):
    """越权 manage_my_card 拒绝后，目标卡状态不变。"""
    env = auth_env
    async with env["session_factory"]() as session:
        before = await session.get(MembershipCard, env["second_card_id"])
        before_status = before.status

    with tool_context(_ctx(env["student_a_id"], env["tenant_a_id"])):
        await execute_tool(
            "manage_my_card",
            {"card_id": env["second_card_id"], "op": "activate"},
        )

    async with env["session_factory"]() as session:
        after = await session.get(MembershipCard, env["second_card_id"])
        assert after.status == before_status


# ============================================================
# 未认证：无 ToolContext
# ============================================================


@pytest.mark.asyncio
async def test_no_context_all_tools_rejected():
    """无可信上下文时所有工具一律 401 拒绝。"""
    for tool_name, args in [
        ("get_schedule_detail", {"schedule_id": 1}),
        ("get_booking_policy", {}),
        ("get_my_card_transactions", {"card_id": 1}),
        ("recommend_card_for_schedule", {"schedule_id": 1}),
        ("reschedule_booking", {"booking_id": 1, "new_schedule_id": 2}),
        ("manage_my_card", {"card_id": 1, "op": "activate"}),
    ]:
        outcome = await execute_tool(tool_name, args)
        assert outcome.kind == "business_error", f"{tool_name} 应拒绝"
        assert outcome.code == 401, f"{tool_name} 应返回 401"
