<template>
  <div class="login-container">
    <div class="login-card">
      <h2 class="login-title">舞蹈约课系统</h2>
      <p class="login-subtitle">学员登录</p>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        @submit.prevent="handleLogin"
      >
        <el-form-item label="手机号" prop="phone">
          <el-input
            v-model="form.phone"
            placeholder="请输入手机号"
            :prefix-icon="Phone"
            maxlength="11"
          />
        </el-form-item>

        <el-form-item label="密码" prop="password">
          <el-input
            v-model="form.password"
            type="password"
            placeholder="请输入密码"
            :prefix-icon="Lock"
            show-password
          />
        </el-form-item>

        <el-form-item>
          <el-button
            type="primary"
            native-type="submit"
            :loading="loading"
            class="login-btn"
          >
            {{ loading ? '登录中...' : '登 录' }}
          </el-button>
        </el-form-item>
      </el-form>

      <div class="login-footer">
        <!-- 注册功能暂未开放，隐藏入口 -->
        <!-- <span>还没有账号？</span>
        <router-link to="/register">立即注册</router-link> -->
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Phone, Lock } from '@element-plus/icons-vue'
import { useUserStore } from '@/stores/user'

const router = useRouter()
const route = useRoute()
const userStore = useUserStore()

const formRef = ref<FormInstance>()
const loading = ref(false)

const form = reactive({
  phone: '',
  password: '',
})

const rules: FormRules = {
  phone: [
    { required: true, message: '请输入手机号', trigger: 'blur' },
    { pattern: /^1[3-9]\d{9}$/, message: '手机号格式不正确', trigger: 'blur' },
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
    await userStore.login({
      phone: form.phone,
      password: form.password,
    })

    ElMessage.success('登录成功')
    const redirect = (route.query.redirect as string) || '/courses'
    router.push(redirect)
  } catch (err: any) {
    const msg = err?.response?.data?.msg || err?.response?.data?.detail || err?.response?.data?.message || '登录失败'
    ElMessage.error(msg)
  } finally {
    loading.value = false
  }
}
</script>

<style scoped lang="scss">
.login-container {
  display: flex;
  justify-content: center;
  align-items: center;
  min-height: 100vh;
  background:
    radial-gradient(900px 500px at 80% 10%, rgba(201,166,107,.18), transparent 60%),
    linear-gradient(180deg, #1c1a17 0%, #141311 100%);
}

.login-card {
  width: 420px;
  padding: 40px;
  background: #fffdfa;
  border-radius: 18px;
  box-shadow: 6px 6px 0 rgba(0, 0, 0, 0.15);
  border: 1px solid rgba(201,166,107,.2);
}

.login-title {
  text-align: center;
  font-size: 24px;
  color: #1a1a1a;
  margin-bottom: 4px;
  font-family: "Songti SC","STSong",serif;
  letter-spacing: 1px;
}

.login-subtitle {
  text-align: center;
  font-size: 14px;
  color: #8e8579;
  margin-bottom: 32px;
}

.login-btn {
  width: 100%;
  height: 44px;
  font-size: 16px;
}

.login-footer {
  text-align: center;
  font-size: 14px;
  color: #8e8579;

  a {
    color: #c9a66b;
    text-decoration: none;
    margin-left: 4px;

    &:hover {
      text-decoration: underline;
    }
  }
}
</style>