"""T-1 跨租户读取回归 + 租户过滤 fail-closed 测试

背景（docs/ai-workflow/project-audit/02-technical-audit.md S-1 / T-1）：
- 历史实现中 `tenant_query.py` 与 Repository 的 `if tenant_id:` 都是 fail-open：
  租户上下文为空时静默跳过过滤，退化为全表查询。
- 本特性把 Repository 手写过滤收敛到 `require_tenant_id()`（缺失即抛
  `TenantContextException`），并让 `tenant_query` 只在"已进入租户作用域"
  （middleware 解析过租户 / 认证依赖 / 后台任务）时 fail-closed。

用例：
1. 列表类只读端点（courses / classrooms / schedules / teachers）跨租户不泄露。
2. 详情端点跨租户返回 404。
3. `require_tenant_id()` 在无租户时抛错（Repository 层 fail-closed）。
4. `tenant_query` 作用域门控：未进入作用域保持可用（登录前/启动期），
   进入作用域后缺租户必须抛错。

数据隔离方式：租户 B（slug=t1-cross-tenant）及其课程/教室/排期/教师全部由本模块
fixture 自建并清理，不影响种子租户 dance-school。
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import TenantContextException
from app.core.security import hash_password
from app.core.tenant_context import (
    require_tenant_id,
    set_tenant_id,
    set_tenant_scope_required,
)
from app.core.tenant_query import (
    _add_tenant_filter_to_orm_query,
    setup_tenant_query_injection,
)
from app.modules.booking.models import Booking
from app.modules.classroom.repository import ClassroomRepository
from app.modules.course.models import Classroom, Course, CourseStatus
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.teacher.models import TeacherProfile, TeacherStatus
from app.modules.tenant.models import Tenant, TenantStatus
from app.modules.user.models import User, UserStatus

TENANT_A_SLUG = "dance-school"
ADMIN_A_PHONE = "13800000001"
TEACHER_A_NICKNAME = "张老师"

TENANT_B_SLUG = "t1-cross-tenant"
ADMIN_B_PHONE = "13700000002"
TEACHER_B_PHONE = "13700000003"
TEACHER_B_NICKNAME = "B租户老师"

PASSWORD = "Test@123456"
B_COURSE_NAME = "T1跨租户隔离课程"
B_CLASSROOM_NAME = "T1跨租户隔离教室"


@pytest.fixture(scope="session", autouse=True)
def register_tenant_query_event():
    """本模块直连 Session 查询需要 ORM 自动注入事件（lifespan 之外的兜底，幂等注册）。"""
    if not event.contains(Session, "do_orm_execute", _add_tenant_filter_to_orm_query):
        setup_tenant_query_injection()
    yield


@pytest.fixture(scope="session")
async def tenant_b_dataset():
    """创建/清理租户 B 及其独有数据，返回 B 侧主键。"""
    settings = get_settings()
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=2, max_overflow=2, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def purge(session: AsyncSession) -> None:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.slug == TENANT_B_SLUG))
        ).scalar_one_or_none()
        if tenant is None:
            return
        set_tenant_id(tenant.id)
        # 其他用例可能对"未来排期"发起预约（bookings.schedule_id 为 RESTRICT），
        # 清理时先删预约再删排期，避免 teardown 触发外键冲突。
        await session.execute(
            delete(Booking).where(
                Booking.schedule_id.in_(
                    select(CourseSchedule.id).where(
                        CourseSchedule.tenant_id == tenant.id
                    )
                )
            )
        )
        await session.execute(
            delete(CourseSchedule).where(CourseSchedule.tenant_id == tenant.id)
        )
        await session.execute(
            delete(TeacherProfile).where(TeacherProfile.tenant_id == tenant.id)
        )
        await session.execute(delete(User).where(User.tenant_id == tenant.id))
        await session.execute(delete(Classroom).where(Classroom.tenant_id == tenant.id))
        await session.execute(delete(Course).where(Course.tenant_id == tenant.id))
        await session.execute(delete(Tenant).where(Tenant.id == tenant.id))
        await session.commit()
        set_tenant_id(None)

    async with session_factory() as session:
        await purge(session)

        tenant_b = Tenant(
            name="T1跨租户隔离租户",
            slug=TENANT_B_SLUG,
            contact_phone="13700000001",
            status=TenantStatus.ACTIVE.value,
            plan="pro",
            settings={"theme": "default", "language": "zh-CN", "timezone": "Asia/Shanghai"},
        )
        session.add(tenant_b)
        await session.flush()

        teacher_b = User(
            tenant_id=tenant_b.id,
            phone=TEACHER_B_PHONE,
            password_hash=hash_password(PASSWORD),
            nickname=TEACHER_B_NICKNAME,
            platform_role="teacher",
            status=UserStatus.ACTIVE.value,
        )
        admin_b = User(
            tenant_id=tenant_b.id,
            phone=ADMIN_B_PHONE,
            password_hash=hash_password(PASSWORD),
            nickname="B租户管理员",
            platform_role="super_admin",
            status=UserStatus.ACTIVE.value,
        )
        course_b = Course(
            tenant_id=tenant_b.id,
            name=B_COURSE_NAME,
            category="爵士",
            course_type_code="group",
            level="初级",
            duration_minutes=60,
            price=100,
            required_credits=1,
            status=CourseStatus.ONLINE.value,
        )
        classroom_b = Classroom(
            tenant_id=tenant_b.id,
            name=B_CLASSROOM_NAME,
            code="B-001",
            status=1,
        )
        session.add_all([teacher_b, admin_b, course_b, classroom_b])
        await session.flush()

        session.add(
            TeacherProfile(
                tenant_id=tenant_b.id,
                user_id=teacher_b.id,
                teacher_code="T20260101000001",
                title="B租户老师",
                status=TeacherStatus.ACTIVE.value,
            )
        )
        schedule_b = CourseSchedule(
            tenant_id=tenant_b.id,
            course_id=course_b.id,
            teacher_id=teacher_b.id,
            classroom_id=classroom_b.id,
            start_at=datetime(2099, 8, 1, 10, 0, tzinfo=UTC),
            end_at=datetime(2099, 8, 1, 11, 0, tzinfo=UTC),
            capacity=20,
            booked_count=0,
            status=ScheduleStatus.NORMAL.value,
        )
        session.add(schedule_b)
        await session.commit()

        dataset = {
            "tenant_id": tenant_b.id,
            "admin_phone": ADMIN_B_PHONE,
            "teacher_nickname": TEACHER_B_NICKNAME,
            "course_id": course_b.id,
            "course_name": B_COURSE_NAME,
            "classroom_name": B_CLASSROOM_NAME,
            "schedule_id": schedule_b.id,
        }

    try:
        yield dataset
    finally:
        async with session_factory() as session:
            await purge(session)
        await engine.dispose()


async def _login(client, tenant_slug: str, phone: str) -> str:
    """登录并返回 access_token。"""
    response = await client.post(
        "/api/v1/auth/login",
        json={"tenant_slug": tenant_slug, "phone": phone, "password": PASSWORD},
    )
    assert response.status_code == 200, f"登录失败: {response.text}"
    return response.json()["data"]["access_token"]


def _headers(token: str, tenant_slug: str) -> dict:
    return {"Authorization": f"Bearer {token}", "x-tenant-slug": tenant_slug}


def _collect_values(payload, key: str) -> set:
    """递归收集响应中指定字段的标量值（兼容分页包装与嵌套结构）。"""
    values = set()

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == key and not isinstance(v, (dict, list)):
                    values.add(v)
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return values


class TestCrossTenantReads:
    """AC-1：无写权限的只读端点不得跨租户返回数据。"""

    async def test_course_list_excludes_other_tenant(self, client, tenant_b_dataset):
        token_a = await _login(client, TENANT_A_SLUG, ADMIN_A_PHONE)
        response = await client.get(
            "/api/v1/courses",
            params={"page_size": 500},
            headers=_headers(token_a, TENANT_A_SLUG),
        )
        assert response.status_code == 200, response.text
        names = _collect_values(response.json()["data"], "name")
        assert tenant_b_dataset["course_name"] not in names, "课程列表泄露了其他租户数据"

    async def test_course_detail_cross_tenant_gets_404(self, client, tenant_b_dataset):
        token_a = await _login(client, TENANT_A_SLUG, ADMIN_A_PHONE)
        response = await client.get(
            f"/api/v1/courses/{tenant_b_dataset['course_id']}",
            headers=_headers(token_a, TENANT_A_SLUG),
        )
        assert response.status_code == 404, f"跨租户详情必须 404，实际: {response.text}"

    async def test_classroom_list_excludes_other_tenant(self, client, tenant_b_dataset):
        token_a = await _login(client, TENANT_A_SLUG, ADMIN_A_PHONE)
        response = await client.get(
            "/api/v1/classrooms",
            params={"page_size": 100},
            headers=_headers(token_a, TENANT_A_SLUG),
        )
        assert response.status_code == 200, response.text
        names = _collect_values(response.json()["data"], "name")
        assert tenant_b_dataset["classroom_name"] not in names, "教室列表泄露了其他租户数据"

    async def test_schedule_list_excludes_other_tenant(self, client, tenant_b_dataset):
        token_a = await _login(client, TENANT_A_SLUG, ADMIN_A_PHONE)
        response = await client.get(
            "/api/v1/schedules",
            params={"page_size": 500},
            headers=_headers(token_a, TENANT_A_SLUG),
        )
        assert response.status_code == 200, response.text
        ids = _collect_values(response.json()["data"], "id")
        assert tenant_b_dataset["schedule_id"] not in ids, "排期列表泄露了其他租户数据"

    async def test_teacher_list_anonymous_scoped_by_header_tenant(
        self, client, tenant_b_dataset
    ):
        """匿名 + 租户 B Header：只返回 B 的教师，不包含 A 的教师。"""
        response = await client.get(
            "/api/v1/teachers/",
            headers={"x-tenant-slug": TENANT_B_SLUG},
        )
        assert response.status_code == 200, response.text
        nicknames = _collect_values(response.json()["data"], "nickname")
        assert tenant_b_dataset["teacher_nickname"] in nicknames
        assert TEACHER_A_NICKNAME not in nicknames, "教师列表泄露了其他租户数据"


class TestFailClosedScope:
    """AC-2：租户缺失时必须 fail-closed，且不影响登录前/启动期等合法场景。"""

    @pytest.fixture
    async def db_session(self):
        engine = create_async_engine(
            get_settings().DATABASE_URL, echo=False, pool_size=2, max_overflow=1
        )
        session_factory = async_sessionmaker(
            bind=engine, class_=AsyncSession, expire_on_commit=False
        )
        async with session_factory() as session:
            yield session
            await session.rollback()
        await engine.dispose()

    async def test_require_tenant_id_raises_without_context(self):
        set_tenant_id(None)
        with pytest.raises(TenantContextException):
            require_tenant_id()

    async def test_repository_query_fails_closed_without_tenant(self, db_session):
        set_tenant_id(None)
        try:
            with pytest.raises(TenantContextException):
                await ClassroomRepository().get_all(db_session)
        finally:
            set_tenant_id(None)

    async def test_tenant_query_scope_gate(self, db_session):
        """未进入作用域（登录前/启动期）不拦截；进入作用域后缺租户必须拦截。"""
        set_tenant_id(None)
        set_tenant_scope_required(False)
        try:
            # 未进入作用域：允许执行（不做跨租户拦截）
            await db_session.execute(select(User).limit(1))

            set_tenant_scope_required(True)
            with pytest.raises(TenantContextException):
                await db_session.execute(select(User).limit(1))
        finally:
            set_tenant_scope_required(False)
            set_tenant_id(None)
