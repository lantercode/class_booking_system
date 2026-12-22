"""ASR 路由：语音转文字。

- ``POST /asr/transcribe``：整段录音一次性识别；
- ``WS   /asr/stream``：小程序边录边传（PCM 分片），服务端回传实时文本。

鉴权：所有登录用户可用；WS 因小程序不便自定义头，JWT 走 query，
握手期完成认证 + 吊销校验，身份只取自信任 Token。
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)

from app.core.exceptions import AuthException
from app.core.response import success
from app.core.security import decode_token, is_token_blacklisted
from app.deps.auth import get_current_user, get_redis_client
from app.modules.asr.provider import (
    ASRError,
    ASRValidationError,
    BailianASRProvider,
    get_asr_provider,
)
from app.modules.asr.service import ASRService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/asr", tags=["语音识别"])

# 流式上限：PCM 16k/单声道/16bit ≈ 32KB/s，4MB ≈ 2 分钟
MAX_STREAM_BYTES = 4 * 1024 * 1024


@router.post(
    "/transcribe",
    response_model=dict,
    summary="语音转文字",
    description="上传一段录音（mp3/wav），返回识别文本。",
)
async def transcribe(
    file: UploadFile = File(..., description="音频文件 (multipart/form-data)"),
    current_user: dict = Depends(get_current_user),
) -> dict:
    audio = await file.read()
    service = ASRService(get_asr_provider())
    try:
        text = await service.transcribe(audio, file.filename)
    except ASRValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ASRError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return success(data={"text": text}, msg="识别成功")


@router.websocket("/stream")
async def asr_stream(
    websocket: WebSocket,
    token: str = Query(..., description="access_token"),
) -> None:
    """实时语音识别：客户端分片发送 PCM，服务端回传 partial / final。"""
    payload = decode_token(token, expected_type="access")
    if payload is None:
        await websocket.close(code=4401)
        return
    try:
        redis = await get_redis_client()
        if await is_token_blacklisted(token, redis):
            await websocket.close(code=4401)
            return
    except AuthException:
        await websocket.close(code=1011)
        return

    try:
        provider = get_asr_provider()
        if not isinstance(provider, BailianASRProvider):
            # mock 仅用于离线测试，流式需要真实 provider
            raise ASRError("当前语音识别未启用实时流式能力")
        session = provider.open_stream(audio_format="pcm", sample_rate=16000)
    except ASRError as exc:
        await websocket.accept()
        await websocket.send_json({"type": "error", "message": str(exc)})
        await websocket.close(code=1011)
        return

    await websocket.accept()
    try:
        await session.start()
    except ASRError as exc:
        await session.close()
        await websocket.send_json({"type": "error", "message": str(exc)})
        await websocket.close(code=1011)
        return

    done = asyncio.Event()
    last_text = {"value": ""}

    async def push_partials() -> None:
        while not done.is_set():
            await asyncio.sleep(0.15)
            text = session.partial_text()
            if text and text != last_text["value"]:
                last_text["value"] = text
                try:
                    await websocket.send_json({"type": "partial", "text": text})
                except Exception:  # noqa: BLE001 - 连接已断，直接退出
                    return

    pump_task = asyncio.create_task(push_partials())
    total_bytes = 0
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break

            chunk = message.get("bytes")
            if chunk is not None:
                total_bytes += len(chunk)
                if total_bytes > MAX_STREAM_BYTES:
                    done.set()
                    await websocket.send_json(
                        {"type": "error", "message": "录音过长，请分段识别"}
                    )
                    break
                await session.send_audio(chunk)
                continue

            action = message.get("text")
            if action == "finish":
                done.set()
                try:
                    text = await session.finish()
                    await websocket.send_json({"type": "final", "text": text})
                except ASRError as exc:
                    await websocket.send_json(
                        {"type": "error", "message": str(exc)}
                    )
                break
            if action == "cancel":
                break
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - 兜底，避免连接泄漏与客户端无限等待
        logger.exception("[asr] stream 异常 user=%s", payload.get("user_id"))
        try:
            await websocket.send_json(
                {"type": "error", "message": "语音识别中断，请重试"}
            )
        except Exception:  # noqa: BLE001 - 对端可能已断开
            pass
    finally:
        done.set()
        pump_task.cancel()
        await session.close()
