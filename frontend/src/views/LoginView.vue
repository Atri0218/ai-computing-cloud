<script setup>
import { Lock, User } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { z } from 'zod'

import { useUserStore } from '@/stores/user'

/**
 * 登录页 + 客户自助注册弹窗。
 * 校验分两层：zod 负责"提交前"的类型与规则（可单测），
 * Element Plus rules 负责输入即时反馈；两者规则保持一致但各司其职。
 */
const loginSchema = z.object({
  username: z.string().min(3, '用户名至少 3 个字符').max(64),
  password: z.string().min(6, '密码至少 6 个字符').max(128),
})

const registerSchema = z
  .object({
    username: z.string().min(3, '用户名至少 3 个字符').max(64),
    password: z.string().min(8, '密码至少 8 位').max(64),
    confirm_password: z.string().min(8, '确认密码至少 8 位').max(64),
    real_name: z.string().max(64).optional(),
    phone: z
      .string()
      .regex(/^\d{11}$/, '手机号必须是 11 位数字')
      .optional()
      .or(z.literal('')),
  })
  .refine((data) => data.password === data.confirm_password, {
    message: '两次输入的密码不一致',
    path: ['confirm_password'],
  })

const loading = ref(false)
const registerLoading = ref(false)
const registerVisible = ref(false)
const form = reactive({ username: '', password: '' })
const registerForm = reactive({
  username: '',
  password: '',
  confirm_password: '',
  real_name: '',
  phone: '',
})

const router = useRouter()
const route = useRoute()
const userStore = useUserStore()

const rules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

const registerRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, min: 8, message: '密码至少 8 位', trigger: 'blur' }],
  confirm_password: [{ required: true, message: '请再次输入密码', trigger: 'blur' }],
  phone: [{ pattern: /^\d{11}$/, message: '手机号必须是 11 位数字', trigger: 'blur' }],
}

function goHome() {
  const redirect = route.query.redirect
  void router.replace(typeof redirect === 'string' ? redirect : '/')
}

async function onSubmit() {
  const parsed = loginSchema.safeParse(form)
  if (!parsed.success) {
    ElMessage.warning(parsed.error.issues[0]?.message ?? '参数不合法')
    return
  }
  loading.value = true
  try {
    await userStore.login(parsed.data)
    ElMessage.success('登录成功')
    goHome()
  } finally {
    loading.value = false
  }
}

function openRegister() {
  registerVisible.value = true
}

async function onRegister() {
  const parsed = registerSchema.safeParse({
    ...registerForm,
    phone: registerForm.phone || undefined,
    real_name: registerForm.real_name || undefined,
  })
  if (!parsed.success) {
    ElMessage.warning(parsed.error.issues[0]?.message ?? '参数不合法')
    return
  }
  registerLoading.value = true
  try {
    // 后端 register 直接返回 token，注册完就是登录态
    await userStore.register(parsed.data)
    ElMessage.success('注册成功，已自动登录')
    registerVisible.value = false
    goHome()
  } finally {
    registerLoading.value = false
  }
}
</script>

<template>
  <div class="login">
    <div class="login__panel">
      <div class="login__brand">
        <h1 class="login__title">智算云</h1>
        <p class="login__subtitle">算力与数据中心运营管理平台</p>
      </div>

      <el-form :model="form" :rules="rules" size="large" @submit.prevent>
        <el-form-item prop="username">
          <el-input v-model="form.username" :prefix-icon="User" placeholder="请输入用户名" />
        </el-form-item>
        <el-form-item prop="password">
          <el-input
            v-model="form.password"
            type="password"
            show-password
            :prefix-icon="Lock"
            placeholder="请输入密码"
            @keyup.enter="onSubmit"
          />
        </el-form-item>
        <el-button type="primary" class="login__submit" :loading="loading" @click="onSubmit">
          登 录
        </el-button>
      </el-form>

      <div class="login__footer">
        <span class="login__footer-text">还没有账号？</span>
        <el-link type="primary" :underline="false" @click="openRegister">注册账号</el-link>
        <span class="login__footer-tip">（注册为平台客户，账号需管理员开通资源权限）</span>
      </div>
    </div>

    <!-- 客户自助注册：角色由服务端固定为 customer，前端不提供角色选择，避免提权 -->
    <el-dialog v-model="registerVisible" title="注册账号" width="420px" append-to-body>
      <el-form :model="registerForm" :rules="registerRules" label-width="88px">
        <el-form-item label="用户名" prop="username">
          <el-input v-model="registerForm.username" placeholder="3-64 位登录名" />
        </el-form-item>
        <el-form-item label="密码" prop="password">
          <el-input
            v-model="registerForm.password"
            type="password"
            show-password
            placeholder="至少 8 位"
          />
        </el-form-item>
        <el-form-item label="确认密码" prop="confirm_password">
          <el-input
            v-model="registerForm.confirm_password"
            type="password"
            show-password
            placeholder="再次输入密码"
            @keyup.enter="onRegister"
          />
        </el-form-item>
        <el-form-item label="姓名 / 企业" prop="real_name">
          <el-input v-model="registerForm.real_name" placeholder="选填" />
        </el-form-item>
        <el-form-item label="手机号" prop="phone">
          <el-input v-model="registerForm.phone" maxlength="11" placeholder="选填，11 位数字" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="registerVisible = false">取消</el-button>
        <el-button type="primary" :loading="registerLoading" @click="onRegister">
          注册并登录
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.login {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100vh;
  background: linear-gradient(135deg, var(--acc-color-primary-dark), var(--acc-color-primary));
}

.login__panel {
  width: 380px;
  padding: 40px 32px;
  background-color: var(--acc-bg-card);
  border-radius: var(--acc-radius-base);
  box-shadow: var(--acc-shadow-card);
}

.login__brand {
  margin-bottom: var(--acc-gap-lg);
  text-align: center;
}

.login__title {
  margin: 0;
  font-size: 26px;
  color: var(--acc-color-primary);
}

.login__subtitle {
  margin: var(--acc-gap-xs) 0 0;
  font-size: 13px;
  color: var(--acc-text-secondary);
}

.login__submit {
  width: 100%;
}

.login__footer {
  display: flex;
  gap: var(--acc-gap-xs);
  align-items: center;
  margin-top: var(--acc-gap-sm);
  font-size: 12px;
}

.login__footer-text {
  color: var(--acc-text-regular);
}

.login__footer-tip {
  color: var(--acc-text-secondary);
}
</style>
