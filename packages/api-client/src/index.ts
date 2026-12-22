import axios, { type AxiosInstance, type AxiosRequestConfig, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'

export interface ApiResponse<T = any> {
  code: number
  msg: string
  data: T
  request_id?: string
}

export interface ApiError {
  code: number
  msg: string
  detail?: string
}

const TOKEN_KEY = 'token'
const REFRESH_TOKEN_KEY = 'refreshToken'
const API_BASE = '/api/v1'

// F-1：并发 401 单飞。后端 refresh_token 已改为原子轮换（同一令牌只能兑换一次），
// 若多个请求各自发起刷新，只有第一个会成功，其余会因 "Token 已失效" 把用户登出。
// 这里用一个共享 Promise 让所有等待者复用同一次刷新。
let refreshPromise: Promise<string | null> | null = null
// 防止多个失败请求连续触发跳转登录
let authClearing = false

class ApiClient {
  private instance: AxiosInstance

  constructor() {
    this.instance = axios.create({
      baseURL: API_BASE,
      timeout: 15000,
      headers: {
        'Content-Type': 'application/json',
      },
    })

    this.setupRequestInterceptor()
    this.setupResponseInterceptor()
  }

  private setupRequestInterceptor() {
    this.instance.interceptors.request.use(
      (config: InternalAxiosRequestConfig) => {
        const token = localStorage.getItem(TOKEN_KEY)
        const tenantSlug = localStorage.getItem('tenantSlug')
        
        if (token && config.headers) {
          config.headers.Authorization = `Bearer ${token}`
        }

        if (tenantSlug && config.headers) {
          config.headers['x-tenant-slug'] = tenantSlug
        }

        return config
      },
      (error) => Promise.reject(error)
    )
  }

  private setupResponseInterceptor() {
    this.instance.interceptors.response.use(
      (response: AxiosResponse<ApiResponse>) => {
        return response
      },
      async (error) => {
        const originalRequest = error.config

        if (error.response?.status === 401 && !originalRequest._retry) {
          if (originalRequest.url?.includes('/auth/login') || originalRequest.url?.includes('/auth/refresh-token')) {
            return Promise.reject(error)
          }

          originalRequest._retry = true
          const accessToken = await this.refreshAccessToken()

          if (!accessToken) {
            this.clearAuth()
            return Promise.reject(error)
          }

          if (originalRequest.headers) {
            originalRequest.headers.Authorization = `Bearer ${accessToken}`
          }
          return this.instance(originalRequest)
        }

        return Promise.reject(error)
      }
    )
  }

  /** 获取新的 access_token；并发调用共享同一次刷新（单飞） */
  private async refreshAccessToken(): Promise<string | null> {
    if (!refreshPromise) {
      refreshPromise = this.doRefresh().finally(() => {
        refreshPromise = null
      })
    }
    return refreshPromise
  }

  private async doRefresh(): Promise<string | null> {
    const refreshToken = localStorage.getItem(REFRESH_TOKEN_KEY)
    if (!refreshToken) {
      return null
    }

    try {
      // 使用裸 axios，避免刷新请求本身再次进入 401 拦截器
      const res = await axios.post(`${API_BASE}/auth/refresh-token`, {
        refresh_token: refreshToken,
      })

      const { access_token, refresh_token } = res.data.data
      localStorage.setItem(TOKEN_KEY, access_token)
      localStorage.setItem(REFRESH_TOKEN_KEY, refresh_token)
      return access_token
    } catch {
      // 多标签页场景：本页的共享 Promise 管不到其他标签页，
      // 若凭证已被其他标签页轮换成功，回读最新 access_token 继续重放。
      const latestAccessToken = localStorage.getItem(TOKEN_KEY)
      const latestRefreshToken = localStorage.getItem(REFRESH_TOKEN_KEY)
      if (latestAccessToken && latestRefreshToken && latestRefreshToken !== refreshToken) {
        return latestAccessToken
      }
      return null
    }
  }

  private clearAuth() {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(REFRESH_TOKEN_KEY)
    if (authClearing) {
      return
    }
    authClearing = true
    window.location.href = '/login'
  }

  async get<T = any>(url: string, config?: AxiosRequestConfig): Promise<ApiResponse<T>> {
    const response = await this.instance.get<ApiResponse<T>>(url, config)
    return response.data
  }

  async post<T = any>(url: string, data?: any, config?: AxiosRequestConfig): Promise<ApiResponse<T>> {
    const response = await this.instance.post<ApiResponse<T>>(url, data, config)
    return response.data
  }

  async put<T = any>(url: string, data?: any, config?: AxiosRequestConfig): Promise<ApiResponse<T>> {
    const response = await this.instance.put<ApiResponse<T>>(url, data, config)
    return response.data
  }

  async patch<T = any>(url: string, data?: any, config?: AxiosRequestConfig): Promise<ApiResponse<T>> {
    const response = await this.instance.patch<ApiResponse<T>>(url, data, config)
    return response.data
  }

  async delete<T = any>(url: string, config?: AxiosRequestConfig): Promise<ApiResponse<T>> {
    const response = await this.instance.delete<ApiResponse<T>>(url, config)
    return response.data
  }

  getAxiosInstance(): AxiosInstance {
    return this.instance
  }
}

export const apiClient = new ApiClient()
export default apiClient

export { courseApi, courseTypeApi, courseCategoryApi } from './courses'
export type {
  Course,
  CourseType,
  CourseCategory,
  CourseListParams,
  CourseCreateParams,
  CourseUpdateParams,
  CourseListResponse,
  CourseTypeCreateParams,
  CourseTypeUpdateParams,
  CourseCategoryCreateParams,
  CourseCategoryUpdateParams,
} from './courses'

export { classroomApi } from './classrooms'
export type { Classroom, ClassroomListParams, ClassroomCreateParams, ClassroomUpdateParams, ClassroomListResponse } from './classrooms'

export { scheduleApi } from './schedules'
export type { Schedule, ScheduleListParams, ScheduleCreateParams, ScheduleUpdateParams, ScheduleListResponse } from './schedules'

export { bookingApi, generateIdempotencyKey, createIdempotencyKeyStore } from './bookings'
export type { Booking, BookingListParams, BookingCreateParams, BookingListResponse } from './bookings'

export { userApi } from './users'
export type { User, UserListParams, UserCreateParams, UserUpdateParams, UserRoleUpdateParams, UserListResponse } from './users'

export { roleApi } from './roles'
export type { Role, Permission, RoleListParams, RoleListResponse, PermissionListResponse } from './roles'

export { teacherApi } from './teachers'
export type { TeacherInfo, TeacherUpdateParams } from './teachers'

export { commonApi } from './common'
export type { UploadImageResponse } from './common'

export { authApi } from './auth'
export type { CurrentUserResponse, UpdateCurrentUserParams } from './auth'

export { cardTypeApi, membershipCardApi } from './membership'
export type {
  MembershipCardProduct,
  MembershipCardProductCreateParams,
  MembershipCardProductUpdateParams,
  MembershipCardProductListResponse,
  MembershipCard,
  MembershipCardListParams,
  MembershipCardCreateParams,
  MembershipCardFreezeParams,
  MembershipCardListResponse,
  MembershipCardTransaction,
  MembershipCardTransactionListResponse,
} from './membership'

export { tenantApi } from './tenant'
export type { TenantSettings, TenantSettingsUpdate, TenantInfo, TenantInfoUpdate } from './tenant'

export { homeConfigApi } from './home-config'
export type {
  HomeConfigModuleType,
  BannerModuleItem,
  VideoModuleItem,
  TeachersModuleConfig,
  CoursesModuleConfig,
  HomeConfigModule,
  HomeConfigPayload,
  HomeConfigDraftResponse,
  HomeConfigVersionItem,
  HomeConfigVersionsResponse,
  HomeConfigPublishedResponse,
} from './home-config'