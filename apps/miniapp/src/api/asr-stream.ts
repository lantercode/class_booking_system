/**
 * 小程序实时语音识别（WebSocket）客户端。
 *
 * 后端契约：WS /api/v1/asr/stream?token=<access_token>
 *   - 客户端发送二进制帧：PCM 16kHz / 单声道 / 16bit
 *   - 客户端发送文本 "finish" 结束录音，或 "cancel" 放弃
 *   - 服务端回 {"type":"partial","text":...} / {"type":"final","text":...} /
 *     {"type":"error","message":...}
 *
 * 说明：与 notify.ts 一样，这里只做长连接协议适配，不构成新的 HTTP 请求层。
 */
import { BASE_URL } from "./index";

export interface AsrStreamHandlers {
  onOpen?: () => void;
  onPartial?: (text: string) => void;
  onFinal?: (text: string) => void;
  onError?: (message: string) => void;
}

export interface AsrStreamController {
  sendChunk: (chunk: ArrayBuffer) => void;
  finish: () => void;
  cancel: () => void;
}

const TOKEN_STORAGE_KEY = "token";
/** 结束录音后等待最终结果的兜底超时；超时按失败处理，避免界面卡在「识别中」 */
const FINISH_TIMEOUT_MS = 20_000;

/** http(s) → ws(s) */
function toSocketBase(httpBase: string): string {
  const base = httpBase.replace(/\/+$/, "");
  if (base.startsWith("https://")) return `wss://${base.slice("https://".length)}`;
  if (base.startsWith("http://")) return `ws://${base.slice("http://".length)}`;
  return base;
}

/** 打开实时识别连接；token 缺失时立即回调错误 */
export function openAsrStream(handlers: AsrStreamHandlers): AsrStreamController {
  const token = String(uni.getStorageSync(TOKEN_STORAGE_KEY) || "").trim();
  let closed = false;
  /** 是否已拿到最终结果或错误（保证 onError/onFinal 只触发一次） */
  let finalized = false;
  let finishTimer: ReturnType<typeof setTimeout> | null = null;
  let task: UniNamespace.SocketTask | null = null;

  const clearFinishTimer = () => {
    if (finishTimer !== null) {
      clearTimeout(finishTimer);
      finishTimer = null;
    }
  };

  /** 失败只上报一次；已结束时不再重复触发 */
  const fail = (message: string) => {
    if (finalized) return;
    finalized = true;
    clearFinishTimer();
    handlers.onError?.(message);
  };

  const safeSend = (data: string | ArrayBuffer) => {
    if (!task || closed) return;
    try {
      task.send({ data, fail: () => undefined });
    } catch (error) {
      console.warn("[asr-stream] 发送失败:", error);
    }
  };

  const controller: AsrStreamController = {
    sendChunk: (chunk) => safeSend(chunk),
    finish: () => {
      safeSend("finish");
      // 服务端未回 final/error 时兜底超时，避免永久「识别中」
      clearFinishTimer();
      finishTimer = setTimeout(() => {
        fail("语音识别超时，请重试");
        closed = true;
        try {
          task?.close({ code: 1000, reason: "finish timeout" });
        } catch (error) {
          console.warn("[asr-stream] 超时关闭失败:", error);
        }
        task = null;
      }, FINISH_TIMEOUT_MS);
    },
    cancel: () => {
      closed = true;
      // 主动取消：标记已结束，避免随后的 onClose 误报「中断」触发兜底识别
      finalized = true;
      clearFinishTimer();
      try {
        task?.close({ code: 1000, reason: "client cancel" });
      } catch (error) {
        console.warn("[asr-stream] 关闭失败:", error);
      }
      task = null;
    },
  };

  if (!token) {
    fail("登录状态已失效，请重新登录");
    return controller;
  }

  const url = `${toSocketBase(BASE_URL)}/asr/stream?token=${encodeURIComponent(token)}`;
  try {
    task = uni.connectSocket({
      url,
      complete: () => undefined,
    }) as UniNamespace.SocketTask;
  } catch (error) {
    console.error("[asr-stream] 连接创建失败:", error);
    fail("语音识别连接失败，请重试");
    return controller;
  }

  task.onOpen(() => {
    if (!closed) handlers.onOpen?.();
  });

  task.onMessage((res) => {
    if (closed || finalized || typeof res.data !== "string") return;
    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(res.data) as Record<string, unknown>;
    } catch {
      return;
    }
    const type = payload.type;
    if (type === "partial" && typeof payload.text === "string") {
      handlers.onPartial?.(payload.text);
    } else if (type === "final" && typeof payload.text === "string") {
      finalized = true;
      clearFinishTimer();
      handlers.onFinal?.(payload.text);
    } else if (type === "error") {
      fail(String(payload.message || "语音识别失败，请重试"));
    }
  });

  task.onError(() => {
    fail("语音识别连接失败，请重试");
  });

  task.onClose(() => {
    closed = true;
    clearFinishTimer();
    task = null;
    // 未拿到 final/error 就断开：必须上报失败，否则界面会卡在「识别中」
    if (!finalized) fail("语音识别中断，请重试");
  });

  return controller;
}
