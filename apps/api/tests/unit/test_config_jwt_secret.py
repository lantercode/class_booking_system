"""S-2：生产环境 JWT_SECRET 强度校验单测。"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings

VALID_TEST_SECRET = "S2-test-only-" + "a7F3c9E2" * 6 + "XYZ"


@pytest.fixture(autouse=True)
def isolate_settings_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """清除进程环境中的 Settings 字段，避免无关配置影响测试。"""
    for field_name in Settings.model_fields:
        monkeypatch.delenv(field_name, raising=False)
        monkeypatch.delenv(field_name.lower(), raising=False)


def make_settings(*, app_env: str, jwt_secret: str) -> Settings:
    """使用全假值构造配置，并满足既有生产 OSS 校验。"""
    return Settings(
        _env_file=None,
        APP_ENV=app_env,
        JWT_SECRET=jwt_secret,
        STORAGE_BACKEND="oss",
        OSS_ENDPOINT="oss-cn-test.aliyuncs.com",
        OSS_REGION="cn-test",
        OSS_BUCKET="s2-unit-test-bucket",
        OSS_CREDENTIALS_MODE="static",
        OSS_ACCESS_KEY_ID="s2-unit-test-access-key-id",
        OSS_ACCESS_KEY_SECRET="s2-unit-test-access-key-secret",
    )


@pytest.mark.parametrize(
    "jwt_secret",
    [
        "",
        "change_me",
        "change_me_to_strong_jwt_secret",
        "please_change_me_in_production_use_openssl_rand",
        "s2-short-test-secret",
        " \t\n",
    ],
    ids=["empty", "default", "weak-known-1", "weak-known-2", "too-short", "whitespace"],
)
def test_production_rejects_weak_jwt_secret(jwt_secret: str) -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(app_env="production", jwt_secret=jwt_secret)

    error_text = str(exc_info.value)
    assert "JWT_SECRET" in error_text
    if jwt_secret.strip():
        assert jwt_secret not in error_text


def test_production_accepts_64_character_test_secret() -> None:
    assert len(VALID_TEST_SECRET) == 64

    settings = make_settings(app_env="production", jwt_secret=VALID_TEST_SECRET)

    assert settings.JWT_SECRET == VALID_TEST_SECRET


def test_development_keeps_accepting_default_jwt_secret() -> None:
    settings = make_settings(app_env="development", jwt_secret="change_me")

    assert settings.JWT_SECRET == "change_me"
