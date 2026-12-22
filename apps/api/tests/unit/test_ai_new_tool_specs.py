"""T-MA-01 自检：6 个新工具的 ToolSpec 元数据与契约一致性。

覆盖：
1. ``validate_tool_specs`` 对全部 14 个工具通过（properties == input_fields / required 一致 / 无身份字段）
2. 6 个新工具的角色 / 写标记 / 权限码 / 必填字段符合设计
3. 枚举 / 范围 / maxLength 在 parameters 中显式声明
"""

from app.ai.agent.tool_schema import validate_tool_specs
from app.ai.mcp_server import TOOL_SPECS, _SELF_SERVICE_PERMISSIONS, _STUDENT_ONLY

NEW_TOOLS = [
    "reschedule_booking",
    "get_my_card_transactions",
    "recommend_card_for_schedule",
    "get_schedule_detail",
    "get_booking_policy",
    "manage_my_card",
]


def test_validate_tool_specs_passes_for_all_tools():
    """全部已注册工具通过契约自检，无参数漂移。"""
    validate_tool_specs()


def test_new_tools_are_registered():
    for name in NEW_TOOLS:
        assert name in TOOL_SPECS, f"Tool {name} 未注册"


def test_new_tools_student_only_and_self_service_permissions():
    for name in NEW_TOOLS:
        spec = TOOL_SPECS[name]
        assert spec.required_roles == _STUDENT_ONLY, f"{name} 角色应为学员专用"
        assert spec.required_permissions == _SELF_SERVICE_PERMISSIONS, (
            f"{name} 权限码应为 booking:view"
        )


def test_write_tools_flagged_correctly():
    assert TOOL_SPECS["reschedule_booking"].is_write is True
    assert TOOL_SPECS["manage_my_card"].is_write is True
    # 读工具
    for name in [
        "get_schedule_detail",
        "get_booking_policy",
        "get_my_card_transactions",
        "recommend_card_for_schedule",
    ]:
        assert TOOL_SPECS[name].is_write is False


def test_required_fields_match_design():
    assert TOOL_SPECS["reschedule_booking"].required_fields == frozenset(
        {"booking_id", "new_schedule_id"}
    )
    assert TOOL_SPECS["get_schedule_detail"].required_fields == frozenset({"schedule_id"})
    assert TOOL_SPECS["recommend_card_for_schedule"].required_fields == frozenset(
        {"schedule_id"}
    )
    assert TOOL_SPECS["get_booking_policy"].required_fields == frozenset()
    assert TOOL_SPECS["get_my_card_transactions"].required_fields == frozenset()
    assert TOOL_SPECS["manage_my_card"].required_fields == frozenset({"card_id", "op"})


def test_properties_equal_input_fields():
    for name in NEW_TOOLS:
        spec = TOOL_SPECS[name]
        props = set(spec.parameters["properties"])
        assert props == set(spec.input_fields), f"{name} properties 与 input_fields 不一致"


def test_required_fields_subset_of_input_fields():
    for name in NEW_TOOLS:
        spec = TOOL_SPECS[name]
        assert set(spec.required_fields) <= set(spec.input_fields), (
            f"{name} required_fields 不是 input_fields 子集"
        )


def test_reschedule_parameters_have_enum_and_limits():
    props = TOOL_SPECS["reschedule_booking"].parameters["properties"]
    assert props["booking_id"]["minimum"] == 1
    assert props["new_schedule_id"]["minimum"] == 1
    assert props["new_membership_card_id"]["minimum"] == 1
    assert props["reason"]["maxLength"] == 200


def test_manage_my_card_op_enum_restricted():
    props = TOOL_SPECS["manage_my_card"].parameters["properties"]
    assert set(props["op"]["enum"]) == {"activate", "unfreeze"}
    assert "freeze" not in props["op"]["enum"]


def test_card_transactions_parameters_limits():
    props = TOOL_SPECS["get_my_card_transactions"].parameters["properties"]
    assert set(props["operation_type"]["enum"]) == {
        "issue", "consume", "restore", "recharge", "refund", "adjust", "expire",
    }
    assert props["page"]["minimum"] == 1
    assert props["page_size"]["maximum"] == 50


def test_no_identity_fields_in_any_tool_parameters():
    forbidden = {"user_id", "tenant_id", "tenant_slug"}
    for name, spec in TOOL_SPECS.items():
        props = set(spec.parameters["properties"])
        assert not (props & forbidden), f"{name} 包含身份字段"
