"""应用配置 - 基于 Pydantic Settings 加载 .env."""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _find_project_root(start: Path) -> Path:
    current = start.resolve()
    for p in [current, *current.parents]:
        if (p / ".env").exists():
            return p
    for p in [current, *current.parents]:
        if (p / "pyproject.toml").exists():
            return p
    return current.parent


PROJECT_ROOT = _find_project_root(Path(__file__))

_env_file = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_env_file) if _env_file.exists() else None,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    APP_NAME: str = "dance-saas"
    APP_ENV: str = "development"
    APP_DEBUG: bool = False

    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000

    DATABASE_URL: str = "postgresql+asyncpg://dance:dance_dev_pass@localhost:5432/dance_saas"

    # ============================================================
    # E-7：数据库连接池与语句超时
    # 仅作用于应用 engine（app.core.database）；alembic 使用自己的 engine，
    # 不受这些配置影响（迁移可能长时间运行，不应被 30s 截断）。
    # ============================================================
    # 常驻连接数
    DB_POOL_SIZE: int = 10
    # 峰值可额外创建的连接数（超出且池满时按 DB_POOL_TIMEOUT 等待）
    DB_MAX_OVERFLOW: int = 20
    # 从连接池获取连接的等待超时（秒）
    DB_POOL_TIMEOUT: int = 30
    # 连接回收周期（秒），避免被 DB / 中间件的 idle 超时静默断连
    DB_POOL_RECYCLE: int = 1800
    # 单条 SQL 执行上限（毫秒），经 asyncpg server_settings.statement_timeout 下发；
    # 0 表示不限制（不建议生产使用）
    DB_STATEMENT_TIMEOUT_MS: int = 30000
    # 禁用连接池（每条查询独立连接，用完即关）。
    # 仅供"每个用例独立事件循环"的测试环境使用，避免池化连接跨 loop 复用；
    # 生产保持 False。
    DB_POOL_DISABLED: bool = False

    REDIS_URL: str = "redis://localhost:6379/0"

    # AI 对话限流（按登录用户，仅作用于 /api/v1/ai/chat）
    AI_CHAT_RATE_LIMIT: int = 20
    AI_CHAT_RATE_WINDOW: int = 60

    # 认证类接口 IP 限流（S-3：登录/注册/微信登录，防撞库与批量注册）
    # <= 0 表示关闭（测试环境通过 conftest 置 0，避免用例之间互相打满窗口）
    AUTH_RATE_LIMIT: int = 10
    AUTH_RATE_WINDOW: int = 60

    # Tool 执行审计开关（测试环境关闭，避免单测写库）
    AI_TOOL_AUDIT_ENABLED: bool = True

    # E-6：管理端写操作（POST/PUT/PATCH/DELETE）通用审计开关。
    # 复用 audit_logs 表与 notification.service.record_audit，不新增表/记录器；
    # 关闭后中间件不做任何数据库写入（仅透传请求）。
    AUDIT_WRITE_REQUESTS_ENABLED: bool = True

    # 语音识别（ASR）
    ASR_PROVIDER: Literal["mock", "bailian"] = "mock"
    ASR_MOCK_TEXT: str = "帮我查一下明天的瑜伽课"
    ASR_MAX_AUDIO_BYTES: int = 2 * 1024 * 1024

    # ---- 阿里云百炼 Qwen-Audio-ASR-Flash-Message（WebSocket 实时流式） ----
    # WSS endpoint 形态：wss://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference
    # WorkspaceId 从 bailian.console.aliyun.com → 设置 → 业务空间 获取
    BAILIAN_ASR_API_KEY: str = Field(default="", repr=False)
    BAILIAN_ASR_WS_URL: str = ""
    BAILIAN_ASR_MODEL: str = "qwen-audio-3.1-asr-flash-message"
    # 实时流式专用模型：会持续返回中间结果（边说边出字）
    BAILIAN_ASR_STREAM_MODEL: str = "qwen-audio-3.1-asr-flash-streaming"
    BAILIAN_ASR_TIMEOUT_SECONDS: float = 15.0
    # 可选：预编译热词表 ID（百炼控制台创建）
    BAILIAN_ASR_VOCABULARY_ID: str = ""

    # ============================================================
    # AI LLM 接入（多 Provider，统一 OpenAI 兼容协议）
    # ============================================================
    AI_LLM_ENABLED: bool = False
    # ---- 多 Provider 配置（JSON，覆盖下方 ARK_API_KEY 旧配置） ----
    # 示例：
    #   AI_LLM_PROVIDERS_JSON='[
    #     {"name":"ark","api_key":"xxx","base_url":"https://ark.cn-beijing.volces.com/api/v3","model":"doubao-seed-2-1-lite-260915","thinking_disabled":true},
    #     {"name":"deepseek","api_key":"yyy","base_url":"https://api.deepseek.com/v1","model":"deepseek-chat"}
    #   ]'
    AI_LLM_PROVIDERS_JSON: str = Field(default="", repr=False)
    # 默认 Provider 名（多 Provider 模式下必填）；空则从 ARK_API_KEY 旧配置自动构造
    AI_LLM_PROVIDER: str = ""

    # ---- 旧单 Provider 配置（向后兼容，未配 JSON 时生效） ----
    ARK_API_KEY: str = Field(default="", repr=False)
    AI_LLM_BASE_URL: str = "https://ark.cn-beijing.volces.com/api/v3"
    AI_LLM_MODEL: str = "doubao-seed-2-1-lite-260915"
    # 模型白名单（逗号分隔），防止误配视频/高价模型（多 Provider 模式下此白名单对所有 Provider 生效）
    AI_LLM_ALLOWED_MODELS: str = (
        "doubao-seed-2-1-lite-260915,"
        "doubao-seed-2-1-pro-260915,"
        "doubao-seed-2-0-lite-260428,"
        "doubao-seed-evolving"
    )
    # 单次模型调用超时（毫秒）
    AI_LLM_TIMEOUT_MS: int = 6000
    # 单次 /ai/chat 的 LLM 总预算（毫秒）
    AI_LLM_TOTAL_BUDGET_MS: int = 15000
    AI_LLM_MAX_TOKENS: int = 800
    AI_LLM_MAX_RETRIES: int = 2
    # 单请求最大模型调用轮次（Phase 2 默认 4；P95 超 12 秒时回退为 2）
    AI_LLM_MAX_TOOL_LOOPS: int = 4
    # 上下文裁剪：历史消息条数上限与字符预算（双限，优先保留最近消息）
    AI_LLM_HISTORY_LIMIT: int = 6
    AI_LLM_HISTORY_MAX_CHARS: int = 2000
    # 只读闸门：为 True 时写工具不进入模型可见工具集
    AI_LLM_READONLY_ONLY: bool = True
    # 写操作 Agent 总开关：仅当 READONLY_ONLY=False 且本项为 True 时写工具才可见
    AI_LLM_WRITE_TOOLS: bool = False
    # 租户灰度白名单（逗号分隔租户标识），空表示不启用
    AI_LLM_ENABLED_TENANTS: str = ""

    # ============================================================
    # 会员续费预警（站内消息；默认关闭，按租户灰度）
    # ============================================================
    AI_RENEWAL_ALERT_ENABLED: bool = False
    # N 天内到期即预警
    AI_RENEWAL_ALERT_DAYS: int = 7
    # 剩余课时 ≤ 阈值即预警
    AI_RENEWAL_ALERT_CREDITS_THRESHOLD: int = 3
    # 单租户每日最多发送条数（防打扰）
    AI_RENEWAL_ALERT_MAX_PER_DAY: int = 50
    # 租户白名单（逗号分隔 tenant_id），空表示不启用
    AI_RENEWAL_ALERT_TENANTS: str = ""

    # Redis 认证密码；开发环境可留空，生产环境必须设置
    REDIS_PASSWORD: str = ""

    JWT_SECRET: str = "change_me"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 120
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # AI 写操作确认令牌（action_token）专用密钥。
    # 留空 = 回退 JWT_SECRET（仅兼容存量部署，会打 warning）；
    # 生产建议单独配置，避免确认令牌与登录令牌共用同一密钥。
    ACTION_TOKEN_SECRET: str = ""

    # Token Blacklist 配置
    REDIS_TOKEN_BLACKLIST_PREFIX: str = "blacklist:"
    ENABLE_TOKEN_BLACKLIST: bool = True

    # RBAC 权限校验开关：False = 执行真实权限校验（生产必须为 False）
    # 仅限本地调试时临时置 True；禁止在任何部署环境中开启
    PERMISSION_CHECK_BYPASS: bool = False

    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:5174,http://localhost:5175"

    WECHAT_APP_ID: str = ""
    WECHAT_SECRET: str = ""

    AUTO_FINISH_ENABLED: bool = True
    AUTO_FINISH_GRACE_MINUTES: int = 30

    # 自动取消人数不足课程
    AUTO_CANCEL_UNDERBOOKED_ENABLED: bool = True
    # 常规课成课规则兜底默认值（租户在「机构设置 → 预约配置」中修改，
    # 租户未配置时使用这里的默认值）
    REGULAR_CLASS_MIN_STUDENTS: int = 4
    REGULAR_CLASS_CANCEL_BEFORE_MINUTES: int = 90

    # F6.3：PENDING 期卡超期未激活自动作废
    PENDING_CARD_CANCEL_ENABLED: bool = True
    PENDING_CARD_CANCEL_DAYS: int = 90

    # ============================================================
    # 幂等键表（idempotency_keys）保留期清理
    # ============================================================
    # 总开关；关闭后每日生产者直接返回，不做任何删除
    IDEMPOTENCY_CLEANUP_ENABLED: bool = True
    # 保留天数：created_at 早于 now - N 天的记录视为过期
    IDEMPOTENCY_KEY_RETENTION_DAYS: int = 7
    # 单批删除行数（PostgreSQL 用 CTE + LIMIT 分批，避免长事务与锁表）
    IDEMPOTENCY_CLEANUP_BATCH_SIZE: int = 1000

    # ============================================================
    # 异步任务队列（JobQueue）
    # ============================================================
    # Worker 总开关；默认关闭，生产环境置 True
    TASK_WORKER_ENABLED: bool = False
    # 每轮 claim 批量捞取的最大任务数
    TASK_WORKER_BATCH_SIZE: int = 20
    # RUNNING 状态的租约超时（秒）；超过此值未更新租约的任务可被其他 Worker 捞回
    TASK_WORKER_LEASE_SECONDS: int = 120
    # 单次入队的最大重试次数（attempts 达到此值后标记为 DEAD，不再重试）
    TASK_WORKER_MAX_ATTEMPTS: int = 3
    # Worker 主循环 tick 间隔（秒）
    TASK_WORKER_TICK_SECONDS: float = 1.0

    # ---- 实时推送（阶段 4） ----
    NOTIFY_HEARTBEAT_SECONDS: int = 25
    NOTIFY_MAX_CONNECTIONS_PER_USER: int = 3
    # 单用户（user_id=0 为租户广播）每秒最多投递的信号数，超限丢弃（可凭 HTTP 补齐）
    NOTIFY_MAX_EVENTS_PER_SECOND: int = 20

    # ============================================================
    # F7：文件存储配置
    # ============================================================
    STORAGE_BACKEND: Literal["local", "oss"] = "local"

    # 本地存储（开发期降级方案）
    LOCAL_UPLOAD_DIR: str = str(PROJECT_ROOT / ".uploads")
    LOCAL_UPLOAD_PUBLIC_URL_PREFIX: str = "/uploads"

    # 阿里云 OSS（生产推荐）
    OSS_ENDPOINT: str = ""            # e.g. oss-cn-shanghai.aliyuncs.com
    OSS_REGION: str = ""              # e.g. cn-shanghai
    # 凭证模式：static=静态 AK/SK；ecs_role=ECS 实例 RAM 角色（STS 临时凭证，自动刷新）
    OSS_CREDENTIALS_MODE: Literal["static", "ecs_role"] = "static"
    OSS_ROLE_NAME: str = ""           # ecs_role 模式必填，e.g. class-booking-oss-role
    OSS_ACCESS_KEY_ID: str = ""       # 仅 static 模式使用
    OSS_ACCESS_KEY_SECRET: str = ""   # 仅 static 模式使用
    OSS_BUCKET: str = ""
    OSS_PUBLIC_BASE_URL: str = ""     # 可选；仅本地/公读场景直链使用，私有桶走预签名
    # 预签名有效期（秒）：默认 1 小时；上限 7 天（OSS 服务端限制 604800）
    OSS_PRESIGN_TTL_SECONDS: int = 3600

    @model_validator(mode="after")
    def validate_storage_backend(self) -> "Settings":
        """存储配置校验：生产禁用 local；oss 模式必填 OSS_*."""
        is_production = self.APP_ENV.strip().lower() == "production"

        if self.STORAGE_BACKEND == "local" and is_production:
            raise RuntimeError(
                "生产环境禁止 STORAGE_BACKEND=local；请配置阿里云 OSS 并设置 STORAGE_BACKEND=oss"
            )

        if self.STORAGE_BACKEND == "oss":
            missing: list[str] = []
            if not self.OSS_ENDPOINT:
                missing.append("OSS_ENDPOINT")
            if not self.OSS_REGION:
                missing.append("OSS_REGION")
            if not self.OSS_BUCKET:
                missing.append("OSS_BUCKET")
            if self.OSS_CREDENTIALS_MODE == "ecs_role":
                # ECS RAM 角色模式：AK/SK 由实例元数据服务签发，不应落盘
                if not self.OSS_ROLE_NAME:
                    missing.append("OSS_ROLE_NAME")
            else:
                if not self.OSS_ACCESS_KEY_ID:
                    missing.append("OSS_ACCESS_KEY_ID")
                if not self.OSS_ACCESS_KEY_SECRET:
                    missing.append("OSS_ACCESS_KEY_SECRET")

            if missing:
                raise ValueError(
                    f"STORAGE_BACKEND=oss 时以下配置项必填: {', '.join(missing)}"
                )

        # 预签名有效期：60 秒 ~ 7 天（OSS 服务端硬上限 604800 秒）
        if not 60 <= self.OSS_PRESIGN_TTL_SECONDS <= 604800:
            raise ValueError(
                "OSS_PRESIGN_TTL_SECONDS 必须在 60 ~ 604800（7 天）之间，"
                f"当前值 {self.OSS_PRESIGN_TTL_SECONDS}"
            )

        return self

    @model_validator(mode="after")
    def validate_jwt_secret(self) -> "Settings":
        """生产环境必须使用足够长且非默认的 JWT 密钥。"""
        if not self.is_production:
            return self

        secret = self.JWT_SECRET.strip()
        weak_secrets = {
            "change_me",
            "change_me_to_strong_jwt_secret",
            "please_change_me_in_production_use_openssl_rand",
        }
        if not secret or len(secret) < 32 or secret in weak_secrets:
            raise ValueError(
                "生产环境 JWT_SECRET 过弱：请配置至少 32 位的随机密钥，且不得使用已知默认值"
            )

        return self

    @model_validator(mode="after")
    def validate_llm(self) -> "Settings":
        """AI LLM 配置校验：仅在启用时校验，关闭状态下不因缺少 Key 启动失败。

        优先级：AI_LLM_PROVIDERS_JSON（多 Provider）> ARK_API_KEY（旧单 Provider）。
        """
        if not self.AI_LLM_ENABLED:
            return self

        # 先构造 provider 列表（复用下方 property 逻辑，避免重复解析）
        providers = self._build_provider_specs()
        if not providers:
            raise ValueError(
                "启用 AI_LLM 时必须提供至少一个 Provider："
                "要么设置 AI_LLM_PROVIDERS_JSON，要么设置 ARK_API_KEY"
            )

        # 指定默认 Provider 时必须存在
        if self.AI_LLM_PROVIDER and self.AI_LLM_PROVIDER not in providers:
            raise ValueError(
                f"AI_LLM_PROVIDER={self.AI_LLM_PROVIDER!r} 不在可用 Provider 中，"
                f"可用: {list(providers.keys())}"
            )

        # 默认 Provider 未指定时，多 Provider 模式下必须显式指定
        if not self.AI_LLM_PROVIDER and self.AI_LLM_PROVIDERS_JSON.strip():
            raise ValueError(
                "使用 AI_LLM_PROVIDERS_JSON 多 Provider 模式时，"
                "必须同时设置 AI_LLM_PROVIDER 指定默认 Provider 名"
            )

        # 每个 Provider 的 api_key 必填
        for name, spec in providers.items():
            if not spec.get("api_key", "").strip():
                raise ValueError(f"Provider {name!r} 缺少 api_key")

        # 模型白名单校验（仅对旧单 Provider 模式；多 Provider 模式下跳过白名单）
        if not self.AI_LLM_PROVIDERS_JSON.strip():
            default_provider = self._default_provider_name or "ark"
            model = providers[default_provider].get("model", "")
            if model and model not in self.ai_llm_allowed_model_list:
                raise ValueError(
                    f"Provider {default_provider!r} 的 model={model!r} 不在 "
                    f"AI_LLM_ALLOWED_MODELS 允许清单内"
                )

        if self.AI_LLM_TIMEOUT_MS >= self.AI_LLM_TOTAL_BUDGET_MS:
            raise ValueError(
                "AI_LLM_TIMEOUT_MS 必须小于 AI_LLM_TOTAL_BUDGET_MS，"
                f"当前值 {self.AI_LLM_TIMEOUT_MS} >= {self.AI_LLM_TOTAL_BUDGET_MS}"
            )

        return self

    def _build_provider_specs(self) -> dict[str, dict[str, Any]]:
        """构造 Provider 规格字典（多 Provider JSON > 旧单 Provider）。"""
        # 多 Provider JSON 模式
        if self.AI_LLM_PROVIDERS_JSON.strip():
            try:
                raw = json.loads(self.AI_LLM_PROVIDERS_JSON)
            except json.JSONDecodeError as exc:
                raise ValueError(f"AI_LLM_PROVIDERS_JSON 不是合法 JSON: {exc}") from exc
            if not isinstance(raw, list) or not raw:
                raise ValueError("AI_LLM_PROVIDERS_JSON 必须是非空数组")
            result: dict[str, dict[str, Any]] = {}
            for item in raw:
                if not isinstance(item, dict):
                    raise ValueError(f"AI_LLM_PROVIDERS_JSON 每项必须是 object: {item!r}")
                name = str(item.get("name", "")).strip()
                if not name:
                    raise ValueError("AI_LLM_PROVIDERS_JSON 每项必须有 non-empty 'name'")
                result[name] = {
                    "api_key": str(item.get("api_key", "")),
                    "base_url": str(item.get("base_url", "")).rstrip("/"),
                    "model": str(item.get("model", "")),
                    "thinking_disabled": bool(item.get("thinking_disabled", False)),
                }
            return result

        # 旧单 Provider 模式（向后兼容）
        if self.ARK_API_KEY.strip():
            return {
                "ark": {
                    "api_key": self.ARK_API_KEY,
                    "base_url": self.AI_LLM_BASE_URL.rstrip("/"),
                    "model": self.AI_LLM_MODEL,
                    "thinking_disabled": True,  # 旧配置默认是豆包，关闭 thinking
                }
            }

        return {}

    @property
    def llm_providers(self) -> dict[str, dict[str, Any]]:
        """Provider 规格字典（name → spec），给 factory.py 用。"""
        return self._build_provider_specs()

    @property
    def _default_provider_name(self) -> str:
        """默认 Provider 名（供 factory 和内部校验使用）。"""
        if self.AI_LLM_PROVIDER.strip():
            return self.AI_LLM_PROVIDER.strip()
        # 旧配置未指定 AI_LLM_PROVIDER 时默认 "ark"
        return "ark"

    @property
    def is_production(self) -> bool:
        """便捷属性：是否运行在生产环境。"""
        return self.APP_ENV.strip().lower() == "production"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def ai_llm_allowed_model_list(self) -> list[str]:
        """模型白名单（去空格后的列表）。"""
        return [m.strip() for m in self.AI_LLM_ALLOWED_MODELS.split(",") if m.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
