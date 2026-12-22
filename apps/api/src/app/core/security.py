from datetime import UTC, datetime, timedelta

from jose import JWTError, jwt

# 第一步：导入需要的模块（提示：bcrypt）
from passlib.context import CryptContext

from app.core.config import get_settings

settings = get_settings()

# 第二步：创建 CryptContext 实例（提示：指定算法为 bcrypt）
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# ==================== 密码相关 ====================


def hash_password(password: str) -> str:
    """
    密码哈希 - 将明文密码转换为不可逆的哈希值

    Args:
        password: 用户输入的明文密码

    Returns:
        哈希后的密码字符串
    """
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """
    密码验证 - 验证用户输入的明文密码是否与哈希值匹配

    Args:
        plain_password: 用户输入的明文密码
        hashed_password: 已存储的哈希值

    Returns:
        如果密码匹配则返回 True，否则返回 False
    """
    return pwd_context.verify(plain_password, hashed_password)


# ==================== Access Token 相关 ====================


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """
    创建访问令牌 - 生成用于访问 API 的访问令牌

    Args:
        data: 访问令牌包含的数据
        expires_delta: 令牌有效期，默认为 None

    Returns:
        访问令牌字符串
    """
    to_encode = data.copy()
    import uuid

    now = datetime.now(UTC)
    to_encode["iat"] = now  # 签发时间（确保唯一性）
    to_encode["jti"] = str(uuid.uuid4())
    # 类型标签：access token 默认写 "access"，但调用方若已指定（如 bind_token
    # 手动写 "bind"），则保留原值。这样不同用途的 token 可互斥校验。
    to_encode.setdefault("type", "access")
    if expires_delta is not None:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode["exp"] = expire
    return jwt.encode(to_encode, settings.JWT_SECRET, algorithm="HS256")


def decode_token(token: str, *, expected_type: str | None = None) -> dict | None:
    """
    解码令牌 - 解码访问令牌，获取令牌中的数据

    Args:
        token: 访问令牌字符串
        expected_type: 可选的类型校验。传了就严格校验 payload["type"]。
            - "access": 兼容期放行「无 type 但含 tenant_id」的旧 access token
              （旧版 create_access_token 没写 type，但一定有 tenant_id）
            - "refresh": 必须 payload["type"] == "refresh"
            - "bind":    必须 payload["type"] == "bind"
            - None:      不校验（宽松模式，仅限限流等对安全无影响的场景）

    Returns:
        成功: 返回 payload 字典；解码失败 / type 不匹配返回 None
    """
    try:
        payload = jwt.decode(
            token, settings.JWT_SECRET, algorithms=["HS256"], options={"leeway": 10}
        )
    except JWTError:
        return None

    if expected_type is None:
        return payload

    token_type = payload.get("type")

    if expected_type == "access":
        # 兼容期：旧 access token 没写 type，但一定有 tenant_id / user_id
        # （refresh token 恰恰相反：有 type="refresh" 但没 tenant_id）
        if token_type == "access":
            return payload
        if token_type is None and payload.get("tenant_id"):
            return payload
        return None

    # 其他类型严格匹配
    return payload if token_type == expected_type else None


# ==================== Refresh Token 相关（新增）====================


def create_refresh_token(data: dict) -> str:
    """创建刷新令牌（7天有效）"""
    import uuid

    to_encode = data.copy()
    now = datetime.now(UTC)
    to_encode["iat"] = now  # 签发时间（确保唯一性）
    to_encode["exp"] = now + timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS)
    # type=refresh 有什么用？用于区分 access_token 和 refresh_token，避免在黑名单中误判
    # 2. 用于在黑名单中根据 type 字段判断是否需要拉黑（access_token 不需要）
    # 3. 用于在黑名单中根据 type 字段判断是否需要拉黑（refresh_token 需要）
    to_encode["type"] = "refresh"
    to_encode["jti"] = str(uuid.uuid4())  # JWT ID（全局唯一标识符）
    return jwt.encode(to_encode, settings.JWT_SECRET, algorithm="HS256")


# ==================== Token 黑名单相关（新增）====================


async def add_token_to_blacklist(
    token: str, redis, ttl_seconds: int | None = None
) -> None:
    """将令牌加入黑名单

    Args:
        token: 令牌字符串
        redis: Redis 客户端
        ttl_seconds: 黑名单 TTL（秒）。
            None  -> 使用 refresh_token 默认 7 天（兼容既有调用）
            > 0   -> 使用传入秒数（access_token 按剩余有效期写入）
            <= 0  -> 跳过写入（token 已过期，无需拉黑）
    """
    if not settings.ENABLE_TOKEN_BLACKLIST:
        return
    if ttl_seconds is not None and ttl_seconds <= 0:
        return
    key = f"{settings.REDIS_TOKEN_BLACKLIST_PREFIX}{token}"
    ttl = (
        timedelta(seconds=ttl_seconds)
        if ttl_seconds is not None
        else timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS)
    )
    await redis.setex(key, ttl, "1")


async def is_token_blacklisted(token: str, redis) -> bool:
    """检查令牌是否在黑名单中"""
    if not settings.ENABLE_TOKEN_BLACKLIST:
        return False
    key = f"{settings.REDIS_TOKEN_BLACKLIST_PREFIX}{token}"
    return await redis.exists(key) == 1


async def consume_token_once(token: str, redis, ttl_seconds: int) -> bool:
    """原子消费一次性令牌（F-1 轮换原子化）

    "检查是否存在" 与 "写入标记" 合并为 Redis 单条 ``SET NX`` 命令执行，
    中间不存在其他请求插入的窗口，因此并发调用中只有一个能抢到令牌。

    Args:
        token: 待消费的一次性令牌（refresh_token）
        redis: Redis 客户端
        ttl_seconds: 标记 TTL（秒），必须覆盖令牌剩余有效期，否则过期后可重放

    Returns:
        True  -> 本次调用抢到令牌，可以继续签发新 token
        False -> 令牌已被其他请求消费（或已废弃），必须拒绝
    """
    if not settings.ENABLE_TOKEN_BLACKLIST:
        return True
    if ttl_seconds <= 0:
        return True
    key = f"{settings.REDIS_TOKEN_BLACKLIST_PREFIX}{token}"
    return bool(await redis.set(key, "1", ex=ttl_seconds, nx=True))


def get_token_remaining_ttl(token: str) -> int | None:
    """获取令牌剩余有效期（秒）

    Returns:
        剩余秒数（可能为负，表示已过期）；
        解码失败或 payload 中无 exp 字段时返回 None
    """
    payload = decode_token(token)
    if payload is None:
        return None
    exp = payload.get("exp")
    if exp is None:
        return None
    try:
        exp_ts = int(exp)
    except (TypeError, ValueError):
        return None
    now_ts = int(datetime.now(UTC).timestamp())
    return exp_ts - now_ts
