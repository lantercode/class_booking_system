"""ASR Provider 抽象。

- MockASRProvider：本地/测试用，返回固定文本。
- BailianASRProvider：阿里云百炼 WebSocket ASR（生成式，对噪声/多人声/远场识别更强，
  支持热词 / 方言 / 文本润色）。
  - 整段转写：qwen-audio-3.1-asr-flash-message（句子结束时出结果）
  - 实时流式：qwen-audio-3.1-asr-flash-streaming（持续返回中间结果，边说边出字）

协议文档：https://help.aliyun.com/zh/model-studio/qwen-asr-message-websocket-api
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Protocol

import websockets

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class ASRError(Exception):
    """语音识别失败，对外只暴露可读信息。"""


class ASRValidationError(ValueError):
    """音频入参不合法。"""


class ASRProvider(Protocol):
    async def transcribe(
        self, audio: bytes, *, audio_format: str, sample_rate: int
    ) -> str: ...


# ============================================================
# Mock
# ============================================================


class MockASRProvider:
    def __init__(self, text: str | None = None) -> None:
        self._text = text or get_settings().ASR_MOCK_TEXT

    async def transcribe(
        self, audio: bytes, *, audio_format: str, sample_rate: int
    ) -> str:
        return self._text

    def open_stream(
        self, *, audio_format: str = "pcm", sample_rate: int = 16000
    ) -> MockStreamSession:
        return MockStreamSession(self._text)


# ============================================================
# 阿里云百炼 Qwen-Audio-ASR-Flash-Message（WebSocket）
# ============================================================


def _gen_task_id() -> str:
    """百炼要求 task_id 为 32 位不带连字符的十六进制字符串。"""
    return uuid.uuid4().hex


class BailianASRProvider:
    """百炼 WebSocket 语音识别。

    WebSocket 协议交互流程（固定 6 步）：
      1. connect    — 建立连接，握手时 Header 带 Authorization
      2. run-task   — 客户端发 JSON：启动识别任务
      3. task-started — 服务端回 JSON：可以发音频了
      4. 发音频      — 客户端发二进制帧（整段转写一次性发完 / 流式分片持续发）
      5. finish-task — 客户端发 JSON：音频发完了，开始最终识别
      6. task-finished — 服务端回 JSON：任务结束

    模型差异：
      - ``model``（默认 asr-flash-message）：只在句子结束/任务结束时出结果；
      - ``stream_model``（默认 asr-flash-streaming）：持续返回中间结果，
        供 ``BailianStreamSession`` 实现"边说边出字"。

    audio_format 说明：WebSocket 接口只接受未压缩 PCM/WAV。
    如果前端传 mp3/amr 等压缩格式，需要在传入 Provider 前转码为 PCM。
    当前实现假设音频已为 PCM 兼容格式；不支持的格式会在服务端报错。
    """

    def __init__(
        self,
        *,
        api_key: str,
        ws_url: str,
        model: str = "qwen-audio-3.1-asr-flash-message",
        stream_model: str = "",
        vocabulary_id: str = "",
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = api_key
        self._ws_url = ws_url.strip()
        self._model = model
        # 实时流式模型：message 模型只在句子结束时出结果，
        # streaming 模型会持续返回中间结果，才能「边说边出字」。
        self._stream_model = stream_model or model
        self._vocabulary_id = vocabulary_id.strip()
        self._timeout = timeout_seconds

    async def transcribe(
        self, audio: bytes, *, audio_format: str, sample_rate: int
    ) -> str:
        task_id = _gen_task_id()

        # 第 1 步：建立连接
        try:
            ws = await websockets.connect(
                self._ws_url,
                additional_headers={"Authorization": f"Bearer {self._api_key}"},
                # 允许大二进制帧（录音 2MB 以内没问题）
                max_size=32 * 1024 * 1024,
                open_timeout=self._timeout,
                close_timeout=self._timeout,
                # 直连百炼，禁止 websockets 读取系统/环境代理：
                # 机器若配置了 SOCKS 系统代理，自动探测会因缺少 python-socks 直接 ImportError，
                # 表现为「语音识别中断」。
                proxy=None,
            )
        except websockets.InvalidStatusCode as exc:
            status = exc.status_code
            if status in (401, 403):
                raise ASRError("语音识别凭证失效，请联系管理员") from exc
            logger.warning("[BailianASR] ws_handshake_error status=%s", status)
            raise ASRError("语音识别服务暂不可用") from exc
        except websockets.WebSocketException as exc:
            raise ASRError("语音识别服务暂不可用") from exc

        # 交互主循环
        text_parts: list[str] = []
        audio_sent = False

        try:
            # 第 2 步：先发 run-task，启动任务
            run_task = self._build_run_task(task_id, audio_format, sample_rate)
            await ws.send(json.dumps(run_task))

            # 循环收发（直到 task-finished / task-failed）
            async for raw in ws:
                # 服务端可能先发 result-generated（如果模型快速处理），
                # 也可能先发 task-started。两种顺序都要处理。
                if isinstance(raw, bytes):
                    # 二进制帧不是我们发的音频通道（只会从我们发出去），
                    # 服务端回的都是文本帧，忽略异常二进制帧。
                    continue

                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("[BailianASR] ws_bad_json=%s", raw[:100])
                    continue

                event = msg.get("header", {}).get("event", "")

                if event == "task-started":
                    # 第 3 步：收到 task-started → 发音频 + finish-task
                    if not audio_sent:
                        await ws.send(audio)              # 第 4 步：发音频
                        finish = self._build_finish_task(task_id)
                        await ws.send(json.dumps(finish))  # 第 5 步
                        audio_sent = True

                elif event == "result-generated":
                    # 识别中间结果或最终结果
                    sentence = msg.get("payload", {}).get("output", {}).get("sentence", {})
                    t = sentence.get("text") if isinstance(sentence, dict) else None
                    if isinstance(t, str) and t.strip():
                        text_parts.append(t.strip())

                elif event == "task-finished":
                    # 第 6 步：任务结束
                    break

                elif event == "task-failed":
                    err = msg.get("header", {}).get("error_message") or "未知错误"
                    logger.warning("[BailianASR] task_failed msg=%s", raw[:300])
                    raise ASRError(f"语音识别失败：{err}")

                else:
                    logger.debug("[BailianASR] unknown event=%s", event)

        except websockets.WebSocketException as exc:
            raise ASRError("语音识别连接中断，请重试") from exc
        finally:
            await ws.close()

        result = " ".join(text_parts).strip()
        if not result:
            raise ASRError("未识别到有效语音，请重试")
        return result

    def open_stream(
        self, *, audio_format: str = "pcm", sample_rate: int = 16000
    ) -> BailianStreamSession:
        """打开一个流式会话：边收音频边返回识别文本（用于实时上屏）。"""
        return BailianStreamSession(
            self, audio_format=audio_format, sample_rate=sample_rate
        )

    # ---- run-task / finish-task 构造 ----

    def _build_run_task(
        self,
        task_id: str,
        audio_format: str,
        sample_rate: int,
        *,
        model: str | None = None,
    ) -> dict:
        parameters: dict = {
            "sample_rate": sample_rate,
            "format": audio_format,
        }
        if self._vocabulary_id:
            parameters["vocabulary_id"] = self._vocabulary_id

        payload: dict = {
            "task_group": "audio",
            "task": "asr",
            "function": "recognition",
            "model": model or self._model,
            "parameters": parameters,
            "input": {},
        }
        return {
            "header": {
                "action": "run-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": payload,
        }

    @staticmethod
    def _build_finish_task(task_id: str) -> dict:
        return {
            "header": {
                "action": "finish-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": {"input": {}},
        }


# ============================================================
# 流式会话（边说边出字）
# ============================================================


class MockStreamSession:
    """Mock 流式会话：录音期间无中间结果，结束后返回固定文本。"""

    def __init__(self, text: str) -> None:
        self._text = text

    async def start(self) -> None:
        return None

    async def send_audio(self, chunk: bytes) -> None:
        return None

    def partial_text(self) -> str:
        return ""

    async def finish(self) -> str:
        return self._text

    async def close(self) -> None:
        return None


class BailianStreamSession:
    """百炼实时流式会话（默认使用 qwen-audio-3.1-asr-flash-streaming）。

    与 ``transcribe`` 的 6 步协议一致，区别是音频由调用方分片持续推进，
    服务端在识别过程中持续返回 result-generated（含中间结果，sentence_end=false），
    这里按句子累积为「当前全文」，供上层轮询 ``partial_text()`` 做实时上屏；
    ``finish()`` 发送 finish-task 并等待 task-finished，返回最终文本。
    """

    def __init__(
        self,
        provider: BailianASRProvider,
        *,
        audio_format: str = "pcm",
        sample_rate: int = 16000,
    ) -> None:
        self._provider = provider
        self._audio_format = audio_format
        self._sample_rate = sample_rate
        self._task_id = _gen_task_id()
        self._ws: websockets.ClientConnection | None = None
        self._reader_task: asyncio.Task | None = None
        self._started = asyncio.Event()
        self._finished = asyncio.Event()
        # 已完结句子的文本 + 当前句子的中间文本
        self._final_text = ""
        self._current_sentence_id: int | None = None
        self._current_text = ""
        self._pending: list[bytes] = []
        self._error: str | None = None
        self._closed = False

    async def start(self) -> None:
        try:
            self._ws = await websockets.connect(
                self._provider._ws_url,
                additional_headers={
                    "Authorization": f"Bearer {self._provider._api_key}"
                },
                max_size=32 * 1024 * 1024,
                open_timeout=self._provider._timeout,
                close_timeout=self._provider._timeout,
                # 同上：直连百炼，绕过系统代理自动探测（见 transcribe 注释）
                proxy=None,
            )
        except websockets.InvalidStatusCode as exc:
            if exc.status_code in (401, 403):
                raise ASRError("语音识别凭证失效，请联系管理员") from exc
            logger.warning("[BailianASR] stream_handshake status=%s", exc.status_code)
            raise ASRError("语音识别服务暂不可用") from exc
        except websockets.WebSocketException as exc:
            raise ASRError("语音识别服务暂不可用") from exc

        try:
            await self._ws.send(
                json.dumps(
                    self._provider._build_run_task(
                        self._task_id,
                        self._audio_format,
                        self._sample_rate,
                        model=self._provider._stream_model,
                    )
                )
            )
        except websockets.WebSocketException as exc:
            raise ASRError("语音识别连接中断，请重试") from exc
        self._reader_task = asyncio.create_task(self._read_loop())
        try:
            await asyncio.wait_for(self._started.wait(), timeout=self._provider._timeout)
        except TimeoutError as exc:
            raise ASRError("语音识别启动超时，请重试") from exc
        if self._error:
            raise ASRError(self._error)

    async def send_audio(self, chunk: bytes) -> None:
        if not chunk or self._closed:
            return
        # task-started 之前先缓存，避免服务端丢弃提前到达的音频
        if not self._started.is_set():
            self._pending.append(chunk)
            return
        if self._ws is not None:
            await self._ws.send(chunk)

    def partial_text(self) -> str:
        return f"{self._final_text}{self._current_text}".strip()

    async def finish(self) -> str:
        if self._closed or self._ws is None:
            raise ASRError("语音识别连接已关闭，请重试")
        try:
            await self._ws.send(
                json.dumps(self._provider._build_finish_task(self._task_id))
            )
            await asyncio.wait_for(
                self._finished.wait(), timeout=self._provider._timeout
            )
        except TimeoutError as exc:
            raise ASRError("语音识别超时，请重试") from exc
        except websockets.WebSocketException as exc:
            raise ASRError("语音识别连接中断，请重试") from exc
        except Exception as exc:  # noqa: BLE001 - 兜底转可读错误，避免上层悬挂
            logger.warning("[BailianASR] stream_finish_error %s", exc)
            raise ASRError("语音识别失败，请重试") from exc

        if self._error:
            raise ASRError(self._error)
        text = self.partial_text()
        if not text:
            raise ASRError("未识别到有效语音，请重试")
        return text

    async def close(self) -> None:
        self._closed = True
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):
                pass
            self._reader_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响主流程
                pass
            self._ws = None

    async def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                if isinstance(raw, bytes):
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                event = msg.get("header", {}).get("event", "")

                if event == "task-started":
                    self._started.set()
                    ws = self._ws
                    for chunk in self._pending:
                        await ws.send(chunk)
                    self._pending.clear()

                elif event == "result-generated":
                    sentence = (
                        msg.get("payload", {}).get("output", {}).get("sentence", {})
                    )
                    if isinstance(sentence, dict):
                        self._handle_sentence(sentence)

                elif event == "task-finished":
                    self._finished.set()
                    return

                elif event == "task-failed":
                    err = msg.get("header", {}).get("error_message") or "未知错误"
                    logger.warning("[BailianASR] stream_task_failed msg=%s", raw[:300])
                    self._error = f"语音识别失败：{err}"
                    # 任务在 task-started 之前就失败时，必须唤醒 start() 的等待，
                    # 否则调用方会一直挂起到超时。
                    self._started.set()
                    self._finished.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一转可读错误
            logger.warning("[BailianASR] stream_read_error %s", exc)
            self._error = "语音识别连接中断，请重试"
            self._started.set()
            self._finished.set()

    def _handle_sentence(self, sentence: dict) -> None:
        """按句子累积识别结果。

        服务端会持续下发：句子开始 / 中间结果（sentence_end=false）/
        句子最终结果（sentence_end=true）/ 心跳（heartbeat=true）。
        中间结果是「当前句子的累积文本」，按 sentence_id 归并，
        句子结束后并入全文，避免跨句重复拼接。
        """
        if sentence.get("heartbeat"):
            return
        text = sentence.get("text")
        if not isinstance(text, str):
            return
        text = text.strip()
        sentence_id = sentence.get("sentence_id")

        if sentence.get("sentence_end"):
            if text:
                self._final_text = f"{self._final_text}{text}"
            self._current_sentence_id = None
            self._current_text = ""
            return

        # 中间结果是「当前句子的累积文本」，服务端可能整句回改（如纠错），
        # 因此同句内直接覆盖，不能按增量追加，否则会出现重复拼接。
        if sentence_id != self._current_sentence_id:
            self._current_sentence_id = sentence_id
        self._current_text = text


# ============================================================
# Provider 工厂
# ============================================================


def get_asr_provider() -> ASRProvider:
    settings = get_settings()

    if settings.ASR_PROVIDER == "bailian":
        if not settings.BAILIAN_ASR_API_KEY or not settings.BAILIAN_ASR_WS_URL:
            raise ASRError(
                "语音识别未配置（ASR_PROVIDER=bailian 需 BAILIAN_ASR_API_KEY + BAILIAN_ASR_WS_URL）"
            )
        return BailianASRProvider(
            api_key=settings.BAILIAN_ASR_API_KEY,
            ws_url=settings.BAILIAN_ASR_WS_URL,
            model=settings.BAILIAN_ASR_MODEL,
            stream_model=settings.BAILIAN_ASR_STREAM_MODEL,
            vocabulary_id=settings.BAILIAN_ASR_VOCABULARY_ID,
            timeout_seconds=settings.BAILIAN_ASR_TIMEOUT_SECONDS,
        )

    # 默认 mock
    return MockASRProvider()

__all__ = [
    "ASRError",
    "ASRProvider",
    "ASRValidationError",
    "BailianASRProvider",
    "MockASRProvider",
    "get_asr_provider",
]
