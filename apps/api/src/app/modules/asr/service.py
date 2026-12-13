"""ASR 业务服务：入参校验 + 调用 Provider。"""

from pathlib import Path

from app.core.config import get_settings
from app.modules.asr.provider import ASRError, ASRProvider, ASRValidationError

ALLOWED_AUDIO_FORMATS = frozenset({"mp3", "wav", "pcm", "amr", "opus", "speex"})
DEFAULT_SAMPLE_RATE = 16000


class ASRService:
    def __init__(
        self,
        provider: ASRProvider,
        *,
        max_audio_bytes: int | None = None,
    ) -> None:
        self._provider = provider
        self._max_audio_bytes = (
            max_audio_bytes
            if max_audio_bytes is not None
            else get_settings().ASR_MAX_AUDIO_BYTES
        )

    async def transcribe(self, audio: bytes, filename: str | None) -> str:
        if not audio:
            raise ASRValidationError("音频为空，请重新录制")

        if len(audio) > self._max_audio_bytes:
            limit_mb = self._max_audio_bytes / (1024 * 1024)
            raise ASRValidationError(f"音频过大，请控制在 {limit_mb:.0f}MB 以内")

        audio_format = (Path(filename or "audio.mp3").suffix.lstrip(".") or "mp3").lower()
        if audio_format not in ALLOWED_AUDIO_FORMATS:
            raise ASRValidationError("暂不支持该音频格式，请使用 mp3/wav")

        text = await self._provider.transcribe(
            audio,
            audio_format=audio_format,
            sample_rate=DEFAULT_SAMPLE_RATE,
        )
        text = (text or "").strip()
        if not text:
            raise ASRError("未识别到有效语音，请重试")
        return text


__all__ = ["ALLOWED_AUDIO_FORMATS", "DEFAULT_SAMPLE_RATE", "ASRService"]
