<template>
  <div class="profile-container">
    <header class="page-header">
      <el-button text @click="$router.push('/courses')">
        <el-icon><ArrowLeft /></el-icon>
        返回
      </el-button>
      <span class="header-title">个人中心</span>
      <div style="width: 60px"></div>
    </header>

    <div class="profile-card">
      <div class="avatar-wrapper">
        <div class="avatar-ring">
          <el-avatar :size="80" :src="userStore.userInfo?.avatar">
            <el-icon :size="40"><UserFilled /></el-icon>
          </el-avatar>
          <span class="avatar-dot"></span>
        </div>
        <div class="user-info">
          <span class="nickname">{{ userStore.userInfo?.nickname || '学员' }}</span>
          <span class="phone">{{ userStore.userInfo?.phone || '' }}</span>
        </div>
        <el-icon class="edit-icon" :size="18" @click="openEditDialog"><Edit /></el-icon>
      </div>

      <div class="stats-row">
        <div class="stat-item">
          <div class="stat-icon pending">
            <el-icon :size="18"><Clock /></el-icon>
          </div>
          <span class="stat-value">{{ pendingCount }}</span>
          <span class="stat-label">待上课</span>
        </div>
        <div class="stat-divider"></div>
        <div class="stat-item">
          <div class="stat-icon done">
            <el-icon :size="18"><CircleCheckFilled /></el-icon>
          </div>
          <span class="stat-value">{{ completedCount }}</span>
          <span class="stat-label">已完成</span>
        </div>
        <div class="stat-divider"></div>
        <div class="stat-item">
          <div class="stat-icon total">
            <el-icon :size="18"><Tickets /></el-icon>
          </div>
          <span class="stat-value">{{ totalCount }}</span>
          <span class="stat-label">总预约</span>
        </div>
      </div>
    </div>

    <div class="section-title">
      <span class="title-dot"></span>
      常用功能
    </div>
    <div class="menu-section">
      <div class="menu-item" @click="goToMyBookings">
        <div class="menu-left">
          <div class="menu-icon" style="background: #ecf5ff">
            <el-icon :size="20" color="#c9a66b"><Calendar /></el-icon>
          </div>
          <div class="menu-text">
            <span class="menu-name">我的预约</span>
            <span class="menu-desc">查看和管理预约记录</span>
          </div>
        </div>
        <div class="menu-right">
          <el-badge :value="pendingCount" :hidden="pendingCount === 0" />
          <el-icon><ArrowRight /></el-icon>
        </div>
      </div>

      <div class="menu-item" @click="goToMembership">
        <div class="menu-left">
          <div class="menu-icon" style="background: #f0f9eb">
            <el-icon :size="20" color="#7cb986"><Star /></el-icon>
          </div>
          <div class="menu-text">
            <span class="menu-name">我的会员卡</span>
            <span class="menu-desc">查看会员权益和余额</span>
          </div>
        </div>
        <div class="menu-right">
          <span class="menu-hint">--</span>
          <el-icon><ArrowRight /></el-icon>
        </div>
      </div>

      <div class="menu-item">
        <div class="menu-left">
          <div class="menu-icon" style="background: #fdf6ec">
            <el-icon :size="20" color="#e6a23c"><Collection /></el-icon>
          </div>
          <div class="menu-text">
            <span class="menu-name">上课记录</span>
            <span class="menu-desc">查看历史上课记录</span>
          </div>
        </div>
        <div class="menu-right">
          <span class="menu-hint">{{ completedCount }}节</span>
          <el-icon><ArrowRight /></el-icon>
        </div>
      </div>
    </div>

    <div class="section-title">
      <span class="title-dot"></span>
      设置
    </div>
    <div class="menu-section">
      <div class="menu-item">
        <div class="menu-left">
          <div class="menu-icon" style="background: var(--paper)">
            <el-icon :size="20" color="#1a1a1a"><User /></el-icon>
          </div>
          <div class="menu-text">
            <span class="menu-name">编辑资料</span>
            <span class="menu-desc">修改昵称和头像</span>
          </div>
        </div>
        <el-icon><ArrowRight /></el-icon>
      </div>

      <div class="menu-item">
        <div class="menu-left">
          <div class="menu-icon" style="background: var(--paper)">
            <el-icon :size="20" color="#1a1a1a"><Lock /></el-icon>
          </div>
          <div class="menu-text">
            <span class="menu-name">修改密码</span>
            <span class="menu-desc">定期更换密码更安全</span>
          </div>
        </div>
        <el-icon><ArrowRight /></el-icon>
      </div>

      <div class="menu-item">
        <div class="menu-left">
          <div class="menu-icon" style="background: var(--paper)">
            <el-icon :size="20" color="#8e8579"><InfoFilled /></el-icon>
          </div>
          <div class="menu-text">
            <span class="menu-name">关于</span>
            <span class="menu-desc">版本和帮助信息</span>
          </div>
        </div>
        <div class="menu-right">
          <span class="menu-hint">v1.0.0</span>
          <el-icon><ArrowRight /></el-icon>
        </div>
      </div>
    </div>

    <div class="logout-section">
      <el-button class="logout-btn" @click="handleLogout">
        <el-icon><SwitchButton /></el-icon>
        退出登录
      </el-button>
    </div>

    <el-dialog v-model="showEditDialog" title="编辑资料" width="400px">
      <el-form :model="editForm" label-width="80px">
        <el-form-item label="头像">
          <el-upload
            class="avatar-uploader"
            :show-file-list="false"
            :before-upload="beforeAvatarUpload"
            :http-request="handleAvatarUpload"
          >
            <img v-if="editForm.avatar" :src="avatarPreviewUrl" class="avatar-image" />
            <div v-else class="avatar-placeholder">
              <el-icon :size="22"><Plus /></el-icon>
            </div>
          </el-upload>
        </el-form-item>
        <el-form-item label="昵称">
          <el-input v-model="editForm.nickname" placeholder="请输入昵称" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showEditDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElLoading, ElMessageBox, ElMessage } from 'element-plus'
import {
  ArrowLeft,
  ArrowRight,
  UserFilled,
  Calendar,
  Star,
  InfoFilled,
  Edit,
  Clock,
  CircleCheckFilled,
  Tickets,
  Collection,
  User,
  Lock,
  Plus,
  SwitchButton,
} from '@element-plus/icons-vue'
import type { UploadProps } from 'element-plus'
import { useUserStore } from '@/stores/user'
import { bookingApi, apiClient, commonApi } from '@dance-saas/api-client'

const router = useRouter()
const userStore = useUserStore()

const pendingCount = ref(0)
const completedCount = ref(0)
const totalCount = ref(0)

const showEditDialog = ref(false)
const saving = ref(false)
const editForm = ref({
  nickname: '',
  avatar: '',
})
// 头像预览 URL（业务字段存 object_key）
const avatarPreviewUrl = ref('')

/** 头像上传前校验 */
const beforeAvatarUpload: UploadProps['beforeUpload'] = file => {
  const allowedTypes = ['image/jpeg', 'image/png', 'image/webp']
  if (!allowedTypes.includes(file.type)) {
    ElMessage.error('头像只能是 JPG/PNG/WEBP 格式')
    return false
  }
  if (file.size / 1024 / 1024 >= 2) {
    ElMessage.error('头像大小不能超过 2MB')
    return false
  }
  return true
}

/** 头像上传：业务字段存 object_key，url 仅用于预览 */
async function handleAvatarUpload(options: any) {
  const { file } = options
  // 上传期间给明确反馈：图片上传 + OSS 转存耗时，无 loading 时用户会以为页面卡住
  const loading = ElLoading.service({
    lock: true,
    text: '头像上传中…',
    background: 'rgba(0, 0, 0, 0.45)',
  })
  try {
    const result = await commonApi.uploadImage(file, 'avatar')
    if (result.code === 0 || result.code === 200) {
      editForm.value.avatar = result.data.object_key
      avatarPreviewUrl.value = result.data.url
      ElMessage.success('头像上传成功')
    } else {
      ElMessage.error(result.msg || '头像上传失败')
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.msg || e?.message || '头像上传失败')
  } finally {
    loading.close()
  }
}

async function fetchStats() {
  try {
    const res = await bookingApi.list({ page_size: 100 })
    const bookings = res.data.items
    totalCount.value = bookings.length
    pendingCount.value = bookings.filter(
      (b) => b.status === 1
    ).length
    completedCount.value = bookings.filter(
      (b) => b.status === 3
    ).length
  } catch (_) {}
}

onMounted(() => {
  userStore.fetchUserInfo()
  fetchStats()
})

function goToMyBookings() {
  router.push('/my-bookings')
}

function goToMembership() {
  router.push('/membership')
}

function openEditDialog() {
  editForm.value = {
    nickname: userStore.userInfo?.nickname || '',
    avatar: userStore.userInfo?.avatar || '',
  }
  avatarPreviewUrl.value = userStore.userInfo?.avatar || ''
  showEditDialog.value = true
}

async function handleSave() {
  saving.value = true
  try {
    await apiClient.patch('/auth/me', {
      nickname: editForm.value.nickname,
      avatar: editForm.value.avatar || undefined,
    })
    await userStore.fetchUserInfo()
    showEditDialog.value = false
    ElMessage.success('修改成功')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.msg || '修改失败')
  } finally {
    saving.value = false
  }
}

async function handleLogout() {
  try {
    await ElMessageBox.confirm('确定要退出登录吗？', '退出确认', {
      confirmButtonText: '确定退出',
      cancelButtonText: '取消',
      type: 'warning',
    })
    userStore.logout()
  } catch {
    // 取消
  }
}
</script>

<style scoped lang="scss">
.profile-container {
  min-height: 100vh;
  background: linear-gradient(180deg, #faf8f5 0%, #f5f2ed 30%, #faf8f5 100%);
  max-width: 800px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 14px 16px;
  background: rgba(255, 255, 255, 0.85);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  box-shadow: 0 1px 6px rgba(0, 0, 0, 0.04);
  position: sticky;
  top: 0;
  z-index: 50;

  .header-title {
    font-size: 17px;
    font-weight: 700;
    color: #1a1a2e;
  }
}

.profile-card {
  background: linear-gradient(135deg, #c9a66b 0%, #b8956a 100%);
  margin: 20px 16px;
  border-radius: 24px;
  padding: 28px 24px 20px;
  color: #fff;
  box-shadow: 4px 4px 0 rgba(26,26,26,.08);
  position: relative;
  overflow: hidden;

  &::before {
    content: '';
    position: absolute;
    top: -40px;
    right: -30px;
    width: 140px;
    height: 140px;
    border-radius: 50%;
    background: rgba(255, 255, 255, 0.06);
  }

  &::after {
    content: '';
    position: absolute;
    bottom: -20px;
    left: -20px;
    width: 80px;
    height: 80px;
    border-radius: 50%;
    background: rgba(255, 255, 255, 0.04);
  }

  .avatar-wrapper {
    display: flex;
    align-items: center;
    gap: 16px;
    margin-bottom: 24px;
    position: relative;
    z-index: 1;

    .avatar-ring {
      position: relative;
      padding: 3px;
      border-radius: 50%;
      background: rgba(255, 255, 255, 0.2);

      .avatar-dot {
        position: absolute;
        bottom: 2px;
        right: 2px;
        width: 14px;
        height: 14px;
        border-radius: 50%;
        background: #7cb986;
        border: 3px solid var(--el-color-primary);
      }
    }

    .user-info {
      display: flex;
      flex-direction: column;
      gap: 4px;
      flex: 1;

      .nickname {
        font-size: 22px;
        font-weight: 700;
        letter-spacing: -0.5px;
      }

      .phone {
        font-size: 14px;
        opacity: 0.75;
      }
    }

    .edit-icon {
      opacity: 0.6;
      cursor: pointer;
      transition: opacity 0.2s;

      &:hover {
        opacity: 1;
      }
    }
  }

  .stats-row {
    display: flex;
    align-items: center;
    justify-content: space-around;
    padding: 20px 0 4px;
    border-top: 1px solid rgba(255, 255, 255, 0.15);
    position: relative;
    z-index: 1;

    .stat-item {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 6px;

      .stat-icon {
        width: 36px;
        height: 36px;
        border-radius: 12px;
        display: flex;
        align-items: center;
        justify-content: center;

        &.pending {
          background: rgba(255, 255, 255, 0.15);
        }

        &.done {
          background: rgba(255, 255, 255, 0.15);
        }

        &.total {
          background: rgba(255, 255, 255, 0.15);
        }
      }

      .stat-value {
        font-size: 24px;
        font-weight: 800;
        letter-spacing: -1px;
      }

      .stat-label {
        font-size: 12px;
        opacity: 0.7;
      }
    }

    .stat-divider {
      width: 1px;
      height: 40px;
      background: rgba(255, 255, 255, 0.15);
    }
  }
}

.section-title {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 20px;
  font-size: 13px;
  font-weight: 600;
  color: #8e8579;
  text-transform: uppercase;
  letter-spacing: 1px;

  .title-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--el-color-primary);
  }
}

.menu-section {
  background: var(--card);
  margin: 0 16px 12px;
  border-radius: 16px;
  overflow: hidden;
  box-shadow: 2px 2px 0 rgba(26,26,26,.05);

  .menu-item {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 16px 18px;
    border-bottom: 1px solid #f5f5f5;
    cursor: pointer;
    transition: background 0.2s;

    &:last-child {
      border-bottom: none;
    }

    &:active {
      background: var(--paper-2);
    }

    .menu-left {
      display: flex;
      align-items: center;
      gap: 14px;
      flex: 1;
      min-width: 0;

      .menu-icon {
        width: 40px;
        height: 40px;
        border-radius: 12px;
        display: flex;
        align-items: center;
        justify-content: center;
        flex-shrink: 0;
      }

      .menu-text {
        display: flex;
        flex-direction: column;
        gap: 2px;
        min-width: 0;

        .menu-name {
          font-size: 15px;
          font-weight: 600;
          color: #1a1a2e;
        }

        .menu-desc {
          font-size: 12px;
          color: #c0c4cc;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
      }
    }

    .menu-right {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-shrink: 0;

      .menu-hint {
        font-size: 13px;
        color: #c0c4cc;
      }
    }
  }
}

.avatar-uploader :deep(.el-upload) {
  width: 64px;
  height: 64px;
  border: 1px dashed var(--el-border-color);
  border-radius: 50%;
  overflow: hidden;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}

.avatar-uploader :deep(.el-upload:hover) {
  border-color: var(--el-color-primary);
}

.avatar-image {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.avatar-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  color: #c0c4cc;
}

.logout-section {
  padding: 20px 16px 40px;
  text-align: center;

  .logout-btn {
    width: 100%;
    max-width: 300px;
    border-radius: 14px;
    padding: 14px 0;
    font-size: 15px;
    font-weight: 600;
    color: var(--el-color-danger);
    border: 1.5px solid #fde2e2;
    background: #fef0f0;
    transition: all 0.2s;

    &:hover {
      background: #fde2e2;
      color: #e63946;
      border-color: #fbc4c4;
    }
  }
}
</style>