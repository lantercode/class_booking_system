"""ASR 服务单元测试：只测校验与编排，不触网。"""

import pytest

from app.modules.asr.provider import ASRError, ASRValidationError, MockASRProvider
from app.modules.asr.service import ASRService


class _FakeProvider:
    def __init__(self, text: str = "帮我查课程") -> None:
        self.text = text
        self.calls: list[dict] = []

    async def transcribe(self, audio: bytes, *, audio_format: str, sample_rate: int) -> str:
        self.calls.append(
            {"size": len(audio), "format": audio_format, "sample_rate": sample_rate}
        )
        return self.text


async def test_transcribe_returns_trimmed_text_and_passes_format():
    provider = _FakeProvider("  帮我查课程  ")
    service = ASRService(provider, max_audio_bytes=1024)

    text = await service.transcribe(b"audio", "voice.mp3")

    assert text == "帮我查课程"
    assert provider.calls == [{"size": 5, "format": "mp3", "sample_rate": 16000}]


async def test_rejects_empty_audio():
    service = ASRService(_FakeProvider(), max_audio_bytes=1024)

    with pytest.raises(ASRValidationError):
        await service.transcribe(b"", "voice.mp3")


async def test_rejects_oversized_audio():
    service = ASRService(_FakeProvider(), max_audio_bytes=10)

    with pytest.raises(ASRValidationError):
        await service.transcribe(b"x" * 11, "voice.mp3")


async def test_rejects_unsupported_format():
    service = ASRService(_FakeProvider(), max_audio_bytes=1024)

    with pytest.raises(ASRValidationError):
        await service.transcribe(b"audio", "voice.aac")


async def test_empty_provider_result_raises():
    service = ASRService(_FakeProvider("   "), max_audio_bytes=1024)

    with pytest.raises(ASRError):
        await service.transcribe(b"audio", "voice.mp3")


async def test_mock_provider_returns_configured_text():
    provider = MockASRProvider("查一下明天的课")

    text = await provider.transcribe(b"audio", audio_format="mp3", sample_rate=16000)

    assert text == "查一下明天的课"
