"""T-MA-05 规则链新意图识别测试（纯规则引擎，不依赖 DB / Redis）。

覆盖：
1. 6 个新意图的关键词命中；
2. reschedule_booking / get_schedule_detail / recommend_card_for_schedule
   排在 query_schedules 宽词之前，避免误判；
3. _extract_params 对新意图提取 booking_id / new_schedule_id / schedule_id / op / card_id；
4. 现有 8 个意图行为不回归。
"""

from app.ai.agent.intent import IntentRecognizer


def test_reschedule_booking_intent_and_params():
    rec = IntentRecognizer()
    result = rec.recognize("把预约 1001 改期到排期 2002")
    assert result["intent"] == "reschedule_booking"
    assert result["params"]["booking_id"] == 1001
    assert result["params"]["new_schedule_id"] == 2002


def test_reschedule_booking_partial_params():
    rec = IntentRecognizer()
    # 只给 booking_id，缺 new_schedule_id → 走多轮
    result = rec.recognize("改期 1001")
    assert result["intent"] == "reschedule_booking"
    assert result["params"]["booking_id"] == 1001
    assert "new_schedule_id" not in result["params"]


def test_reschedule_before_query_schedules():
    """「改到周五」不能被判成查排期。"""
    rec = IntentRecognizer()
    result = rec.recognize("把这节课改到周五")
    assert result["intent"] == "reschedule_booking"


def test_get_schedule_detail_intent_and_params():
    rec = IntentRecognizer()
    result = rec.recognize("排期 501 的详情")
    assert result["intent"] == "get_schedule_detail"
    assert result["params"]["schedule_id"] == 501


def test_get_schedule_detail_keywords():
    rec = IntentRecognizer()
    for text in ("这节课还剩几个位置", "还有名额吗", "这个老师的课详情"):
        assert rec.recognize(text)["intent"] == "get_schedule_detail"


def test_recommend_card_intent_and_params():
    rec = IntentRecognizer()
    result = rec.recognize("排期 501 用什么卡")
    assert result["intent"] == "recommend_card_for_schedule"
    assert result["params"]["schedule_id"] == 501


def test_get_my_card_transactions_intent():
    rec = IntentRecognizer()
    for text in ("我的课时流水", "查一下扣了几次", "消费记录"):
        assert rec.recognize(text)["intent"] == "get_my_card_transactions"


def test_get_booking_policy_intent():
    rec = IntentRecognizer()
    for text in ("取消规则是什么", "能提前几天约课", "多久前取消"):
        assert rec.recognize(text)["intent"] == "get_booking_policy"


def test_manage_my_card_intent_and_params():
    rec = IntentRecognizer()
    result = rec.recognize("激活卡 123")
    assert result["intent"] == "manage_my_card"
    assert result["params"]["op"] == "activate"
    assert result["params"]["card_id"] == 123

    result = rec.recognize("解冻卡 456")
    assert result["intent"] == "manage_my_card"
    assert result["params"]["op"] == "unfreeze"
    assert result["params"]["card_id"] == 456


def test_manage_my_card_missing_card_id():
    rec = IntentRecognizer()
    result = rec.recognize("激活卡")
    assert result["intent"] == "manage_my_card"
    assert result["params"]["op"] == "activate"
    assert "card_id" not in result["params"]


def test_list_intents_includes_new_intents():
    rec = IntentRecognizer()
    names = {item["intent"] for item in rec.list_intents()}
    for name in (
        "reschedule_booking",
        "get_my_card_transactions",
        "recommend_card_for_schedule",
        "get_schedule_detail",
        "get_booking_policy",
        "manage_my_card",
    ):
        assert name in names


def test_existing_intents_not_regressed():
    rec = IntentRecognizer()
    cases = {
        "取消预约 1001": "cancel_booking",
        "我的会员卡": "get_my_cards",
        "余额": "get_my_balance",
        "我的预约": "get_my_bookings",
        "帮我预约瑜伽": "create_booking",
        "明天有什么课": "query_schedules",
        "查课程": "query_courses",
        "常规卡规则": "card_rule",
    }
    for text, expected in cases.items():
        assert rec.recognize(text)["intent"] == expected, text
