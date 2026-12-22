<template>
  <div class="login-page">
    <div class="login-card">
      <div class="login-header">
        <div class="logo-icon">
          <el-icon :size="40"><UserFilled /></el-icon>
        </div>
        <h2>教师登录</h2>
        <p>舞蹈约课系统 · 教师端</p>
      </div>
      <el-form ref="formRef" :model="form" :rules="rules" label-width="0" size="large">
        <el-form-item prop="phone">
          <el-input v-model="form.phone" placeholder="请输入手机号" :prefix-icon="Phone" />
        </el-form-item>
        <el-form-item prop="password">
          <el-input
            v-model="form.password"
            type="password"
            placeholder="请输入密码"
            :prefix-icon="Lock"
            show-password
            @keyup.enter="handleLogin"
          />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" class="submit-btn" :loading="loading" @click="handleLogin">
            登录
          </el-button>
        </el-form-item>
      </el-form>
      <div class="login-footer">
        <!-- 注册功能暂未开放，隐藏入口 -->
        <!-- <span>没有账号？</span>
        <router-link to="/register">立即注册</router-link>
        <span class="divider">|</span> -->
        <span class="switch-link" @click="goToStudentLogin">学员端</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { UserFilled, Phone, Lock } from '@element-plus/icons-vue'
import type { FormInstance, FormRules } from 'element-plus'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()

const formRef = ref<FormInstance>()
const loading = ref(false)

const form = reactive({
  phone: '',
  password: '',
})

const rules: FormRules = {
  phone: [
    { required: true, message: '请输入手机号', trigger: 'blur' },
    { pattern: /^1[3-9]\d{9}$/, message: '请输入正确的手机号', trigger: 'blur' },
  ],
  password: [
    { required: true, message: '请输入密码', trigger: 'blur' },
    { min: 6, message: '密码至少6位', trigger: 'blur' },
  ],
}

async function handleLogin() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return

  loading.value = true
  try {
    await authStore.login({ phone: form.phone, password: form.password })
    ElMessage.success('登录成功')
    const redirect = (route.query.redirect as string) || '/courses'
    router.push(redirect)
  } catch (err: any) {
    const msg = err?.response?.data?.msg || err?.response?.data?.detail || '登录失败，请检查账号密码'
    ElMessage.error(msg)
  } finally {
    loading.value = false
  }
}

function goToStudentLogin() {
  window.open('http://localhost:5173/login', '_blank')
}
</script>

<style scoped lang="scss">
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background:
    radial-gradient(900px 500px at 80% 10%, rgba(201,166,107,.18), transparent 60%),
    linear-gradient(180deg, #1c1a17 0%, #141311 100%);
  padding: 20px;
}

.login-card {
  width: 100%;
  max-width: 400px;
  background: #fffdfa;
  border-radius: 18px;
  padding: 40px 32px;
  box-shadow: 6px 6px 0 rgba(0, 0, 0, 0.15);
  border: 1px solid rgba(201,166,107,.2);

  .login-header {
    text-align: center;
    margin-bottom: 32px;

    .logo-icon {
      width: 72px;
      height: 72px;
      border-radius: 18px;
      background: #c9a66b;
      display: flex;
      align-items: center;
      justify-content: center;
      margin: 0 auto 16px;
      color: #fff;
      box-shadow: 3px 3px 0 rgba(201,166,107,.3);
    }

    h2 {
      font-size: 24px;
      font-weight: 700;
      color: #1a1a1a;
      margin: 0 0 8px;
      font-family: "Songti SC","STSong",serif;
      letter-spacing: 1px;
    }

    p {
      font-size: 14px;
      color: #8e8579;
      margin: 0;
    }
  }

  .submit-btn {
    width: 100%;
    border-radius: 12px;
    height: 48px;
    font-size: 16px;
    font-weight: 600;
    background: #c9a66b;
    border: none;
    box-shadow: 2px 2px 0 rgba(26,26,26,.08);

    &:hover {
      opacity: 0.9;
    }
  }

  .login-footer {
    text-align: center;
    margin-top: 16px;
    font-size: 13px;
    color: #8e8579;

    a {
      color: #c9a66b;
      font-weight: 500;
      margin: 0 4px;

      &:hover {
        text-decoration: underline;
      }
    }

    .divider {
      margin: 0 6px;
      color: #ddd8cf;
    }

    .switch-link {
      color: #c9a66b;
      cursor: pointer;

      &:hover {
        text-decoration: underline;
      }
    }
  }
}
</style>