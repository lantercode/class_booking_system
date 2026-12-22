"""
意图识别
职责：将用户自然语言转为结构化意图 + 提取参数

当前版本：关键词匹配 + 规则提取（无需 LLM）
后续版本：接入 LLM 进行语义理解，作为 fallback
"""

import re
from typing import Any


class IntentRecognizer:
    """
    意图识别器

    输入：用户自然语言
    输出：{"intent": "...", "confidence": 0.8, "params": {...}}
    """

    # 意图 → 关键词映射（按优先级排序）
    # 注意：create_booking 的动作关键词（"帮我预约"）必须在 query_schedules 之前匹配，
    # 因为"帮我预约明天"包含"明天"但意图是操作而非查询。
    # "可以预约"是查询意图，放在 query_schedules 中。
    INTENTS = [
        # get_booking_policy 必须在 cancel_booking 之前：
        # "取消规则" / "多久前取消" 包含"取消"，需优先匹配规则查询而非取消操作。
        ("get_booking_policy", [
            "取消规则", "提前多久", "能提前几天约", "截止时间", "预约规则", "多久前取消",
        ]),
        ("cancel_booking", ["取消", "退课", "退订", "不去了", "取消预约"]),
        ("get_my_cards", [
            "我的会员卡", "我的卡", "年卡", "期限卡", "次卡", "我有几张卡", "卡列表",
        ]),
        ("get_my_card_transactions", [
            "流水", "消费记录", "扣了几次", "扣费记录", "消费明细", "课时明细",
        ]),
        ("get_my_balance", [
            "余额", "还剩多少", "剩多少", "课时余额", "还有多少课", "剩余课时",
            "还有多少课时", "多少课时", "多少节课",
        ]),
        ("get_my_bookings", [
            "我的预约", "我报了什么", "我的课", "预约记录", "报名记录",
            "预约了哪些", "约了哪些", "预约的课",
            "几节课", "还有几节", "还有多少节", "上了几节", "几节没上",
        ]),
        # 以下三个写/查意图必须排在 query_schedules 宽词之前，
        # 避免"改到周五" / "这个排期详情"被误判成查排期。
        # 同时排在 create_booking 之前，避免"改期预约 1001"被"预约"误判成新建预约。
        ("reschedule_booking", [
            "改期", "换成", "换到", "改到", "换时间", "调到", "换一节课", "改派",
        ]),
        ("get_schedule_detail", [
            "详情", "还剩几个位置", "还有名额吗", "还有名额", "这个老师", "排期详情",
        ]),
        ("recommend_card_for_schedule", [
            "用什么卡", "哪张卡", "推荐卡", "该用哪张", "用哪张卡",
        ]),
        ("create_booking", ["帮我预约", "帮我约", "我想约", "我要上", "我要约", "预约", "预定", "报名"]),
        ("manage_my_card", ["激活卡", "解冻卡", "提前解冻", "激活一下", "解冻一下"]),
        ("card_rule", ["常规卡", "私教卡", "特色卡", "卡类型", "会员卡规则"]),
        (
            "query_schedules",
            ["排期", "明天", "今天", "这周", "下周", "时间表", "什么时候", "几点", "有什么课", "可以预约", "可以约"],
        ),
        ("query_courses", ["课程", "有什么", "搜索", "找", "查"]),
    ]

    # 意图描述与示例（供 GET /api/v1/ai/intents 调试接口对外枚举）
    INTENT_DESCRIPTIONS = {
        "cancel_booking": "取消已有预约",
        "get_my_cards": "查询当前用户本人的会员卡（次卡/期限卡）",
        "get_my_card_transactions": "查询当前用户会员卡的消费流水",
        "get_my_balance": "查询当前用户的课时余额",
        "get_my_bookings": "查询当前用户的预约记录",
        "create_booking": "预约指定排期的课程",
        "reschedule_booking": "改期或改派已有预约（换排期/同排期换卡）",
        "get_schedule_detail": "查询指定排期的详情（课程、老师、教室、时间、容量、剩余名额）",
        "recommend_card_for_schedule": "为指定排期推荐当前用户可用的会员卡",
        "manage_my_card": "管理本人会员卡状态（激活/解冻）",
        "get_booking_policy": "查询当前机构的预约/取消规则",
        "query_schedules": "查询指定日期范围内的排期",
        "query_courses": "搜索课程列表",
        "card_rule": "说明会员卡与课程类型的匹配规则",
    }

    INTENT_EXAMPLES = {
        "cancel_booking": ["取消预约 1001", "我不想去了，帮我退课"],
        "get_my_cards": ["我的会员卡有哪些", "查一下我的年卡"],
        "get_my_card_transactions": ["我的课时流水", "查一下扣了几次"],
        "get_my_balance": ["我的课时余额还剩多少", "我还有多少节课"],
        "get_my_bookings": ["我的预约记录", "我这周报了什么课"],
        "create_booking": ["帮我预约明天的瑜伽课", "我要约一节街舞"],
        "reschedule_booking": ["把预约 1001 改期到排期 2002", "换成周五的课"],
        "get_schedule_detail": ["排期 501 的详情", "这节课还剩几个位置"],
        "recommend_card_for_schedule": ["排期 501 用什么卡", "推荐一张卡给这节课"],
        "manage_my_card": ["激活卡 123", "解冻卡 123"],
        "get_booking_policy": ["取消规则是什么", "能提前几天约课"],
        "query_schedules": ["明天有什么课", "查一下下周的排期"],
        "query_courses": ["查一下有哪些课程", "搜索芭蕾课"],
        "card_rule": ["用常规卡能约私教课吗", "会员卡规则是什么"],
    }

    # upcoming 关键词 — 意图"还有几节课"应只返回未来未完成的预约
    UPCOMING_KEYWORDS = ["还有", "还剩", "即将", "未来", "没上", "未上", "几节没上"]

    # 日期关键词提取
    DATE_PATTERNS = {
        "今天": 0,
        "明天": 1,
        "后天": 2,
    }

    def __init__(self):
        self._last_intent = None
        self._last_params = None

    def recognize(self, user_input: str) -> dict[str, Any]:
        """
        识别用户意图 + 提取参数

        Args:
            user_input: 用户输入，如 "帮我预约明天下午的瑜伽课"

        Returns:
            {
                "intent": "create_booking",
                "confidence": 0.8,
                "params": {
                    "keyword": "瑜伽",
                    "date": "2026-08-08",
                }
            }
        """
        user_input = user_input.strip()
        if not user_input:
            return {"intent": "unknown", "confidence": 0.0, "params": {}}

        # 1. 意图匹配
        intent, confidence = self._match_intent(user_input)

        # 2. 参数提取
        params = self._extract_params(user_input, intent)

        self._last_intent = intent
        self._last_params = params

        return {
            "intent": intent,
            "confidence": confidence,
            "params": params,
        }

    def _match_intent(self, text: str) -> tuple:
        """按优先级匹配意图"""
        # "可以预约"/"可以约"/"可预约" 是查询可用性，不是下单动作；
        # 必须在 create_booking 的"预约"关键词之前判定，否则会被误判为预约。
        if any(kw in text for kw in ("可以预约", "可以约", "可预约")):
            return "query_schedules", 0.8

        for intent, keywords in self.INTENTS:
            for kw in keywords:
                if kw in text:
                    return intent, 0.8
        return "unknown", 0.0

    def _extract_params(self, text: str, intent: str) -> dict[str, Any]:
        """从文本中提取参数"""
        params: dict[str, Any] = {}

        if intent in ("query_courses", "query_schedules", "create_booking"):
            kw = self._extract_course_keyword(text)
            if kw:
                params["keyword"] = kw

        if intent in ("query_schedules", "create_booking"):
            date = self._extract_date(text)
            if date:
                params["date"] = date

        if intent in ("get_my_bookings",):
            params["status"] = self._extract_booking_status(text)
            if any(w in text for w in self.UPCOMING_KEYWORDS):
                params["upcoming"] = True

        if intent == "cancel_booking":
            booking_id = self._extract_booking_id(text)
            if booking_id:
                params["booking_id"] = booking_id

        if intent == "reschedule_booking":
            ids = self._extract_numbers(text)
            if len(ids) >= 1:
                params["booking_id"] = ids[0]
            if len(ids) >= 2:
                params["new_schedule_id"] = ids[1]

        if intent in ("get_schedule_detail", "recommend_card_for_schedule"):
            schedule_id = self._extract_booking_id(text)
            if schedule_id:
                params["schedule_id"] = schedule_id

        if intent == "manage_my_card":
            op = self._extract_card_op(text)
            if op:
                params["op"] = op
            card_id = self._extract_booking_id(text)
            if card_id:
                params["card_id"] = card_id

        return params

    def _extract_course_keyword(self, text: str) -> str | None:
        """提取课程关键词"""
        course_keywords = ["瑜伽", "街舞", "芭蕾", "拉丁", "现代舞", "爵士", "中国舞", "普拉提"]
        for kw in course_keywords:
            if kw in text:
                return kw
        return None

    def _extract_date(self, text: str) -> str | None:
        """提取日期，返回 YYYY-MM-DD 格式"""
        from datetime import datetime, timedelta

        for word, offset in self.DATE_PATTERNS.items():
            if word in text:
                target = datetime.now() + timedelta(days=offset)
                return target.strftime("%Y-%m-%d")

        # 尝试匹配 YYYY-MM-DD 格式
        match = re.search(r"(\d{4}-\d{2}-\d{2})", text)
        if match:
            return match.group(1)

        return None

    def _extract_booking_status(self, text: str) -> str | None:
        """提取预约状态"""
        if any(w in text for w in ["已完成", "已上"]):
            return "completed"
        if any(w in text for w in ["已取消", "取消"]):
            return "cancelled"
        if any(w in text for w in ["未到", "缺席"]):
            return "no_show"
        return None  # 默认全部

    def _extract_booking_id(self, text: str) -> int | None:
        """提取预约 ID"""
        match = re.search(r"(\d{3,})", text)
        if match:
            return int(match.group(1))
        return None

    def _extract_numbers(self, text: str) -> list[int]:
        """提取文本中出现的所有整数（用于改期等需要多个 ID 的场景）。"""
        return [int(m.group(1)) for m in re.finditer(r"(\d{2,})", text)]

    def _extract_card_op(self, text: str) -> str | None:
        """从文本中提取会员卡管理操作类型。"""
        if any(w in text for w in ("激活", "activate")):
            return "activate"
        if any(w in text for w in ("解冻", "unfreeze")):
            return "unfreeze"
        return None

    @property
    def last_intent(self) -> str | None:
        return self._last_intent

    def list_intents(self) -> list[dict[str, Any]]:
        """
        枚举当前规则引擎实际支持的意图（含关键词映射）

        说明：本引擎没有可动态注册的意图表，唯一事实源是类属性 INTENTS；
        此处只做只读枚举，供调试接口 /ai/intents 使用，不参与识别逻辑。
        """
        intents: list[dict[str, Any]] = []
        for intent_name, keywords in self.INTENTS:
            intents.append(
                {
                    "intent": intent_name,
                    "description": self.INTENT_DESCRIPTIONS.get(intent_name, ""),
                    "examples": list(self.INTENT_EXAMPLES.get(intent_name, keywords[:3])),
                    "keywords": list(keywords),
                }
            )
        return intents
