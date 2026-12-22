import type { PaginatedData } from "@/utils/helpers";
import { resolveTenantSlug } from "@/config/tenant";

/** 后端 API 根地址（含 /api/v1 前缀）；notify 客户端复用它推导 WebSocket 地址 */
export const BASE_URL =
  import.meta.env.VITE_API_BASE_URL || "https://api.seplume.com/api/v1";

console.log("API Base URL:", BASE_URL);

let isHandling401 = false;
let hasLoggedOut = false;

function buildQuery(params?: Record<string, any>): string {
  if (!params) return "";
  const parts = Object.entries(params)
    .filter(([_, v]) => v !== undefined && v !== null && v !== "")
    .map(
      ([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`,
    );
  return parts.length > 0 ? "?" + parts.join("&") : "";
}

interface ApiResponse<T = any> {
  code: number;
  data: T;
  msg: string;
}

/**
 * 构造可携带 HTTP 状态码的错误对象（F6.11）。
 * 仅增量附加 statusCode 属性，不改变 reject 类型与其他方法行为：
 * 页面可据此区分 403（无权查看）/ 404（不存在）等分支展示不同文案。
 */
function createRequestError(
  message: string,
  statusCode?: number,
): Error & { statusCode?: number } {
  const error = new Error(message) as Error & { statusCode?: number };
  if (statusCode !== undefined) {
    error.statusCode = statusCode;
  }
  return error;
}

/**
 * miniapp 实际使用的 HTTP 动词。
 * 后端契约含 PATCH（users / courses / schedules / teachers 更新接口），
 * 而 @dcloudio/types 的 RequestOptions.method 内联联合
 * （'OPTIONS'|'GET'|'HEAD'|'POST'|'PUT'|'DELETE'|'TRACE'|'CONNECT'）漏声明 PATCH；
 * uni.request 在微信运行时透传 method 字符串，PATCH 可用（上述更新接口既有调用已依赖此行为），
 * 故在 uni.request 调用边界做一次局部断言（见 request 实现），不改变任何运行时行为。
 */
type HttpMethod = "GET" | "POST" | "PATCH" | "PUT" | "DELETE";

/** 与 @dcloudio/types RequestOptions.method 联合保持一致，仅用于局部断言 */
type UniCompatibleRequestMethod =
  | "OPTIONS"
  | "GET"
  | "HEAD"
  | "POST"
  | "PUT"
  | "DELETE"
  | "TRACE"
  | "CONNECT";

/** 租户配置 GET /tenant/settings（后端 TenantService.get_settings） */
export interface TenantSettings {
  booking_cancel_minutes: number;
  booking_advance_days: number;
  regular_min_students: number;
  regular_cancel_minutes: number;
}

/** 租户信息 GET /tenant/info（后端 TenantService.get_tenant_info） */
export interface TenantInfo {
  id: number;
  name: string;
  slug: string;
  logo_url: string | null;
  contact_phone: string | null;
  contact_email: string | null;
}

/** AI 历史消息项 GET /ai/history（会话中角色仅 user / assistant） */
export interface AiChatMessage {
  role: "user" | "assistant";
  content: string;
  timestamp?: string;
}

/** AI 对话响应 data POST /ai/chat */

/** 写操作确认卡片的纯展示信息（不进 token，仅用于前端可读渲染） */
export interface PendingActionDisplay {
  summary?: string;
  fields?: Record<string, string>;
}

export interface PendingAction {
  token: string;
  action: string;
  label: string;
  payload: Record<string, unknown>;
  display?: PendingActionDisplay;
}

/** AI 结构化内容块（T-MA-07）：后端可返回多种类型的列表块 */
export type BlockType =
  | "schedule_list"
  | "booking_list"
  | "course_list"
  | "card_list"
  | "card_recommendation"
  | "transaction_list"
  | "links";

/** 单个 block 条目：字段由后端按类型填充，前端只消费已知字段并兜底显示 */
export interface BlockItem {
  id?: number | string;
  title?: string;
  subtitle?: string;
  /** 排期 / 会员卡 / 预约等业务 ID，用于点击跳转 */
  schedule_id?: number;
  card_id?: number;
  booking_id?: number;
  /** links 类型使用 */
  url?: string;
  [key: string]: unknown;
}

export interface Block {
  type: BlockType;
  title?: string;
  items?: BlockItem[];
  /** card_recommendation 等单对象块使用 */
  data?: Record<string, unknown>;
}

export interface AiActionResult {
  action: string;
  success: boolean;
  reply: string;
  timestamp: string;
}

export interface AiChatResult {
  response: string;
  session_id: string;
  timestamp: string;
  has_pending_state: boolean;
  latency_ms: number;
  pending_action?: PendingAction | null;
  /** 结构化内容块（可选） */
  blocks?: Block[];
  /** 后端推荐的下一轮快捷问题（可选） */
  suggestions?: string[];
}

/** 排期详情 GET /schedules/{id}，字段对齐后端 ScheduleResponse */
export interface ScheduleDetail {
  id: number;
  public_id: string;
  tenant_id: number;
  course_id: number;
  teacher_id: number;
  classroom_id: number | null;
  start_at: string;
  end_at: string;
  capacity: number;
  booked_count: number;
  booking_opens_at: string | null;
  booking_closes_at: string | null;
  cancel_deadline: string | null;
  status: number;
  display_status: number;
  notes: string | null;
  preview_content: string | null;
  preview_updated_at: string | null;
  cancel_reason: string | null;
  cancelled_by: number | null;
  cancelled_at: string | null;
  created_at: string;
  updated_at: string;
  teacher_name: string | null;
  course_name: string | null;
  classroom_name: string | null;
  course_type_code: string | null;
}

/** 教师列表项 GET /teachers/（仅声明 miniapp 实际消费字段） */
export interface TeacherListItem {
  id: number;
  nickname?: string;
  avatar_url?: string;
  title?: string;
  specialties?: string[];
}

/** 教师端工作台统计（teacher/profile 页面消费结构） */
export interface TeacherStats {
  courses: number;
  schedules: number;
  students: number;
}

/**
 * 创建带超时的 Promise 包装器
 * 防止 Promise 永远挂起导致 timeout 错误
 * 超时后会自动 abort 底层 uni.request，避免回调泄漏
 */
function withTimeout<T>(
  promise: Promise<T>,
  ms: number,
  errorMessage?: string,
  abortFn?: () => void,
): Promise<T> {
  let timerId: ReturnType<typeof setTimeout>;

  const timeoutPromise = new Promise<never>((_, reject) => {
    timerId = setTimeout(() => {
      abortFn?.();
      reject(new Error(errorMessage || `操作超时 (${ms}ms)`));
    }, ms);
  });

  return Promise.race([
    promise.then(
      (result) => {
        clearTimeout(timerId);
        return result;
      },
      (err) => {
        clearTimeout(timerId);
        throw err;
      },
    ),
    timeoutPromise,
  ]);
}

async function refreshToken(): Promise<boolean> {
  const storedRefreshToken = uni.getStorageSync("refresh_token");
  if (!storedRefreshToken) return false;

  const tenantSlug = uni.getStorageSync("tenant_slug");
  const header: Record<string, string> = { "Content-Type": "application/json" };
  if (tenantSlug) {
    header["x-tenant-slug"] = tenantSlug;
  }

  try {
    let refreshTask: ReturnType<typeof uni.request> | null = null;
    const result = await withTimeout(
      new Promise<ApiResponse>((resolve, reject) => {
        refreshTask = uni.request({
          url: `${BASE_URL}/auth/refresh-token`,
          method: "POST",
          header,
          data: { refresh_token: storedRefreshToken },
          timeout: 5000, // ✅ 新增：5秒超时
          success: (res) => resolve(res.data as ApiResponse),
          fail: (err) => reject(err),
        });
      }),
      6000, // ✅ 新增：Promise 总超时 6秒
      "刷新 Token 超时",
      () => refreshTask?.abort(),
    );

    if (result.code === 0 || result.code === 200) {
      uni.setStorageSync("token", result.data.access_token);
      uni.setStorageSync("refresh_token", result.data.refresh_token);
      return true;
    }
    return false;
  } catch (error) {
    console.warn("刷新 Token 失败:", error);
    return false;
  }
}

// F-1：并发 401 单飞。后端 refresh_token 已改为原子轮换（同一令牌只能兑换一次），
// 多个请求各自刷新时只有第一个成功，后到者会拿到“Token 已失效”并触发登出。
// 共享同一个刷新 Promise，所有并发等待者复用同一次刷新结果。
let refreshPromise: Promise<boolean> | null = null;

function refreshTokenOnce(): Promise<boolean> {
  if (!refreshPromise) {
    refreshPromise = refreshToken().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

async function request<T>(
  url: string,
  method: HttpMethod = "GET",
  data?: any,
  headers?: any,
  showError: boolean = true,
  retryCount: number = 0,
): Promise<ApiResponse<T>> {
  const token = uni.getStorageSync("token");
  let tenantSlug = uni.getStorageSync("tenant_slug");

  // 首次登录时，storage 中可能还没有 tenant_slug，尝试从请求 body 中获取
  if (!tenantSlug && data && typeof data === "object" && data.tenant_slug) {
    tenantSlug = data.tenant_slug;
  }

  // 仍未取到则回退到部署配置（单实例部署的机构标识）
  tenantSlug = resolveTenantSlug(tenantSlug);

  const defaultHeaders: Record<string, string> = {
    "Content-Type": "application/json",
    ...(token && { Authorization: `Bearer ${token}` }),
    ...(tenantSlug && { "x-tenant-slug": tenantSlug }),
  };

  const isLoginRequest =
    url.includes("/auth/login") ||
    url.includes("/auth/wechat-login") ||
    url.includes("/auth/wechat-auto-login") ||
    url.includes("/auth/register") ||
    url.includes("/auth/refresh-token") ||
    url.includes("/auth/logout") ||
    url.includes("/auth/wechat-unbind");

  if (isLoginRequest) {
    hasLoggedOut = false;
    isHandling401 = false;
  }

  const requestTimeout = isLoginRequest ? 10000 : 30000;
  const totalTimeout = requestTimeout + 2000; // ✅ Promise 总超时比请求超时多 2 秒

  let requestTask: ReturnType<typeof uni.request> | null = null;

  return withTimeout(
    new Promise<ApiResponse<T>>((resolve, reject) => {
      const fullUrl = `${BASE_URL}${url}`;
      console.log(`API请求: ${method} ${fullUrl}`, data || "");

      requestTask = uni.request({
        url: fullUrl,
        // 第三方 @dcloudio/types 联合漏 PATCH，见 HttpMethod 注释；局部断言、运行时原样透传
        method: method as UniCompatibleRequestMethod,
        data,
        header: { ...defaultHeaders, ...headers },
        timeout: requestTimeout,
        success: async (res) => {
          const result = res.data as ApiResponse<T>;
          console.log(
            `API响应: ${method} ${url}`,
            res.statusCode,
            JSON.stringify(result),
          );

          if (result.code === 401 && !isLoginRequest && retryCount === 0) {
            try {
              // 兄弟请求可能已经刷新完成：token 已变化则直接重放，不必再刷新
              const latestToken = uni.getStorageSync("token");
              if (latestToken && latestToken !== token) {
                const retryResult = await request<T>(
                  url,
                  method,
                  data,
                  headers,
                  showError,
                  retryCount + 1,
                );
                resolve(retryResult);
                return;
              }

              const refreshed = await refreshTokenOnce();
              if (refreshed) {
                // 显式透传泛型 T，保证重放请求与原请求响应类型一致
                const retryResult = await request<T>(
                  url,
                  method,
                  data,
                  headers,
                  showError,
                  retryCount + 1,
                );
                resolve(retryResult);
                return;
              }
            } catch (retryError) {
              console.warn("重试失败:", retryError);
            }
          }

          if (result.code === 401) {
            if (isLoginRequest) {
              reject(new Error(result.msg || "登录失败"));
              return;
            }

            if (isHandling401) {
              reject(new Error("登录已过期"));
              return;
            }

            if (hasLoggedOut) {
              reject(new Error("登录已过期"));
              return;
            }

            isHandling401 = true;
            hasLoggedOut = true;

            uni.removeStorageSync("token");
            uni.removeStorageSync("refresh_token");
            uni.removeStorageSync("user_role");
            uni.removeStorageSync("tenant_slug");
            uni.removeStorageSync("user_info");

            // 通知 App 断开实时推送连接（避免无 token 状态下继续重连）
            uni.$emit("auth:cleared");

            uni.showToast({ title: "登录已过期，请重新登录", icon: "none" });

            setTimeout(() => {
              isHandling401 = false;
              const pages = getCurrentPages();
              const currentPage = pages[pages.length - 1];
              if (currentPage && currentPage.route === "pages/index/index") {
                hasLoggedOut = false;
                return;
              }
              uni.reLaunch({ url: "/pages/index/index" });
            }, 1000);

            reject(new Error("登录已过期"));
            return;
          }

          if (result.code !== 0 && result.code !== 200) {
            if (showError) {
              uni.showToast({ title: result.msg || "请求失败", icon: "none" });
            }
            // 附加 HTTP 状态码，供页面区分 403 / 404 等分支（F6.11）
            reject(
              createRequestError(result.msg || "请求失败", res.statusCode),
            );
            return;
          }
          resolve(result);
        },
        fail: (err) => {
          console.error(`API请求失败: ${method} ${url}`, JSON.stringify(err));
          if (showError) {
            const msg = isLoginRequest
              ? "登录失败，请检查网络连接"
              : "网络请求失败，请稍后重试";
            uni.showToast({ title: msg, icon: "none" });
          }
          reject(err);
        },
      });
    }),
    totalTimeout,
    `请求超时: ${method} ${url}`,
    () => requestTask?.abort(),
  );
}

/** 图片上传结果 POST /upload/image（业务字段应保存 object_key） */
export interface UploadImageResult {
  object_key: string;
  url: string;
  mime: string;
  size: number;
  biz_type: string;
}

/**
 * multipart 上传封装（uni.uploadFile）。
 * 与 request 保持一致的身份/租户头注入；401 时刷新一次 token 后重放。
 */
async function uploadFile<T>(
  url: string,
  filePath: string,
  formData: Record<string, string>,
  retryCount = 0,
): Promise<ApiResponse<T>> {
  const token = uni.getStorageSync("token");
  const tenantSlug = resolveTenantSlug();

  const result = await new Promise<ApiResponse<T>>((resolve, reject) => {
    uni.uploadFile({
      url: `${BASE_URL}${url}`,
      filePath,
      name: "file",
      formData,
      header: {
        ...(token && { Authorization: `Bearer ${token}` }),
        "x-tenant-slug": tenantSlug,
      },
      timeout: 60000,
      success: (res) => {
        let parsed: ApiResponse<T>;
        try {
          parsed = JSON.parse(res.data as string) as ApiResponse<T>;
        } catch {
          reject(createRequestError("上传响应解析失败", res.statusCode));
          return;
        }
        resolve(parsed);
      },
      fail: (err) => {
        console.error(`上传失败: ${url}`, JSON.stringify(err));
        reject(createRequestError("上传失败，请检查网络连接"));
      },
    });
  });

  if (result.code === 401 && retryCount === 0) {
    const refreshed = await refreshTokenOnce();
    if (refreshed) {
      return uploadFile<T>(url, filePath, formData, retryCount + 1);
    }
  }

  if (result.code !== 0 && result.code !== 200) {
    throw createRequestError(result.msg || "上传失败");
  }
  return result;
}

export const uploadApi = {
  /**
   * 上传图片（JPG/PNG/WEBP，≤5MB）。
   * biz_type: avatar | course_cover | classroom_cover | banner | video_cover | notice
   * 其中非 avatar 类型仅管理员可上传。
   */
  uploadImage(filePath: string, bizType = "avatar") {
    return uploadFile<UploadImageResult>("/upload/image", filePath, {
      biz_type: bizType,
    });
  },

  /** 按 object_key 换取新签名地址（图片加载失败 / 签名过期时调用） */
  getUrl(objectKey: string) {
    return request<{ object_key: string; url: string; expires_seconds: number }>(
      `/upload/url/${objectKey}`,
    );
  },
};

export function resetAuthState() {
  hasLoggedOut = false;
  isHandling401 = false;
}

export function clearAuthData() {
  uni.removeStorageSync("token");
  uni.removeStorageSync("refresh_token");
  uni.removeStorageSync("user_info");
  uni.removeStorageSync("user_role");
  hasLoggedOut = true;
  isHandling401 = false;
}

export const authApi = {
  login(data: { phone: string; password: string; tenant_slug: string }) {
    return request("/auth/login", "POST", data, undefined, false);
  },

  register(data: {
    phone: string;
    nickname: string;
    tenant_slug: string;
    code?: string;
  }) {
    return request("/auth/register", "POST", data, undefined, false);
  },

  logout() {
    const refreshTokenValue = uni.getStorageSync("refresh_token");
    return request("/auth/logout", "POST", {
      refresh_token: refreshTokenValue,
    });
  },

  getMe() {
    return request("/auth/me");
  },

  /** 更新当前用户资料（后端仅允许 nickname 与 avatar） */
  updateProfile(data: { nickname?: string; avatar?: string }) {
    return request<{
      id: number;
      phone?: string;
      nickname: string;
      avatar?: string | null;
    }>("/auth/me", "PATCH", data);
  },

  wechatLogin(data: {
    bind_token: string;
    phone?: string;
    encrypted_data?: string;
    iv?: string;
    tenant_slug: string;
  }) {
    return request("/auth/wechat-login", "POST", data, undefined, false);
  },

  wxAutoLogin(data: { code: string; tenant_slug: string }) {
    return request("/auth/wechat-auto-login", "POST", data, undefined, false);
  },

  sendSms(data: { phone: string; tenant_slug: string; type: string }) {
    return request("/auth/sms", "POST", data, undefined, false);
  },

  /**
   * 绑定微信账号（新用户/未绑定时使用）
   */
  bindAccount(data: {
    bind_token: string;
    openid?: string;
    phone: string;
    sms_code: string;
    role?: "student" | "teacher";
    tenant_slug?: string;
  }) {
    return request("/auth/bind-account", "POST", data, undefined, false);
  },

  wechatUnbind() {
    return request("/auth/wechat-unbind", "POST");
  },
};

export const userApi = {
  updateProfile(
    userId: number,
    data: { nickname?: string; avatar_url?: string },
  ) {
    return request(`/users/${userId}`, "PATCH", data);
  },

  changePassword(
    userId: number,
    data: { old_password: string; new_password: string },
  ) {
    return request(`/users/${userId}/password/change`, "POST", data);
  },

  update(data: { nickname?: string; bio?: string; avatar_url?: string }) {
    return request("/auth/me", "PATCH", data);
  },
};

export const courseApi = {
  list(params?: any) {
    const query = buildQuery(params);
    return request(`/courses${query}`);
  },

  get(id: number) {
    return request(`/courses/${id}`);
  },

  create(data: any) {
    return request("/courses/", "POST", data);
  },

  update(id: number, data: any) {
    return request(`/courses/${id}`, "PATCH", data);
  },

  delete(id: number) {
    return request(`/courses/${id}`, "DELETE");
  },
};

export const courseTypeApi = {
  list(params?: any) {
    const query = buildQuery(params);
    return request(`/courses/types${query}`);
  },
};

export const scheduleApi = {
  list(params?: any) {
    const query = buildQuery(params);
    return request(`/schedules${query}`);
  },

  get(id: number) {
    return request<ScheduleDetail>(`/schedules/${id}`);
  },

  create(data: any) {
    return request("/schedules/", "POST", data);
  },

  update(id: number, data: any) {
    return request(`/schedules/${id}`, "PATCH", data);
  },

  cancel(id: number) {
    return request(`/schedules/${id}/cancel`, "POST");
  },
};

/**
 * 生成 UUID v4 形式的幂等键。
 *
 * 小程序没有 `crypto.randomUUID`：优先使用 `crypto.getRandomValues`（若运行环境提供），
 * 否则退化为按标准 v4 字节位规则拼装的安全随机数（不使用时间戳拼伪 UUID）。
 */
export function generateIdempotencyKey(): string {
  const globalCrypto = (globalThis as any)?.crypto

  if (typeof globalCrypto?.randomUUID === "function") {
    return globalCrypto.randomUUID()
  }

  const bytes = new Uint8Array(16)
  if (typeof globalCrypto?.getRandomValues === "function") {
    globalCrypto.getRandomValues(bytes)
  } else {
    for (let i = 0; i < bytes.length; i++) {
      bytes[i] = Math.floor(Math.random() * 256)
    }
  }

  // RFC 4122 version 4 + variant
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

/**
 * 幂等键生命周期管理。
 *
 * - `acquire(signature)`：同一提交意图（signature 相同）在未拿到响应前复用同一 key；
 * - `release(signature)`：拿到任意服务端响应（成功或业务错误）后丢弃 key，
 *   确保下一次提交生成新 key（避免取消后重新预约被重放成旧预约）。
 */
export function createIdempotencyKeyStore(
  generate: () => string = generateIdempotencyKey,
) {
  const pending = new Map<string, string>()

  return {
    acquire(signature: string): string {
      const existing = pending.get(signature)
      if (existing) return existing
      const key = generate()
      pending.set(signature, key)
      return key
    },
    release(signature: string): void {
      pending.delete(signature)
    },
  }
}

/**
 * 进程内共享的预约幂等键存储。
 * 放在 API 层单例，确保页面跳转/重建后「未拿到响应的提交意图」仍能复用同一 key
 * （例如预约确认页请求超时后跳转失败结果页，再返回重试）。
 */
export const bookingIdempotencyKeys = createIdempotencyKeyStore();

export const bookingApi = {
  // 后端 GET /bookings 固定返回分页结构 { items,total,page,page_size }
  list(params?: any) {
    const query = buildQuery(params);
    return request<PaginatedData<any>>(`/bookings${query}`);
  },

  /**
   * 创建预约。idempotencyKey 经 `Idempotency-Key` 请求头上送（不进请求体），
   * 同一 key + 相同参数重试时后端返回首次创建的预约，不重复扣次。
   */
  create(
    data: { schedule_id: number; membership_card_id?: number },
    idempotencyKey?: string,
  ) {
    const headers = idempotencyKey
      ? { "Idempotency-Key": idempotencyKey }
      : undefined;
    return request("/bookings/", "POST", data, headers);
  },

  cancel(bookingId: number, reason?: string) {
    const query = reason ? `?reason=${encodeURIComponent(reason)}` : "";
    return request(`/bookings/${bookingId}/cancel${query}`, "POST");
  },

  cancelBySchedule(scheduleId: number, reason?: string) {
    return request("/bookings/cancel", "POST", {
      schedule_id: scheduleId,
      reason,
    });
  },

  checkIn(bookingId: number) {
    return request(`/bookings/${bookingId}/check-in`, "POST");
  },

  complete(bookingId: number) {
    return request(`/bookings/${bookingId}/complete`, "POST");
  },

  /**
   * 改期 / 改派（F6.5）。F6.7 换卡场景为同排期纯改派：
   * new_schedule_id 传原排期，new_membership_card_id 传替代卡。
   * idempotencyKey 经 Idempotency-Key 请求头上送，网络重试安全。
   */
  reschedule(
    bookingId: number,
    data: {
      new_schedule_id: number;
      new_membership_card_id?: number | null;
      reason?: string | null;
    },
    idempotencyKey?: string,
  ) {
    const headers = idempotencyKey
      ? { "Idempotency-Key": idempotencyKey }
      : undefined;
    return request(`/bookings/${bookingId}/reschedule`, "POST", data, headers);
  },
};

export const teacherApi = {
  getInfo() {
    return request("/teachers/me");
  },

  updateInfo(data: {
    nickname?: string;
    intro?: string;
    avatar?: string;
    title?: string;
    specialties?: string[];
  }) {
    return request("/teachers/me", "PATCH", data);
  },

  getCourses(params?: any) {
    const query = buildQuery(params);
    return request(`/courses${query}`);
  },

  getSchedules(params?: any) {
    const query = buildQuery(params);
    return request(`/schedules${query}`);
  },

  // 注意：当前端点为 /auth/me，返回结构与 TeacherStats 的差异为既有实现，
  // 本 Feature 仅按页面消费结构补类型，不改接口与业务逻辑（见交付报告 Risks）。
  getStats() {
    return request<TeacherStats>("/auth/me");
  },

  list() {
    return request<TeacherListItem[]>("/teachers/");
  },
};

export const studentApi = {
  getCourses(params?: any) {
    const query = buildQuery(params);
    return request(`/courses${query}`);
  },

  getStats() {
    return request("/auth/me");
  },

  getInfo() {
    return request("/users/me");
  },

  updateInfo(data: { nickname?: string; bio?: string }) {
    return request("/users/me", "PATCH", data);
  },
};

export const classroomApi = {
  list(params?: any) {
    const query = buildQuery(params);
    return request(`/classrooms${query}`);
  },
};

export interface ServerNotification {
  id: number;
  type: string;
  title: string;
  content: string;
  read: boolean;
  created_at: string;
}

export interface NotificationListResult {
  total: number;
  page: number;
  page_size: number;
  items: ServerNotification[];
}

export const notificationApi = {
  list(page = 1, page_size = 50) {
    const query = buildQuery({ page, page_size });
    return request<NotificationListResult>(`/notifications${query}`, "GET", undefined, undefined, false);
  },

  markRead(id: number) {
    return request(`/notifications/${id}/read`, "POST", undefined, undefined, false);
  },
};

export const aiChatApi = {
  chat(message: string, session_id: string = "default") {
    return request<AiChatResult>(
      "/ai/chat",
      "POST",
      { message, session_id },
      undefined,
      false,
    );
  },

  getHistory(session_id: string = "default") {
    const query = buildQuery({ session_id });
    return request<AiChatMessage[]>(`/ai/history${query}`);
  },

  confirmAction(token: string) {
    return request<AiActionResult>(
      "/ai/actions/confirm",
      "POST",
      { token },
      undefined,
      false,
    );
  },

  clearHistory(session_id: string = "default") {
    const query = buildQuery({ session_id });
    return request(`/ai/history${query}`, "DELETE");
  },
};

export const asrApi = {
  /** 上传录音并转文字（mp3/wav，≤2MB） */
  transcribe(filePath: string) {
    return uploadFile<{ text: string }>("/asr/transcribe", filePath, {});
  },
};

export const membershipApi = {
  getMyCards() {
    return request("/membership/my-cards");
  },

  // 排期推荐可用会员卡（后端统一可用性判定与 D6 排序）
  getRecommendCard(scheduleId: number) {
    return request("/membership/recommend-card", "GET", {
      schedule_id: scheduleId,
    });
  },

  getCardDetail(cardId: number) {
    return request(`/membership/cards/${cardId}`);
  },

  activateCard(cardId: number) {
    return request(`/membership/cards/${cardId}/activate`, "POST");
  },

  studentUnfreeze(cardId: number) {
    return request(`/membership/cards/${cardId}/student-unfreeze`, "POST");
  },

  getTransactions(params?: {
    card_id?: number;
    page?: number;
    page_size?: number;
  }) {
    const query = buildQuery(params);
    return request(`/membership/transactions${query}`);
  },

  // 卡的受影响预约（F6.7；student 仅本人卡可查，主要用于核对场景）
  getAffectedBookings(
    cardId: number,
    params?: { page?: number; page_size?: number },
  ) {
    const query = buildQuery(params);
    return request(`/membership/cards/${cardId}/affected-bookings${query}`);
  },
};

/** 首页配置 banner 条目（新旧字段并存，新格式为 image_url，旧格式为 image_key） */
export interface HomeConfigBannerItem {
  title?: string;
  subtitle?: string;
  image_url?: string;
  image_key?: string;
  link_url?: string;
}

/** 首页配置 video 条目（新旧字段并存，后端已把 object_key 解析为可直接渲染的 URL） */
export interface HomeConfigVideoItem {
  title?: string;
  description?: string;
  cover_url?: string;
  cover_key?: string;
  video_url?: string;
  video_key?: string;
}

/** 首页配置模块（兼容旧格式顶层字段 teacher_ids / course_ids / limit） */
export interface HomeConfigModule {
  type: "banner" | "teachers" | "courses" | "video" | string;
  enabled?: boolean;
  sort?: number;
  items?: any[];
  config?: any;
  // 旧格式顶层字段
  teacher_ids?: number[];
  course_ids?: number[];
  limit?: number;
}

/** 首页配置 payload */
export interface HomeConfigPayload {
  schema_version?: number;
  modules: HomeConfigModule[];
}

/** 已发布首页配置 GET /home-config/published */
export interface HomeConfigPublishedData {
  id: number;
  version: number;
  payload: HomeConfigPayload;
  published_at: string | null;
}

export const homeConfigApi = {
  /**
   * 获取已发布首页配置。
   * 未发布时后端返回 404：这里关闭默认错误 toast（showError=false），
   * 由页面静默降级到内置默认内容，避免每次进首页都弹「请求失败」。
   */
  getPublished() {
    return request<HomeConfigPublishedData>(
      "/home-config/published",
      "GET",
      undefined,
      undefined,
      false,
    );
  },
};

export const tenantApi = {
  getSettings() {
    return request<TenantSettings>("/tenant/settings");
  },
  getInfo() {
    return request<TenantInfo>("/tenant/info");
  },
};
