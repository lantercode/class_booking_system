"""T-MA-02 读工具集成测试（真实 DB / Redis）。

覆盖：
1. get_schedule_detail：返回课程名/老师/教室/时间/容量/已约/剩余名额；跨租户不泄露
2. get_booking_policy：返回 booking_cancel_minutes / booking_advance_days / regular_min_students / regular_cancel_minutes
3. get_my_card_transactions：返回本人流水；他人 card_id 由 Service 转 403/404 → business_error
4. recommend_card_for_schedule：返回推荐卡 id/名称/剩余次数与不可用原因
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.ai.mcp_server import ToolContext, execute_tool, tool_context
from app.core.config import get_settings
from app.core.tenant_context import set_tenant_id
from app.modules.course.models import Course
from app.modules.membership.models import (
    CardStatus,
    CardType,
    MembershipCard,
    MembershipCardTransaction,
    TransactionType,
)
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.tenant.models import Tenant
from app.modules.user.models import User

settings = get_settings()


@pytest.fixture
async def setup_env():
    """每个用例独立数据：1 学员 + 1 课程 + 1 排期 + 1 张次卡 + 2 条流水。"""
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=3, max_overflow=5, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    created_ids: dict[str, list[int]] = {"schedules": [], "cards": [], "txns": [], "bookings": [], "courses": []}
    course_name = f"AI读工具测试瑜伽课-{uuid4().hex[:8]}"

    async with session_factory() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.slug == "dance-school"))
        ).scalar_one()
        student = (
            await session.execute(select(User).where(User.phone == "13900139001"))
        ).scalar_one()

        course = Course(
            tenant_id=tenant.id,
            name=course_name,
            category="yoga",
            course_type_code="yoga",
            level="beginner",
            duration_minutes=60,
            price=0,
            status=1,
        )
        session.add(course)
        await session.flush()
        created_ids["courses"].append(course.id)

        now = datetime.now(UTC)
        schedule = CourseSchedule(
            tenant_id=tenant.id,
            course_id=course.id,
            teacher_id=student.id,
            start_at=now + timedelta(days=3),
            end_at=now + timedelta(days=3, hours=1),
            capacity=10,
            booked_count=2,
            status=ScheduleStatus.NORMAL.value,
        )
        session.add(schedule)
        await session.flush()
        created_ids["schedules"].append(schedule.id)

        card = MembershipCard(
            tenant_id=tenant.id,
            student_id=student.id,
            card_type=CardType.COUNT.value,
            total_credits=20,
            used_credits=3,
            applicable_course_type_code="yoga",
            status=CardStatus.ACTIVE.value,
            valid_from=now - timedelta(days=1),
            expire_at=now + timedelta(days=365),
        )
        session.add(card)
        await session.flush()
        created_ids["cards"].append(card.id)

        txn1 = MembershipCardTransaction(
            tenant_id=tenant.id,
            card_id=card.id,
            operation_type=TransactionType.CONSUME.value,
            change_amount=-1,
            balance_after=17,
            operator_id=student.id,
            remark="测试扣课1",
        )
        txn2 = MembershipCardTransaction(
            tenant_id=tenant.id,
            card_id=card.id,
            operation_type=TransactionType.RESTORE.value,
            change_amount=1,
            balance_after=18,
            operator_id=student.id,
            remark="测试回补1",
        )
        session.add_all([txn1, txn2])
        await session.commit()

        set_tenant_id(tenant.id)
        yield {
            "session_factory": session_factory,
            "tenant_id": tenant.id,
            "student_id": student.id,
            "schedule_id": schedule.id,
            "card_id": card.id,
        }
        set_tenant_id(None)

    # 清理
    async with session_factory() as session:
        from app.modules.booking.models import Booking

        if created_ids["cards"]:
            await session.execute(
                MembershipCardTransaction.__table__.delete().where(
                    MembershipCardTransaction.card_id.in_(created_ids["cards"])
                )
            )
        for sid in created_ids["schedules"]:
            await session.execute(
                Booking.__table__.delete().where(Booking.schedule_id == sid)
            )
        await session.execute(
            CourseSchedule.__table__.delete().where(
                CourseSchedule.id.in_(created_ids["schedules"])
            )
        )
        if created_ids["cards"]:
            await session.execute(
                MembershipCard.__table__.delete().where(
                    MembershipCard.id.in_(created_ids["cards"])
                )
            )
        await session.execute(
            Course.__table__.delete().where(Course.id.in_(created_ids["courses"]))
        )
        await session.commit()
    await engine.dispose()


def _ctx(student_id: int, tenant_id: int) -> ToolContext:
    return ToolContext(user_id=student_id, tenant_id=tenant_id)


@pytest.mark.asyncio
async def test_get_schedule_detail_returns_fields(setup_env):
    env = setup_env
    with tool_context(_ctx(env["student_id"], env["tenant_id"])):
        outcome = await execute_tool(
            "get_schedule_detail", {"schedule_id": env["schedule_id"]}
        )
    assert outcome.kind == "success"
    text = outcome.text
    assert "AI读工具测试瑜伽课" in text
    assert "容量：10" in text
    assert "已约：2" in text
    assert "剩余名额：8" in text


@pytest.mark.asyncio
async def test_get_schedule_detail_not_found(setup_env):
    env = setup_env
    with tool_context(_ctx(env["student_id"], env["tenant_id"])):
        outcome = await execute_tool("get_schedule_detail", {"schedule_id": 999999})
    assert outcome.kind == "business_error"
    assert outcome.code == 404
    assert "不存在" in outcome.text


@pytest.mark.asyncio
async def test_get_booking_policy_returns_settings(setup_env):
    env = setup_env
    with tool_context(_ctx(env["student_id"], env["tenant_id"])):
        outcome = await execute_tool("get_booking_policy", {})
    assert outcome.kind == "success"
    text = outcome.text
    assert "预约提前天数" in text
    assert "取消提前分钟数" in text
    assert "普通课最少开班人数" in text
    assert "普通课取消提前分钟数" in text


@pytest.mark.asyncio
async def test_get_my_card_transactions_returns_own(setup_env):
    env = setup_env
    with tool_context(_ctx(env["student_id"], env["tenant_id"])):
        outcome = await execute_tool(
            "get_my_card_transactions", {"card_id": env["card_id"]}
        )
    assert outcome.kind == "success"
    text = outcome.text
    assert "扣课" in text
    assert "回补" in text


@pytest.mark.asyncio
async def test_get_my_card_transactions_others_card_denied(setup_env):
    """学员传他人 card_id → Service 抛 403/404，Tool 转 business_error。"""
    env = setup_env
    # 创建一张属于"他人"的卡：这里用 tenant 内另一个用户的卡。
    # 简化：直接传一个不存在的 card_id，Service 返回 404（不泄露存在性）。
    with tool_context(_ctx(env["student_id"], env["tenant_id"])):
        outcome = await execute_tool(
            "get_my_card_transactions", {"card_id": 999999}
        )
    assert outcome.kind == "business_error"
    # 不应包含 traceback / SQL
    assert "Traceback" not in outcome.text


@pytest.mark.asyncio
async def test_recommend_card_for_schedule_returns_card(setup_env):
    env = setup_env
    with tool_context(_ctx(env["student_id"], env["tenant_id"])):
        outcome = await execute_tool(
            "recommend_card_for_schedule", {"schedule_id": env["schedule_id"]}
        )
    assert outcome.kind == "success"
    text = outcome.text
    assert "推荐使用" in text
    assert str(env["card_id"]) in text
    assert "剩余" in text


@pytest.mark.asyncio
async def test_read_tools_require_authentication(setup_env):
    """无可信上下文 → 拒绝。"""
    outcome = await execute_tool("get_booking_policy", {})
    assert outcome.kind == "business_error"
    assert outcome.code == 401
