"""A-3 / A-4 回归：Tool 入参显式校验、RBAC 权限码授权、续费预警数据范围与 PII 落库脱敏。

不依赖真实 DB / Redis / 网络。
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.ai import mcp_server
from app.ai.agent.runtime import AgentRuntime
from app.ai.harness.recorder import MAX_RESULT_CHARS, ToolExecutionRecorder
from app.ai.harness.redaction import mask_person_name
from app.ai.mcp_server import TOOL_SPECS, ToolContext, ToolOutcome, execute_tool, tool_context


class _FakeSessionCtx:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False


class _FakeUserService:
    async def is_user_in_tenant(self, db, user_id, tenant_id):
        return True


class _FakeBookingService:
    async def list_teacher_student_ids(self, db, *, teacher_id, tenant_id, limit=500):
        type(self).teacher_scope_calls.append(
            {"teacher_id": teacher_id, "tenant_id": tenant_id}
        )
        return list(type(self).student_ids)

    teacher_scope_calls: list[dict] = []
    student_ids: list[int] = [10]

    async def create_booking(self, db, data, student_id):
        return SimpleNamespace(id=101, course_name="瑜伽课", start_at=None)


class _FakeMembershipService:
    calls: list[dict] = []
    items: list[dict] = [
        {
            "card_id": 1,
            "student_id": 10,
            "student_name": "张三",
            "product_name": "月卡",
            "remaining_credits": 2,
            "days_left": 3,
        },
        {
            "card_id": 2,
            "student_id": 99,
            "student_name": "李四",
            "product_name": "季卡",
            "remaining_credits": 1,
            "days_left": 5,
        },
    ]

    async def list_renewal_alerts(self, db, tenant_id, **kwargs):
        type(self).calls.append({"tenant_id": tenant_id, **kwargs})
        student_ids = kwargs.get("student_ids")
        items = type(self).items
        if student_ids is not None:
            items = [item for item in items if item["student_id"] in set(student_ids)]
        return items


class _FakeScheduleService:
    async def list_schedules(self, db, **kwargs):
        return SimpleNamespace(items=[], total=0)


def _patch(monkeypatch, *, roles=("student",), permissions=("booking:view",)):
    async def fake_roles(db, user_id=None, tenant_id=None):
        return set(roles)

    async def fake_permissions(db, redis_client=None, user_id=None, tenant_id=None):
        return list(permissions)

    monkeypatch.setattr(mcp_server, "SessionLocal", lambda: _FakeSessionCtx())
    monkeypatch.setattr(mcp_server, "get_user_role_codes", fake_roles)
    monkeypatch.setattr(mcp_server, "get_user_permissions", fake_permissions)
    monkeypatch.setattr(mcp_server, "UserService", _FakeUserService)
    monkeypatch.setattr(mcp_server, "BookingService", _FakeBookingService)
    monkeypatch.setattr(mcp_server, "ScheduleService", _FakeScheduleService)
    monkeypatch.setattr(
        "app.modules.membership.service.membership_card_service", _FakeMembershipService()
    )


async def _run(tool_name: str, arguments: dict, ctx: ToolContext) -> ToolOutcome:
    with tool_context(ctx):
        return await execute_tool(tool_name, arguments)


# ============================================================
# A-3 入参显式校验
# ============================================================


@pytest.mark.asyncio
async def test_create_booking_missing_required_argument_is_input_error(monkeypatch):
    """缺必填 schedule_id → 友好参数错误（business_error/InputValidationError）。"""
    _patch(monkeypatch)

    outcome = await _run("create_booking", {}, ToolContext(user_id=7, tenant_id=3))

    assert outcome.kind == "business_error"
    assert outcome.ok is False
    assert outcome.code == 400
    assert outcome.error_type == "InputValidationError"
    assert "排期" in outcome.text
    assert "Traceback" not in outcome.text
    assert "TypeError" not in outcome.text


@pytest.mark.asyncio
async def test_cancel_booking_missing_required_argument_is_input_error(monkeypatch):
    _patch(monkeypatch)

    outcome = await _run("cancel_booking", {}, ToolContext(user_id=7, tenant_id=3))

    assert outcome.kind == "business_error"
    assert outcome.code == 400
    assert outcome.error_type == "InputValidationError"
    assert "预约" in outcome.text


@pytest.mark.asyncio
async def test_read_tool_type_mismatch_is_business_error(monkeypatch):
    """读工具类型不符同样走参数错误，而不是 system_error。"""
    _patch(monkeypatch)

    outcome = await _run(
        "query_schedules", {"days": [1, 2]}, ToolContext(user_id=7, tenant_id=3)
    )

    assert outcome.kind == "business_error"
    assert outcome.code == 400
    assert outcome.error_type == "InputValidationError"
    assert "查询天数" in outcome.text


@pytest.mark.asyncio
async def test_valid_arguments_are_not_affected(monkeypatch):
    _patch(monkeypatch)

    outcome = await _run(
        "create_booking",
        {"schedule_id": 42, "membership_card_id": 7},
        ToolContext(user_id=7, tenant_id=3),
    )

    assert outcome.ok is True
    assert "预约成功" in outcome.text


@pytest.mark.asyncio
async def test_input_error_is_recorded_as_business_error(monkeypatch):
    """trace/审计状态必须是 business_error，不能是 system_error。"""
    _patch(monkeypatch)

    outcome = await _run("create_booking", {}, ToolContext(user_id=7, tenant_id=3))

    runtime = AgentRuntime(user_id=7, tenant_id=3)
    assert runtime._tool_status(outcome) == "business_error"


def test_required_fields_and_schema_are_in_sync():
    """required 元数据必须同时存在于 ToolSpec 与 JSON Schema（LLM 契约）。"""
    from app.ai.agent.tool_schema import validate_tool_specs

    validate_tool_specs()
    assert TOOL_SPECS["create_booking"].required_fields == {"schedule_id"}
    assert TOOL_SPECS["cancel_booking"].required_fields == {"booking_id"}
    assert TOOL_SPECS["create_booking"].parameters["required"] == ["schedule_id"]


# ============================================================
# A-4 权限码授权 + 数据范围 + PII
# ============================================================


@pytest.mark.asyncio
async def test_teacher_renewal_alerts_are_limited_to_own_students(monkeypatch):
    """教师不得拿到全租户学员卡：范围由 Service 归属查询收敛。"""
    _patch(monkeypatch, roles=("teacher",), permissions=("booking:manage",))
    _FakeBookingService.student_ids = [10]
    _FakeBookingService.teacher_scope_calls.clear()
    _FakeMembershipService.calls.clear()

    outcome = await _run(
        "query_expiring_cards", {}, ToolContext(user_id=55, tenant_id=3)
    )

    assert outcome.ok is True
    assert _FakeBookingService.teacher_scope_calls == [
        {"teacher_id": 55, "tenant_id": 3}
    ]
    assert _FakeMembershipService.calls[-1]["student_ids"] == [10]
    assert "张三" in outcome.text
    assert "李四" not in outcome.text
    assert [item["student_id"] for item in outcome.data["items"]] == [10]
    # 结构化结果（会落库 / 会被复用）中姓名必须脱敏
    assert outcome.data["items"][0]["student_name"] == "张*"


@pytest.mark.asyncio
async def test_teacher_without_scoped_students_gets_empty_result(monkeypatch):
    _patch(monkeypatch, roles=("teacher",), permissions=("booking:manage",))
    _FakeBookingService.student_ids = []

    outcome = await _run(
        "query_expiring_cards", {}, ToolContext(user_id=55, tenant_id=3)
    )

    assert outcome.ok is True
    assert outcome.data == {"items": []}
    assert "暂无需要续费提醒的会员卡" in outcome.text


@pytest.mark.asyncio
async def test_admin_permission_code_path_reads_whole_tenant(monkeypatch):
    """权限码正向用例：管理员持有 booking:manage → 全租户范围（student_ids=None）。"""
    _patch(monkeypatch, roles=("admin",), permissions=("booking:manage",))
    _FakeMembershipService.calls.clear()

    outcome = await _run(
        "query_expiring_cards", {}, ToolContext(user_id=1, tenant_id=3)
    )

    assert outcome.ok is True
    assert _FakeMembershipService.calls[-1]["student_ids"] is None
    assert len(outcome.data["items"]) == 2


@pytest.mark.asyncio
async def test_missing_permission_denies_staff_tool(monkeypatch):
    _patch(monkeypatch, roles=("teacher",), permissions=("booking:view",))

    outcome = await _run(
        "query_expiring_cards", {}, ToolContext(user_id=55, tenant_id=3)
    )

    assert outcome.kind == "business_error"
    assert outcome.code == 403
    assert "权限" in outcome.text


def test_every_tool_declares_permission_codes():
    for name, spec in TOOL_SPECS.items():
        assert spec.required_permissions, f"{name} 未声明 required_permissions"
    assert "booking:manage" in TOOL_SPECS["query_expiring_cards"].required_permissions


def test_renewal_alert_result_keeps_masked_name_in_data(monkeypatch):
    """结构化结果中的姓名只保留脱敏形式（避免进入 tool_executions.result_data）。"""
    spec = TOOL_SPECS["query_expiring_cards"]
    assert spec.required_permissions == frozenset({"booking:manage"})
    assert mask_person_name("张三") == "张*"
    assert mask_person_name("欧阳娜娜") == "欧***"


class _FakeRecorderSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def commit(self):
        return None


class _FakeRecorderRepo:
    def __init__(self):
        self.finished = None

    async def finish(self, db, **kwargs):
        self.finished = kwargs


@pytest.mark.asyncio
async def test_recorder_redacts_phone_and_names_before_persisting():
    repo = _FakeRecorderRepo()
    recorder = ToolExecutionRecorder(
        session_factory=lambda: _FakeRecorderSession(), repository=repo, enabled=True
    )

    await recorder.finish(
        tenant_id=1,
        execution_id=str(uuid4()),
        status="success",
        result_text="联系 13800138000 学员张三",
        result_data={"items": [{"student_name": "张三", "card_id": 1}]},
        error_type=None,
        latency_ms=5,
    )

    assert "13800138000" not in repo.finished["result_text"]
    assert "138****8000" in repo.finished["result_text"]
    assert repo.finished["result_data"]["items"][0]["student_name"] == "张*"
    assert len(repo.finished["result_text"]) <= MAX_RESULT_CHARS


@pytest.mark.asyncio
async def test_renewal_tool_persists_summary_instead_of_raw_text(monkeypatch):
    """含第三方姓名的工具只落摘要（audit_text），不落原始清单。"""
    _patch(monkeypatch, roles=("admin",), permissions=("booking:manage",))

    recorded: dict = {}

    class _RecordingRecorder:
        def __init__(self, *args, **kwargs):
            pass

        async def start_or_reuse(self, **kwargs):
            return None, None

        async def finish(self, **kwargs):
            recorded.update(kwargs)

        async def record_write_audit(self, **kwargs):
            return None

    monkeypatch.setattr(
        "app.ai.agent.runtime.ToolExecutionRecorder", _RecordingRecorder
    )

    runtime = AgentRuntime(redis_client=None, user_id=1, tenant_id=3)
    outcome = await runtime._call_tool(None, "s", "query_expiring_cards", {})

    assert outcome.ok is True
    assert "张三" not in recorded["result_text"]
    assert "续费预警清单已生成" in recorded["result_text"]
