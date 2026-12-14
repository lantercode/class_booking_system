"""LLM Provider 工厂：多 Provider 注册表 + 进程内单例 + 生命周期关闭。

约定：
  - 未启用（``AI_LLM_ENABLED=false``）时**不在启动阶段构造 Provider**，
    线上行为与纯规则链路完全一致；
  - 调用方需要判断开关时使用 ``is_llm_enabled()``，不要直接读 Settings；
  - 多 Provider 模式：settings.llm_providers 返回 {name: spec}，
    get_llm_provider("ark") / get_llm_provider("deepseek") 按需构造；
  - 单 Provider 模式（旧配置）：默认 provider 名是 "ark"，行为不变。
"""

from __future__ import annotations

import logging

from app.ai.llm.base import LLMProvider
from app.ai.llm.openai_compat import OpenAICompatProvider
from app.core.config import get_settings

logger = logging.getLogger(__name__)

# provider_name → LLMProvider 单例
_providers: dict[str, LLMProvider] = {}


def is_llm_enabled() -> bool:
    """返回 LLM 总开关状态（默认 False）。"""
    return get_settings().AI_LLM_ENABLED


def is_llm_enabled_for_tenant(tenant_id: int | None) -> bool:
    """返回指定租户是否启用 LLM。

    规则（与方案一致）：
      - 总开关关闭 → False；
      - 租户白名单为空 → False（空表示不启用）；
      - tenant_id 为空 → False；
      - 否则仅当 ``str(tenant_id)`` 在去空格后的白名单中才为 True。
    """
    settings = get_settings()
    if not settings.AI_LLM_ENABLED:
        return False
    if tenant_id is None:
        return False

    allowed = [t.strip() for t in settings.AI_LLM_ENABLED_TENANTS.split(",") if t.strip()]
    if not allowed:
        return False
    return str(tenant_id) in allowed


def get_llm_provider(provider_name: str | None = None) -> LLMProvider:
    """返回模块级单例 Provider（首次调用时按配置构造）。

    Args:
        provider_name: Provider 名；None 则取 settings._default_provider_name
                      （多 Provider 模式下是 AI_LLM_PROVIDER，旧模式下是 "ark"）。
    """
    global _providers
    settings = get_settings()
    key = provider_name or settings._default_provider_name

    if key in _providers:
        return _providers[key]

    providers_cfg = settings.llm_providers
    if key not in providers_cfg:
        available = ", ".join(providers_cfg.keys()) or "<none>"
        raise ValueError(
            f"LLM Provider {key!r} 未配置，可用: {available}"
        )

    spec = providers_cfg[key]
    provider = OpenAICompatProvider(
        provider_name=key,
        api_key=spec["api_key"],
        base_url=spec["base_url"],
        model=spec["model"],
        timeout_ms=settings.AI_LLM_TIMEOUT_MS,
        max_retries=settings.AI_LLM_MAX_RETRIES,
        max_tokens=settings.AI_LLM_MAX_TOKENS,
        thinking_disabled=spec.get("thinking_disabled", False),
    )
    _providers[key] = provider
    return provider


def list_llm_provider_names() -> list[str]:
    """返回当前所有可用 Provider 名（仅构造不缓存，用于健康检查）。"""
    return list(get_settings().llm_providers.keys())


async def close_llm_provider(provider_name: str | None = None) -> None:
    """关闭指定 Provider（或全部）并清空缓存（供 lifespan / 测试使用）。"""
    global _providers
    if provider_name is None:
        names = list(_providers.keys())
    else:
        names = [provider_name] if provider_name in _providers else []

    for name in names:
        try:
            await _providers[name].aclose()
        except Exception:  # noqa: BLE001
            logger.exception("[LLM] error closing provider=%s", name)
    if provider_name is None:
        _providers.clear()
    elif provider_name in _providers:
        del _providers[provider_name]


async def close_all_llm_providers() -> None:
    """关闭全部 Provider（lifespan 调用点语义更清晰的别名）。"""
    await close_llm_provider(None)
