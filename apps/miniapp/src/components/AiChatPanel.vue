<template>
  <view class="ai-chat-panel" :class="`theme-${theme}`">
    <!-- 消息列表 -->
    <scroll-view
      class="chat-messages"
      scroll-y
      :scroll-into-view="scrollToView"
    >
      <!-- 欢迎区域（快捷问题常显：有聊天记录时也保留，作为可复用的提问入口） -->
      <view
        class="welcome-section"
      >
        <view class="welcome-badge">
          <AppIcon name="lightbulb" :size="30" :color="accentColor" />
          <text class="welcome-text">您可以问我</text>
        </view>

        <!-- 快捷问题：展示短标签，点击仍发送原始完整问题 -->
        <view class="quick-action-grid">
          <view
            v-for="(item, idx) in quickActions"
            :key="idx"
            class="quick-action-card"
            @tap="sendQuickMessage(item.text)"
          >
            <view class="card-icon-wrapper">
              <AppIcon :name="item.icon" :size="32" :color="accentColor" />
            </view>
            <text class="card-text">{{ quickActionLabel(item.text) }}</text>
            <view class="card-arrow">
              <AppIcon name="arrow-right" :size="24" :color="accentColor" />
            </view>
          </view>
        </view>
      </view>

      <view class="conversation-header">
        <text class="conversation-title">当前对话</text>
        <view
          v-if="showClear && messages.length > 0"
          class="clear-pill"
          :class="{ 'clear-disabled': isLoading }"
          @tap="clearHistory"
        >
          <AppIcon name="trash" :size="24" :color="clearColor" />
          <text class="clear-pill-text">清空会话</text>
        </view>
      </view>

      <!-- 消息列表 -->
      <view
        v-for="(msg, index) in messages"
        :id="'msg-' + index"
        :key="index"
        class="message-wrapper"
        :class="msg.role"
      >
        <view v-if="msg.role === 'assistant'" class="assistant-source">
          <view class="assistant-source-icon">
            <AppIcon name="ai-robot" :size="28" :color="accentColor" />
          </view>
          <text class="assistant-source-text">AI 助手</text>
        </view>
        <view class="message-bubble" :class="{ error: msg.isError }">
          <view class="message-text">
            <view
              v-for="(line, li) in messageLines(msg.content)"
              :key="li"
              class="message-line"
              :class="{ hang: line.startsWith('- ') || line.startsWith('• ') }"
            >{{ line || " " }}</view>
          </view>
          <!-- 写操作确认卡片：模型只发起拟执行，用户确认后才真正提交 -->
          <view v-if="msg.pendingAction && !msg.pendingHandled" class="pending-card">
            <text class="pending-title">{{ msg.pendingAction.label }}</text>
            <text class="pending-desc">{{ describePendingAction(msg.pendingAction) }}</text>
            <!-- T-MA-06：display.fields 展示更多可读字段（课程名、时间、老师等） -->
            <view
              v-if="pendingDisplayFields(msg.pendingAction).length"
              class="pending-fields"
            >
              <view
                v-for="field in pendingDisplayFields(msg.pendingAction)"
                :key="field.key"
                class="pending-field-row"
              >
                <text class="pending-field-label">{{ field.label }}</text>
                <text class="pending-field-value">{{ field.value }}</text>
              </view>
            </view>
            <view class="pending-actions">
              <view class="pending-btn pending-cancel" @tap="dismissPending(msg)">
                <text>取消</text>
              </view>
              <view
                class="pending-btn pending-confirm"
                :class="{ disabled: confirming }"
                @tap="confirmPendingAction(msg)"
              >
                <text>{{ confirming ? "提交中..." : "确认执行" }}</text>
              </view>
            </view>
          </view>
          <view
            v-if="msg.isError"
            class="retry-btn"
            :class="{ 'retry-disabled': isLoading }"
            @tap="retryLastMessage"
          >
            <text class="retry-text">重试</text>
          </view>
        </view>
      </view>

      <!-- 加载中 -->
      <view v-if="isLoading" class="message-wrapper assistant">
        <view class="assistant-source">
          <view class="assistant-source-icon">
            <AppIcon name="ai-robot" :size="28" :color="accentColor" />
          </view>
          <text class="assistant-source-text">AI 助手</text>
        </view>
        <view class="message-bubble loading">
          <view class="loading-dots">
            <view class="dot"></view>
            <view class="dot"></view>
            <view class="dot"></view>
          </view>
        </view>
      </view>
      <!-- 底部锚点：滚动到这里即停留在最新一条消息，而不是最新消息的顶部 -->
      <view id="chat-bottom" class="chat-bottom"></view>
    </scroll-view>

    <!-- 录音/转写浮层（参照微信：蒙层 + 转写文本卡 + 取消/编辑；配色随主题） -->
    <view
      v-if="recordOverlayVisible"
      class="record-mask"
      :class="{ editing: isEditingRecognized }"
    >
      <view class="record-card">
        <view v-if="isRecording && !displayText" class="wave">
          <view
            v-for="n in 5"
            :key="n"
            class="wave-bar"
            :style="{ animationDelay: (n - 1) * 0.12 + 's' }"
          ></view>
        </view>
        <!-- 编辑态：直接在文本区就地修改，不再回填底部输入框 -->
        <textarea
          v-if="isEditingRecognized"
          v-model="editingText"
          class="record-edit-input"
          :focus="isEditingRecognized"
          :maxlength="500"
          auto-height
          :adjust-position="true"
          :cursor-spacing="24"
        />
        <scroll-view
          v-else-if="displayText"
          class="record-text-scroll"
          scroll-y
        >
          <text class="record-text">{{ displayText }}</text>
        </scroll-view>
        <text v-else class="record-text">{{ recordOverlayText }}</text>
      </view>

      <text class="record-hint">{{ recordOverlayHint }}</text>

      <!-- 录音中：手指滑到「编辑」上松开进入编辑，直接松手则发送 -->
      <view
        v-if="isRecording"
        id="voice-edit-target"
        class="record-edit-target"
        :class="{ active: willEdit }"
      >
        <text class="record-edit-target-text">
          {{ willEdit ? "松开 进入编辑" : "滑到这里编辑" }}
        </text>
      </view>

      <view v-if="isEditingRecognized" class="record-actions">
        <view class="record-action" @tap="discardRecognized">
          <text class="record-action-text">取消</text>
        </view>
        <view class="record-action primary" @tap="sendEdited">
          <text class="record-action-text primary-text">发送</text>
        </view>
      </view>
      <view v-else-if="showRecognizedActions" class="record-actions">
        <view class="record-action" @tap="discardRecognized">
          <text class="record-action-text">取消</text>
        </view>
        <view class="record-action primary" @tap="editRecognized">
          <text class="record-action-text primary-text">编辑</text>
        </view>
      </view>
    </view>

    <!-- 输入区：恢复原布局（左侧气泡图标 + 输入框），右侧「语音」按钮切换 -->
    <view class="chat-input-area">
      <view class="input-wrapper">
        <!-- 左侧图标随模式切换：对话气泡 ↔ 语音；点击切换输入方式 -->
        <view
          class="input-icon"
          :class="{ 'input-icon-active': inputMode === 'voice' }"
          @tap="toggleInputMode"
        >
          <AppIcon
            :name="inputMode === 'text' ? 'message' : 'voice'"
            :size="36"
            color="#999"
          />
        </view>

        <!-- 手动输入 -->
        <input
          v-if="inputMode === 'text'"
          class="chat-input"
          v-model="inputText"
          placeholder="输入您的问题…"
          :maxlength="500"
          :adjust-position="true"
          :cursor-spacing="20"
          confirm-type="send"
          @confirm="sendMessage"
        />

        <!-- 语音模式：按住说话，松手发送；滑到「编辑」上松开则修改后再发送 -->
        <view
          v-else
          class="hold-talk-btn"
          :class="{
            active: isRecording,
            disabled: isTranscribing || isLoading,
          }"
          @touchstart.stop="onHoldStart"
          @touchmove.stop="onHoldMove"
          @touchend.stop="onHoldEnd"
          @touchcancel.stop="onHoldCancel"
        >
          <text class="hold-talk-text">
            {{
              isTranscribing
                ? "识别中…"
                : isRecording
                  ? willEdit
                    ? "松开 进入编辑"
                    : "松开 发送"
                  : "可按住 转文字"
            }}
          </text>
        </view>
      </view>

      <view
        class="send-btn"
        :class="{ 'send-btn-active': !!inputText.trim() }"
        @tap="sendMessage"
      >
        <AppIcon
          name="send"
          :size="36"
          :color="inputText.trim() ? '#fff' : '#999'"
        />
      </view>
    </view>
  </view>
</template>

<script setup lang="ts">
import { aiChatApi, asrApi, type PendingAction } from "@/api";
import { openAsrStream, type AsrStreamController } from "@/api/asr-stream";
import {
  computed,
  getCurrentInstance,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
} from "vue";
import AppIcon from "./AppIcon.vue";

interface Message {
  role: "user" | "assistant";
  content: string;
  timestamp: number;
  isError?: boolean;
  pendingAction?: PendingAction | null;
  pendingHandled?: boolean;
}

const props = withDefaults(
  defineProps<{
    sessionId?: string;
    /** violet: 教师端弹窗原配色；champagne: 学员端香槟金主题 */
    theme?: "violet" | "champagne";
    /** 是否显示"清空会话"入口（显示在消息区顶部，学员端整页使用；教师端弹窗默认关闭） */
    showClear?: boolean;
    /** 是否在挂载时恢复历史会话（教师端弹窗默认开启；学员端整页传 false，每次进入为空白新会话） */
    autoRestoreHistory?: boolean;
  }>(),
  {
    sessionId: "",
    theme: "violet",
    showClear: false,
    autoRestoreHistory: true,
  },
);

const emit = defineEmits<{
  (e: "message-sent", payload: {
    userMessage: string;
    aiResponse: string;
  }): void;
}>();

const accentColor = computed(() =>
  props.theme === "champagne" ? "#c9a66b" : "#667eea",
);

const clearColor = computed(() =>
  props.theme === "champagne" ? "#74675b" : "#667eea",
);

const messages = ref<Message[]>([]);
const inputText = ref("");
const isLoading = ref(false);
const confirming = ref(false);
const scrollToView = ref("");
const isRecording = ref(false);
const isTranscribing = ref(false);
/** 输入模式：text 文字键盘 / voice 按住说话（仿微信） */
const inputMode = ref<"text" | "voice">("text");
/** 手指是否滑到「编辑」目标上（松开则进入编辑，否则直接发送） */
const willEdit = ref(false);
/** 识别完成的文本（编辑态/预览态展示） */
const recognizedText = ref("");
/** 录音过程中的实时转写文本（边说边出字） */
const liveText = ref("");
/** 是否在浮层文本区就地编辑识别结果 */
const isEditingRecognized = ref(false);
/** 就地编辑中的草稿文本 */
const editingText = ref("");
let holdStartedAt = 0;
/** 本次录音是否被取消（取消则丢弃音频，不调用 ASR） */
let recordCancelled = false;
/** 识别结束后对文本的处理方式：松手直接发送 / 滑到编辑 */
let pendingRecognizeAction: "send" | "edit" = "send";
/** 「滑到这里编辑」目标的屏幕位置，用于拖拽命中判断 */
let editTargetRect: {
  top: number;
  bottom: number;
  left: number;
  right: number;
} | null = null;
const instance = getCurrentInstance();
let recorderManager: any = null;
/** 实时识别连接与音频分片缓冲 */
let asrStream: AsrStreamController | null = null;
let streamOpen = false;
let pendingFrames: ArrayBuffer[] = [];
/** 最近一次录音文件：流式失败时回退到整段识别 */
let lastTempFilePath = "";

/** 浮层显示条件：录音中 / 识别中 / 有实时或最终文本 */
const recordOverlayVisible = computed(
  () =>
    isRecording.value ||
    isTranscribing.value ||
    !!recognizedText.value ||
    !!liveText.value,
);

/** 浮层内优先展示的文本：最终结果 > 实时转写 */
const displayText = computed(() => recognizedText.value || liveText.value);

const recordOverlayText = computed(() => {
  if (isTranscribing.value) return "识别中…";
  return "正在聆听…";
});

const recordOverlayHint = computed(() => {
  if (isRecording.value)
    return liveText.value
      ? "正在转写… 松手发送"
      : "松手发送 · 滑到「编辑」可修改";
  if (isTranscribing.value) return "请稍候";
  if (isEditingRecognized.value) return "修改后点「发送」";
  return "点「编辑」可修改后再发送";
});

/** 识别结果已就绪，展示 取消 / 编辑 操作 */
const showRecognizedActions = computed(
  () => !!recognizedText.value && !isRecording.value && !isTranscribing.value,
);

// 快捷问题：优先使用后端 suggestions，展示短标签但始终发送原始文本
const latestSuggestions = ref<string[]>([]);

const QUICK_ACTION_LABELS: Record<string, string> = {
  我的会员卡有哪些: "我的会员卡",
  我还剩多少课时: "剩余课时",
  查看我的预约记录: "预约记录",
  帮我查一下有哪些课程: "查询课程",
};

const quickActionLabel = (text: string): string =>
  QUICK_ACTION_LABELS[text] || text;

/** 默认快捷问题（最终回退） */
const DEFAULT_QUICK_ACTIONS = [
  { text: "我的会员卡有哪些", icon: "card" as const },
  { text: "我还剩多少课时", icon: "wallet" as const },
  { text: "查看我的预约记录", icon: "clipboard" as const },
  { text: "帮我查一下有哪些课程", icon: "book" as const },
];

/** 对话已开始但无后端 suggestions 时的快捷问题（更偏后续追问） */
const FOLLOWUP_QUICK_ACTIONS = [
  { text: "我的会员卡有哪些", icon: "card" as const },
  { text: "我还剩多少课时", icon: "wallet" as const },
  { text: "查看我的预约记录", icon: "clipboard" as const },
  { text: "帮我查一下有哪些课程", icon: "book" as const },
];

const quickActions = computed(() => {
  // 1. 后端返回的 suggestions 优先
  if (latestSuggestions.value.length > 0) {
    return latestSuggestions.value.map((text) => ({
      text,
      icon: "message" as const,
    }));
  }
  // 2. 本地状态：对话已开始 → 偏追问的快捷问题
  if (messages.value.length > 0) {
    return FOLLOWUP_QUICK_ACTIONS;
  }
  // 3. 最终回退：默认 4 条
  return DEFAULT_QUICK_ACTIONS;
});

const buildSessionId = (): string => {
  if (props.sessionId) return props.sessionId;

  const userInfo = uni.getStorageSync("userInfo");
  const userId = userInfo?.id || userInfo?.user_id || "anon";
  return `session_${userId}`;
};

let currentSessionId = buildSessionId();

/** AI 返回的多行文本按行渲染：折行内容通过悬挂缩进与列表项文字起点对齐 */
const messageLines = (content: string): string[] => (content || "").split("\n");

/** 确认卡片上的可读说明（只展示业务参数，不展示令牌）。
 *  T-MA-06：优先使用后端提供的 display.summary，没有则回退到旧的 ID 拼接逻辑。 */
const describePendingAction = (action: PendingAction): string => {
  if (action.display?.summary) {
    return action.display.summary;
  }
  const payload = action.payload || {};
  if (action.action === "create_booking") {
    const card = payload.membership_card_id
      ? `，会员卡 ID ${payload.membership_card_id}`
      : "";
    return `排期 ID ${payload.schedule_id}${card}`;
  }
  if (action.action === "cancel_booking") {
    const reason = payload.reason ? `，原因：${payload.reason}` : "";
    return `预约 ID ${payload.booking_id}${reason}`;
  }
  return "";
};

/** display.fields 转为可渲染的键值对数组（保持后端给定顺序） */
const pendingDisplayFields = (
  action: PendingAction,
): { key: string; label: string; value: string }[] => {
  const fields = action.display?.fields;
  if (!fields) return [];
  return Object.entries(fields).map(([key, value]) => ({
    key,
    label: key,
    value: String(value ?? ""),
  }));
};

const confirmPendingAction = async (msg: Message) => {
  const pending = msg.pendingAction;
  if (!pending || msg.pendingHandled || confirming.value) return;

  confirming.value = true;
  try {
    const res = await aiChatApi.confirmAction(pending.token);
    msg.pendingHandled = true;
    messages.value.push({
      role: "assistant",
      content: res.data?.reply || "操作已完成",
      timestamp: Date.now(),
    });
  } catch (error: any) {
    // 令牌过期 / 重复提交等业务错误：直接展示后端可读文案
    messages.value.push({
      role: "assistant",
      content: error?.message || "操作失败，请稍后重试",
      timestamp: Date.now(),
      isError: true,
    });
  } finally {
    confirming.value = false;
    scrollToBottom();
  }
};

const dismissPending = (msg: Message) => {
  if (msg.pendingHandled) return;
  msg.pendingHandled = true;
  messages.value.push({
    role: "assistant",
    content: "已取消本次操作。",
    timestamp: Date.now(),
  });
};

const transcribeRecording = async (
  filePath: string,
  mode: "send" | "edit" = "edit",
) => {
  isTranscribing.value = true;
  try {
    const res = await asrApi.transcribe(filePath);
    if (res.code !== 0 && res.code !== 200) {
      throw new Error(res.msg || "语音识别失败");
    }
    const text = (res.data?.text || "").trim();
    if (text) {
      applyRecognizedResult(text, mode);
    } else {
      uni.showToast({ title: "未识别到语音，请重试", icon: "none" });
    }
  } catch (error: any) {
    console.error("语音识别失败:", error);
    uni.showToast({
      title: error?.message || "语音识别失败，请重试",
      icon: "none",
    });
  } finally {
    isTranscribing.value = false;
  }
};

/** 关闭实时连接并清空分片缓冲 */
const resetVoiceState = () => {
  asrStream?.cancel();
  asrStream = null;
  streamOpen = false;
  pendingFrames = [];
  liveText.value = "";
};

const setupRecorder = () => {
  recorderManager = uni.getRecorderManager();

  // PCM 分片：边录边把音频推给实时识别连接
  recorderManager.onFrameRecorded((res: any) => {
    const chunk = res?.frameBuffer as ArrayBuffer | undefined;
    if (!chunk) return;
    if (streamOpen && asrStream) {
      asrStream.sendChunk(chunk);
    } else if (pendingFrames.length < 400) {
      // 连接尚未建立完成，先缓存少量分片（约 400 帧 ≈ 50s）
      pendingFrames.push(chunk);
    }
  });

  recorderManager.onStop((res: any) => {
    isRecording.value = false;
    lastTempFilePath = res?.tempFilePath || "";
    if (recordCancelled) {
      recordCancelled = false;
      resetVoiceState();
      return;
    }
    if (!asrStream) return;
    // 录音结束：通知服务端收尾，等待最终文本
    isTranscribing.value = true;
    asrStream.finish();
  });

  recorderManager.onError((err: any) => {
    isRecording.value = false;
    willEdit.value = false;
    recordCancelled = false;
    resetVoiceState();
    console.error("录音失败:", err);
    uni.showToast({ title: "录音失败，请检查麦克风权限", icon: "none" });
  });
};

/** 语音 / 手动输入模式切换（录音、识别中、结果待确认时不允许切换） */
const toggleInputMode = () => {
  if (
    isRecording.value ||
    isTranscribing.value ||
    isLoading.value ||
    recognizedText.value
  ) {
    return;
  }
  inputMode.value = inputMode.value === "text" ? "voice" : "text";
  if (inputMode.value === "voice") uni.hideKeyboard();
};

/** 编辑识别结果：在浮层文本区就地进入编辑态 */
const editRecognized = () => {
  editingText.value = recognizedText.value;
  isEditingRecognized.value = true;
};

/** 丢弃识别结果并关闭浮层 */
const discardRecognized = () => {
  recognizedText.value = "";
  isEditingRecognized.value = false;
  editingText.value = "";
  uni.hideKeyboard();
};

/** 发送就地编辑后的文本 */
const sendEdited = () => {
  const text = editingText.value.trim();
  if (!text || isLoading.value) return;
  recognizedText.value = "";
  isEditingRecognized.value = false;
  editingText.value = "";
  uni.hideKeyboard();
  void sendMessage(text);
};

/** 按住开始录音：建立实时连接 + PCM 分片录音 */
const onHoldStart = (e: any) => {
  if (isLoading.value || isTranscribing.value || !recorderManager) return;
  if (isRecording.value) return;

  willEdit.value = false;
  pendingRecognizeAction = "send";
  recordCancelled = false;
  recognizedText.value = "";
  isEditingRecognized.value = false;
  editingText.value = "";
  liveText.value = "";
  pendingFrames = [];
  streamOpen = false;
  holdStartedAt = Date.now();

  asrStream = openAsrStream({
    onOpen: () => {
      streamOpen = true;
      for (const chunk of pendingFrames) asrStream?.sendChunk(chunk);
      pendingFrames = [];
    },
    onPartial: (text) => {
      liveText.value = text;
    },
    onFinal: (text) => {
      isTranscribing.value = false;
      liveText.value = "";
      const finalText = (text || "").trim();
      if (finalText) {
        applyRecognizedResult(finalText, pendingRecognizeAction);
      } else if (lastTempFilePath) {
        // 实时链路返回空：回退到整段识别，仍按松手时的意图处理
        transcribeRecording(lastTempFilePath, pendingRecognizeAction);
      } else {
        uni.showToast({ title: "未识别到语音，请重试", icon: "none" });
      }
      asrStream = null;
    },
    onError: (message) => {
      // 仅「录音已结束、等待结果」阶段才回退整段识别；
      // 录音中连接失败直接提示，避免误用上一次的录音文件。
      const fallback = isTranscribing.value ? lastTempFilePath : "";
      isTranscribing.value = false;
      resetVoiceState();
      if (fallback) {
        // 实时链路失败：回退到整段识别，保证功能可用
        transcribeRecording(fallback, pendingRecognizeAction);
      } else {
        uni.showToast({
          title: message || "语音识别失败，请重试",
          icon: "none",
        });
      }
    },
  });

  recorderManager.start({
    duration: 60000,
    sampleRate: 16000,
    numberOfChannels: 1,
    frameSize: 4,
    format: "PCM",
  });
  isRecording.value = true;
  // 目标刚渲染出来，稍后再测量其屏幕位置用于拖拽命中
  nextTick(() => setTimeout(measureEditTarget, 80));
};

/** 测量「滑到这里编辑」目标的位置（相对视口，与 touch 的 clientY 同一坐标系） */
const measureEditTarget = () => {
  editTargetRect = null;
  const query = uni.createSelectorQuery();
  if (instance?.proxy) query.in(instance.proxy as any);
  query
    .select("#voice-edit-target")
    .boundingClientRect((rect: any) => {
      if (rect) {
        editTargetRect = {
          top: rect.top,
          bottom: rect.bottom,
          left: rect.left,
          right: rect.right,
        };
      }
    })
    .exec();
};

/** 拖动时判断手指是否落在「编辑」目标上 */
const onHoldMove = (e: any) => {
  if (!isRecording.value) return;
  const touch = e?.touches?.[0];
  if (!touch) return;
  const x = Number(touch.clientX ?? touch.pageX ?? 0);
  const y = Number(touch.clientY ?? touch.pageY ?? 0);
  const rect = editTargetRect;
  willEdit.value =
    !!rect &&
    x >= rect.left &&
    x <= rect.right &&
    y >= rect.top &&
    y <= rect.bottom;
};

/** 松开：短按切回键盘；长按结束 —— 滑到编辑则编辑，否则直接发送 */
const onHoldEnd = () => {
  if (!isRecording.value) return;

  // 短按（<250ms）视为「点输入框」：不录语音，切回手动输入
  if (Date.now() - holdStartedAt < 250) {
    recordCancelled = true;
    willEdit.value = false;
    isRecording.value = false;
    recorderManager?.stop();
    resetVoiceState();
    inputMode.value = "text";
    return;
  }

  pendingRecognizeAction = willEdit.value ? "edit" : "send";
  willEdit.value = false;
  recordCancelled = false;
  isRecording.value = false;
  recorderManager?.stop();
};

/** 手势被系统打断：按取消处理 */
const onHoldCancel = () => {
  if (!isRecording.value) return;
  recordCancelled = true;
  willEdit.value = false;
  isRecording.value = false;
  recorderManager?.stop();
  resetVoiceState();
};

onMounted(() => {
  if (props.autoRestoreHistory) loadHistory();
  setupRecorder();
  uni.$on("login-success", handleLoginSuccess);
});

onBeforeUnmount(() => {
  if (isRecording.value) recorderManager?.stop();
  resetVoiceState();
  uni.$off("login-success", handleLoginSuccess);
});

const handleLoginSuccess = () => {
  currentSessionId = buildSessionId();
  messages.value = [];
};

const loadHistory = async () => {
  try {
    const res = await aiChatApi.getHistory(currentSessionId);
    if (res.code === 0 || res.code === 200) {
      messages.value = (res.data || []).map((msg) => ({
        role: msg.role,
        content: msg.content,
        timestamp: Date.now(),
      }));
      scrollToBottom();
    }
  } catch (error) {
    console.error("加载历史记录失败:", error);
  }
};

const doSend = async (text: string) => {
  messages.value.push({
    role: "user",
    content: text,
    timestamp: Date.now(),
  });

  isLoading.value = true;
  scrollToBottom();

  try {
    const res = await aiChatApi.chat(text, currentSessionId);

    if (res.code === 0 || res.code === 200) {
      const aiResponse =
        res.data?.response || res.msg || "抱歉，我暂时无法回答";

      // T-MA-08：保存后端返回的快捷问题，供 quickActions 动态渲染
      if (res.data?.suggestions && res.data.suggestions.length) {
        latestSuggestions.value = res.data.suggestions;
      }

      messages.value.push({
        role: "assistant",
        content: aiResponse,
        timestamp: Date.now(),
        pendingAction: res.data?.pending_action || null,
      });

      emit("message-sent", { userMessage: text, aiResponse });
    } else {
      messages.value.push({
        role: "assistant",
        content: res.msg || "请求失败，请稍后重试",
        timestamp: Date.now(),
        isError: true,
      });
    }
  } catch (error: any) {
    console.error("AI 对话失败:", error);
    messages.value.push({
      role: "assistant",
      content: "网络错误，请检查连接后重试",
      timestamp: Date.now(),
      isError: true,
    });
  } finally {
    isLoading.value = false;
    scrollToBottom();
  }
};

const sendMessage = (evt?: unknown) => {
  // 支持 confirm 事件对象与直接字符串调用
  const raw = typeof evt === "string" ? evt : inputText.value;
  const text = raw.trim();
  if (!text || isLoading.value) return;

  inputText.value = "";
  void doSend(text);
};

/**
 * 处理识别完成文本：
 * - edit：进入浮层就地编辑；
 * - send：直接作为消息发送（AI 正忙时退回预览，避免文本丢失）。
 */
const applyRecognizedResult = (text: string, mode: "send" | "edit") => {
  if (mode === "edit") {
    recognizedText.value = text;
    editingText.value = text;
    isEditingRecognized.value = true;
    return;
  }
  if (isLoading.value) {
    recognizedText.value = text;
    return;
  }
  recognizedText.value = "";
  liveText.value = "";
  void sendMessage(text);
};

const retryLastMessage = () => {
  if (isLoading.value) return;

  // 移除末尾的错误消息，重发最后一条用户消息
  for (let i = messages.value.length - 1; i >= 0; i--) {
    const msg = messages.value[i];
    if (msg.role === "assistant" && !msg.isError) return;
    if (msg.role === "user") {
      const text = msg.content;
      messages.value = messages.value.slice(0, i);
      void doSend(text);
      return;
    }
  }
};

const sendQuickMessage = (text: string) => {
  if (isLoading.value) return;
  sendMessage(text);
};

const clearHistory = async () => {
  uni.showModal({
    title: "提示",
    content: "确定要清空聊天记录吗？",
    success: async (res) => {
      if (res.confirm) {
        try {
          await aiChatApi.clearHistory(currentSessionId);
          messages.value = [];
          // T-MA-08：清空历史同时清掉会话保留与动态快捷问题
          latestSuggestions.value = [];
          uni.removeStorageSync("ai_last_session_id");
          uni.showToast({ title: "已清空", icon: "success" });
        } catch (error) {
          uni.showToast({ title: "清空失败", icon: "none" });
        }
      }
    },
  });
};

const scrollToBottom = () => {
  nextTick(() => {
    // 先清空再设值，确保 scroll-into-view 每次都能触发，滚到列表底部
    scrollToView.value = "";
    setTimeout(() => {
      scrollToView.value = "chat-bottom";
    }, 60);
  });
};

defineExpose({
  clearHistory,
  sendMessage,
  loadHistory,
});
</script>

<style lang="scss" scoped>
.ai-chat-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;

  // 主题变量：violet（教师端弹窗原配色，默认）
  --ai-grad: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
  --ai-accent: #667eea;
  --ai-accent-soft: rgba(102, 126, 234, 0.08);
  --ai-accent-bg: #f0f0ff;
  --ai-shadow-color: rgba(102, 126, 234, 0.4);
  --ai-msgs-bg: #f8f9fc;
  --ai-messages-padding-x: 24rpx;
  --ai-text: #333333;
  --ai-badge-text: #333333;
  --ai-q-border: #e8e8f5;
  --ai-q-text: #555555;
  --ai-clear-border: #d8dcf5;
  --ai-input-bg: #f8f9fc;
  --ai-input-border: transparent;
  --ai-user-bg: var(--ai-grad);
  --ai-user-radius: 20rpx 4rpx 20rpx 20rpx;
  --ai-reply-border: transparent;
  --ai-reply-radius: 4rpx 20rpx 20rpx 20rpx;
  --ai-send-empty: #e8e8e8;

  // 主题变量：champagne（学员端香槟金）
  &.theme-champagne {
    --ai-grad: linear-gradient(135deg, #c9a66b 0%, #d4b896 100%);
    --ai-accent: #c9a66b;
    --ai-accent-soft: rgba(201, 166, 107, 0.14);
    --ai-accent-bg: rgba(201, 166, 107, 0.16);
    --ai-shadow-color: rgba(201, 166, 107, 0.4);
    --ai-msgs-bg: #f9f6f1;
    --ai-messages-padding-x: 40rpx;
    --ai-text: #30261f;
    --ai-badge-text: #30261f;
    --ai-q-border: #e9dfd1;
    --ai-q-text: #74675b;
    --ai-clear-border: #e9dfd1;
    --ai-input-bg: #f9f5ef;
    --ai-input-border: #e9dfd1;
    --ai-user-bg: #62442e;
    --ai-user-radius: 30rpx 10rpx 30rpx 30rpx;
    --ai-reply-border: #e9dfd1;
    --ai-reply-radius: 24rpx;
    --ai-send-empty: #eee8e0;
  }
}

.ai-chat-panel.theme-champagne .chat-messages .welcome-section .welcome-badge {
  background: transparent;
  padding: 0;
  margin: 0 0 20rpx;
  border-radius: 0;

  .welcome-text {
    font-size: 30rpx;
    font-weight: 700;
  }
}

.chat-messages {
  flex: 1;
  min-height: 0;
  padding: 24rpx var(--ai-messages-padding-x) 12rpx;
  background: var(--ai-msgs-bg);
  box-sizing: border-box;

  .chat-bottom {
    height: 1px;
  }

  .welcome-section {
    padding: 20rpx 0;

    .welcome-badge {
      display: inline-flex;
      align-items: center;
      gap: 12rpx;
      background: var(--ai-accent-soft);
      padding: 16rpx 28rpx;
      border-radius: 40rpx;
      margin: 0 auto 32rpx;
      width: fit-content;

      .welcome-text {
        font-size: 28rpx;
        font-weight: 600;
        color: var(--ai-badge-text);
      }
    }
  }

  .conversation-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-top: 32rpx;
    padding: 24rpx 0 20rpx;
    border-top: 1rpx solid var(--ai-q-border);

    .conversation-title {
      font-size: 28rpx;
      font-weight: 600;
      color: var(--ai-text);
    }

    .clear-pill {
      display: inline-flex;
      align-items: center;
      gap: 8rpx;
      padding: 8rpx 0 8rpx 16rpx;
      background: transparent;

      &:active {
        opacity: 0.7;
      }

      &.clear-disabled {
        opacity: 0.5;
      }

      .clear-pill-text {
        font-size: 24rpx;
        color: var(--ai-q-text);
      }
    }
  }

  .quick-action-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16rpx;

    .quick-action-card {
      display: flex;
      align-items: center;
      gap: 12rpx;
      min-width: 0;
      background: #fff;
      border: 1rpx solid var(--ai-q-border);
      padding: 20rpx;
      border-radius: 20rpx;
      box-sizing: border-box;

      &:active {
        transform: scale(0.98);
        opacity: 0.85;
      }

      .card-icon-wrapper {
        width: 52rpx;
        height: 52rpx;
        border-radius: 16rpx;
        background: var(--ai-accent-bg);
        display: flex;
        align-items: center;
        justify-content: center;
        flex-shrink: 0;
      }

      .card-text {
        display: block;
        flex: 1;
        min-width: 0;
        overflow: hidden;
        white-space: nowrap;
        text-overflow: ellipsis;
        font-size: 26rpx;
        color: var(--ai-q-text);
      }

      .card-arrow {
        display: flex;
        align-items: center;
        flex-shrink: 0;
      }
    }
  }

  .message-wrapper {
    margin-bottom: 24rpx;
    display: flex;
    align-items: flex-start;
    gap: 16rpx;

    &.user {
      justify-content: flex-end;

      .message-bubble {
        background: var(--ai-user-bg);
        border-radius: var(--ai-user-radius);

        .message-text {
          color: #fff;
        }
      }
    }

    &.assistant {
      flex-direction: column;
      align-items: stretch;
      gap: 12rpx;

      .assistant-source {
        display: flex;
        align-items: center;
        gap: 10rpx;
        flex-shrink: 0;

        .assistant-source-icon {
          width: 44rpx;
          height: 44rpx;
          border-radius: 14rpx;
          background: var(--ai-accent-bg);
          display: flex;
          align-items: center;
          justify-content: center;
        }

        .assistant-source-text {
          font-size: 24rpx;
          line-height: 32rpx;
          color: var(--ai-q-text);
        }
      }

      .message-bubble {
        width: 100%;
        max-width: 100%;
        background: #fff;
        border: 1rpx solid var(--ai-reply-border);
        border-radius: var(--ai-reply-radius);
        box-shadow: 0 2rpx 8rpx rgba(0, 0, 0, 0.05);
        box-sizing: border-box;
      }
    }
  }

  .message-bubble {
    max-width: 75%;
    padding: 20rpx 28rpx;

    .message-text {
      font-size: 28rpx;
      line-height: 1.6;
      word-break: break-all;
      color: var(--ai-text);

      .message-line {
        white-space: pre-wrap;

        // "- "/"• " 开头的列表行：折行内容对齐到文字起点（悬挂缩进），而非顶格
        &.hang {
          padding-left: 1em;
          text-indent: -1em;
        }
      }
    }

    .pending-card {
      margin-top: 16rpx;
      padding: 20rpx;
      background: var(--ai-accent-soft);
      border: 1rpx solid var(--ai-q-border);
      border-radius: 16rpx;
      display: flex;
      flex-direction: column;
      gap: 10rpx;

      .pending-title {
        font-size: 28rpx;
        font-weight: 600;
        color: var(--ai-text);
      }

      .pending-desc {
        font-size: 24rpx;
        color: var(--ai-q-text);
      }

      .pending-actions {
        display: flex;
        justify-content: flex-end;
        gap: 16rpx;
        margin-top: 8rpx;
      }

      .pending-btn {
        padding: 10rpx 32rpx;
        border-radius: 28rpx;
        font-size: 26rpx;

        &:active {
          opacity: 0.8;
        }

        &.pending-cancel {
          color: var(--ai-q-text);
          border: 1rpx solid var(--ai-clear-border);
        }

        &.pending-confirm {
          color: #fff;
          background: var(--ai-accent);

          &.disabled {
            opacity: 0.5;
          }
        }
      }

      // T-MA-06：display.fields 可读字段列表
      .pending-fields {
        display: flex;
        flex-direction: column;
        gap: 6rpx;
        margin-top: 4rpx;

        .pending-field-row {
          display: flex;
          align-items: baseline;
          gap: 12rpx;
          font-size: 24rpx;

          .pending-field-label {
            color: var(--ai-q-text);
            flex-shrink: 0;
          }

          .pending-field-value {
            color: var(--ai-text);
            font-weight: 500;
            word-break: break-all;
          }
        }
      }
    }

    &.error {
      background: rgba(255, 71, 87, 0.08);
      border: 1rpx solid rgba(255, 71, 87, 0.25);

      .message-text {
        color: #d63031;
      }
      .retry-btn {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        margin-top: 14rpx;
        padding: 8rpx 28rpx;
        background: #ff4757;
        border-radius: 24rpx;

        &:active {
          opacity: 0.8;
        }

        &.retry-disabled {
          opacity: 0.5;
        }

        .retry-text {
          font-size: 24rpx;
          color: #fff;
          font-weight: 500;
        }
      }
    }

    .loading-dots {
      display: flex;
      align-items: center;
      gap: 12rpx;
      padding: 8rpx 0;

      .dot {
        width: 12rpx;
        height: 12rpx;
        border-radius: 50%;
        background: var(--ai-accent);
        animation: dot-bounce 1.4s ease-in-out infinite;

        &:nth-child(1) {
          animation-delay: 0s;
        }

        &:nth-child(2) {
          animation-delay: 0.2s;
        }

        &:nth-child(3) {
          animation-delay: 0.4s;
        }
      }
    }
  }
}

@keyframes dot-bounce {
  0%,
  80%,
  100% {
    transform: scale(0.6);
    opacity: 0.4;
  }
  40% {
    transform: scale(1);
    opacity: 1;
  }
}

.chat-input-area {
  flex-shrink: 0;
  padding: 20rpx 24rpx;
  background: white;
  border-top: 1rpx solid #f0f0f0;
  display: flex;
  align-items: center;
  gap: 16rpx;
  box-sizing: border-box;
  // 高于录音蒙层：按住手势始终落在输入栏上，蒙层不拦截 touchend
  position: relative;
  z-index: 2;

  // 输入框：保持原样，气泡图标可点击切换输入模式
  .input-wrapper {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    background: var(--ai-input-bg);
    border: 1rpx solid var(--ai-input-border);
    border-radius: 36rpx;
    padding: 0 24rpx;
    gap: 12rpx;
    box-sizing: border-box;

    .input-icon {
      flex-shrink: 0;
      display: flex;
      align-items: center;
      padding: 8rpx;
      border-radius: 50%;
      transition: background 0.2s ease;

      // 语音模式激活态：图标底衬主题色
      &.input-icon-active {
        background: var(--ai-accent-soft);
      }
    }
  }

  // 语音模式：占满输入框内部（无独立边框，保持原胶囊外观）
  .hold-talk-btn {
    flex: 1;
    min-width: 0;
    height: 72rpx;
    display: flex;
    align-items: center;
    justify-content: center;
    user-select: none;

    .hold-talk-text {
      font-size: 28rpx;
      color: var(--ai-q-text);
      font-weight: 500;
    }

    &.active .hold-talk-text {
      color: var(--ai-accent);
    }

    &.disabled {
      opacity: 0.5;
    }
  }

  // 关键修复：小程序原生 textarea 有固有宽度（约 300px），不受 flex 收缩约束，
  // 导致右侧发送按钮被推出屏幕边缘裁切一半。
  .chat-input {
    flex: 1;
    width: 100%;
    min-width: 0;
    height: 72rpx;
    min-height: 72rpx;
    max-height: 72rpx;
    background: transparent;
    font-size: 28rpx;
    line-height: 72rpx;
    padding: 0;
    box-sizing: border-box;
  }

  .send-btn {
    width: 72rpx;
    height: 72rpx;
    border-radius: 50%;
    background: var(--ai-send-empty);
    display: flex;
    align-items: center;
    justify-content: center;
    transition: all 0.3s ease;
    flex-shrink: 0;

    &-active {
      background: var(--ai-grad);
      box-shadow: 0 4rpx 16rpx var(--ai-shadow-color);
    }
  }
}

// ===== 录音/转写浮层（参照微信，配色随小程序主题） =====
.record-mask {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  // 低于输入栏：按住手势始终落在输入栏按钮上，蒙层不截断 touchend；
  // 识别结果出来后，浮层内的取消/编辑按钮可正常点击。
  z-index: 1;
  background: rgba(0, 0, 0, 0.55);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;

  // 就地编辑时整体上移，避免键盘弹出遮挡文本与「取消 / 发送」
  &.editing {
    justify-content: flex-start;
    padding-top: 16vh;
  }

  .record-card {
    min-width: 340rpx;
    max-width: 76%;
    padding: 36rpx 40rpx;
    border-radius: 24rpx;
    background: var(--ai-input-bg);
    border: 1rpx solid var(--ai-q-border);
    box-shadow: 0 12rpx 48rpx rgba(0, 0, 0, 0.18);
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 20rpx;
    box-sizing: border-box;

    .record-text-scroll {
      max-height: 36vh;
      width: 100%;
    }

    .record-text {
      font-size: 32rpx;
      line-height: 1.6;
      color: var(--ai-text);
      font-weight: 500;
      word-break: break-all;
      white-space: pre-wrap;
    }

    // 就地编辑输入框：继承文本样式，去掉原生边框与背景
    .record-edit-input {
      width: 100%;
      min-height: 96rpx;
      max-height: 30vh;
      padding: 0;
      font-size: 32rpx;
      line-height: 1.6;
      font-weight: 500;
      color: var(--ai-text);
      text-align: left;
      background: transparent;
      box-sizing: border-box;
    }

    // 录音中律动的音波条
    .wave {
      display: flex;
      align-items: flex-end;
      gap: 8rpx;
      height: 44rpx;

      .wave-bar {
        width: 8rpx;
        height: 40%;
        border-radius: 4rpx;
        background: var(--ai-accent);
        animation: record-wave 0.9s ease-in-out infinite;
      }
    }
  }

  .record-hint {
    margin-top: 32rpx;
    font-size: 26rpx;
    color: rgba(255, 255, 255, 0.85);
  }

  // 录音中出现的「滑到这里编辑」目标：手指拖到其上松开即进入编辑
  .record-edit-target {
    position: absolute;
    left: 50%;
    // 高于底部输入区（页面为 TabBar 预留 160rpx + 输入区约 112rpx）
    bottom: 320rpx;
    transform: translateX(-50%);
    min-width: 300rpx;
    padding: 20rpx 48rpx;
    border-radius: 999rpx;
    background: rgba(255, 255, 255, 0.16);
    border: 1rpx solid rgba(255, 255, 255, 0.5);
    display: flex;
    align-items: center;
    justify-content: center;
    transition: all 0.15s ease;

    &.active {
      background: var(--ai-grad);
      border-color: transparent;
      box-shadow: 0 6rpx 24rpx var(--ai-shadow-color);
    }

    .record-edit-target-text {
      font-size: 28rpx;
      font-weight: 600;
      color: #fff;
    }
  }

  // 识别结果操作：紧跟识别文本下方，与结果保持视觉关联，避免贴底被 TabBar 遮挡
  .record-actions {
    margin-top: 40rpx;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 28rpx;

    .record-action {
      min-width: 200rpx;
      padding: 20rpx 64rpx;
      border-radius: 999rpx;
      box-sizing: border-box;
      background: rgba(255, 255, 255, 0.92);
      display: flex;
      align-items: center;
      justify-content: center;

      &:active {
        opacity: 0.85;
      }

      &.primary {
        background: var(--ai-grad);
        box-shadow: 0 6rpx 20rpx var(--ai-shadow-color);
      }

      .record-action-text {
        font-size: 28rpx;
        font-weight: 600;
        color: var(--ai-q-text);

        &.primary-text {
          color: #fff;
        }
      }
    }
  }
}

@keyframes record-wave {
  0%,
  100% {
    height: 30%;
    opacity: 0.6;
  }
  50% {
    height: 100%;
    opacity: 1;
  }
}
</style>
