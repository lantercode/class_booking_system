"""Tool 结果脱敏（落库 / 审计用）。

约束：
  - 只处理"要持久化"的文本与结构化数据，不改变用户可见的对话回复；
  - 最小实现：手机号正则脱敏 + 姓名保留首字脱敏；
  - 不引入新依赖，纯函数便于单测。
"""

from __future__ import annotations

import re
from typing import Any

# 中国大陆手机号（11 位，1 开头，第二位 3-9）
_PHONE_PATTERN = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")

# 结构化字段名命中以下关键字时按姓名规则脱敏
_NAME_KEYS = frozenset({"student_name", "real_name", "nickname", "user_name", "teacher_name"})


def mask_phone(text: str) -> str:
    """138****8000 形式脱敏手机号。"""
    return _PHONE_PATTERN.sub(r"\1****\3", text)


def mask_person_name(name: str | None) -> str:
    """姓名脱敏：保留首字，其余用 * 代替（如「张三」→「张*」）。"""
    cleaned = (name or "").strip()
    if not cleaned:
        return "*"
    if len(cleaned) == 1:
        return f"{cleaned}*"
    return f"{cleaned[0]}{'*' * (len(cleaned) - 1)}"


def redact_text(text: str | None) -> str | None:
    """持久化文本脱敏：仅处理手机号等可识别 PII。"""
    if text is None:
        return None
    return mask_phone(text)


def redact_data(data: Any) -> Any:
    """结构化结果脱敏：递归处理字典 / 列表中的手机号与姓名字段。"""
    if isinstance(data, dict):
        return {
            key: (
                mask_person_name(value)
                if key in _NAME_KEYS and isinstance(value, str)
                else redact_data(value)
            )
            for key, value in data.items()
        }
    if isinstance(data, list):
        return [redact_data(item) for item in data]
    if isinstance(data, str):
        return mask_phone(data)
    return data


__all__ = ["mask_phone", "mask_person_name", "redact_text", "redact_data"]
