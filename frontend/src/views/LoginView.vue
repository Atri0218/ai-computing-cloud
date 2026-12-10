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
 *
 * 页面布局参考品牌登录页：左侧品牌叙事区，右侧登录表单 + 演示账号一键填入。
 * 演示口令不写在源码里，统一从 VITE_DEMO_PASSWORD 读取（见 frontend/.env.development），
 * 与 scripts/seed_demo.py 的 DEMO_PASSWORD 共用同一口令；生产环境不要配置该变量。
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

/**
 * 本机演示账号：点击卡片自动填入账号与演示口令，再点"进入系统"即可登录。
 * 只列用户名/角色，口令由环境变量统一提供，避免凭据硬编码进前端源码。
 */
const DEMO_ACCOUNTS = [
  { label: '平台管理员', username: 'admin', desc: '全部权限' },
  { label: '客户账号', username: 'aliyun_lab', desc: '查看自有资源' },
]

const activeDemo = ref('')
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

/** 一键填入演示账号；口令取自环境变量，未配置时提示而不留空提交。 */
function fillDemo(account) {
  const demoPassword = import.meta.env.VITE_DEMO_PASSWORD
  if (!demoPassword) {
    ElMessage.warning('未配置演示口令，请在 frontend/.env.development 设置 VITE_DEMO_PASSWORD')
    return
  }
  form.username = account.username
  form.password = demoPassword
  activeDemo.value = account.username
}

function onUserInput() {
  if (activeDemo.value && form.username !== activeDemo.value) activeDemo.value = ''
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
    <!-- 左侧品牌叙事区：大标题 + 价值点，纯展示，不参与交互 -->
    <aside class="login__intro">
      <div class="login__intro-top">
        <span class="login__intro-logo" aria-hidden="true">◈</span>
        <div>
          <p class="login__intro-name">智算云</p>
          <p class="login__intro-name-en">算力与数据中心运营管理平台</p>
        </div>
      </div>

      <div class="login__intro-body">
        <p class="login__intro-eyebrow">COMPUTE · SCHEDULE · OPERATE</p>
        <h1 class="login__intro-headline">
          让每一次算力调度<br />
          都有据可查。
        </h1>
        <p class="login__intro-desc">
          从资源纳管、配额分配到任务调度与告警闭环，把分散的算力运维流程沉淀为统一、可追溯的工作台。
        </p>
        <ul class="login__intro-points">
          <li>资源池与客户配额统一纳管，余量一目了然</li>
          <li>任务排队、优先级与能效数据实时可查</li>
          <li>智能助手辅助诊断，处置先开单、确认后执行</li>
        </ul>
      </div>

      <p class="login__intro-bottom">智算云运营平台 · 内部工作台</p>
    </aside>

    <!-- 右侧登录表单区 -->
    <main class="login__main">
      <div class="login__panel">
        <div class="login__brand">
          <p class="login__welcome">WELCOME BACK</p>
          <h2 class="login__title">登录工作台</h2>
          <p class="login__subtitle">继续处理今日的算力核查与任务。</p>
        </div>

        <el-form :model="form" :rules="rules" size="large" @submit.prevent>
          <el-form-item prop="username">
            <label class="login__label" for="login-username"><span>*</span> 用户名</label>
            <el-input
              id="login-username"
              v-model="form.username"
              :prefix-icon="User"
              placeholder="请输入账号"
              @input="onUserInput"
            />
          </el-form-item>
          <el-form-item prop="password">
            <label class="login__label" for="login-password"><span>*</span> 密码</label>
            <el-input
              id="login-password"
              v-model="form.password"
              type="password"
              show-password
              :prefix-icon="Lock"
              placeholder="请输入密码"
              @input="onUserInput"
              @keyup.enter="onSubmit"
            />
          </el-form-item>

          <!-- 演示账号：点击即填入账号与演示口令，再点下方按钮登录（仅本机演示用） -->
          <div class="login__demo">
            <p class="login__demo-hint">演示账号 · 点击自动填入</p>
            <div class="login__demo-grid">
              <button
                v-for="account in DEMO_ACCOUNTS"
                :key="account.username"
                type="button"
                class="login__demo-card"
                :class="{ 'is-active': activeDemo === account.username }"
                @click="fillDemo(account)"
              >
                <span class="login__demo-name">{{ account.label }}</span>
                <span class="login__demo-account">{{ account.username }}</span>
                <span class="login__demo-desc">{{ account.desc }}</span>
              </button>
            </div>
          </div>

          <el-button type="primary" class="login__submit" :loading="loading" @click="onSubmit">
            进入系统 <span aria-hidden="true">›</span>
          </el-button>
        </el-form>

        <div class="login__footer">
          <span class="login__footer-text">还没有账号？</span>
          <el-link type="primary" :underline="false" @click="openRegister">注册账号</el-link>
          <span class="login__footer-tip">（注册为平台客户，账号需管理员开通资源权限）</span>
        </div>
      </div>
    </main>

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
  min-height: 100vh;
  background: var(--acc-bg-page);
}

/* ---------- 左侧品牌叙事区 ---------- */
.login__intro {
  position: relative;
  display: flex;
  flex: 1 1 52%;
  flex-direction: column;
  justify-content: space-between;
  min-width: 0;
  padding: 40px clamp(32px, 5vw, 76px);
  overflow: hidden;
  color: #fff;
  background:
    radial-gradient(circle at 76% 78%, rgba(56, 189, 248, 0.18), transparent 45%),
    linear-gradient(150deg, #0b3b5c 0%, #0a4d68 48%, #0d6e75 100%);
}

.login__intro::after {
  position: absolute;
  right: -140px;
  bottom: -180px;
  width: 560px;
  height: 560px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  border-radius: 50%;
  box-shadow: 0 0 0 90px rgba(255, 255, 255, 0.025);
  content: '';
  pointer-events: none;
}

.login__intro-top,
.login__intro-body,
.login__intro-bottom {
  position: relative;
  z-index: 1;
}

.login__intro-top {
  display: flex;
  gap: 12px;
  align-items: center;
}

.login__intro-logo {
  display: grid;
  width: 40px;
  height: 40px;
  font-size: 22px;
  background: rgba(255, 255, 255, 0.14);
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 10px;
  place-items: center;
}

.login__intro-name {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  letter-spacing: 1px;
}

.login__intro-name-en {
  margin: 2px 0 0;
  font-size: 11px;
  color: rgba(255, 255, 255, 0.68);
}

.login__intro-body {
  max-width: 520px;
}

.login__intro-eyebrow {
  margin: 0 0 18px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 3px;
  color: rgba(255, 255, 255, 0.6);
}

.login__intro-headline {
  margin: 0;
  font-size: clamp(34px, 4vw, 56px);
  font-weight: 800;
  line-height: 1.22;
  letter-spacing: 1px;
}

.login__intro-desc {
  margin: 22px 0 0;
  font-size: 14px;
  line-height: 1.9;
  color: rgba(255, 255, 255, 0.78);
}

.login__intro-points {
  margin: 28px 0 0;
  padding: 0;
  list-style: none;
}

.login__intro-points li {
  position: relative;
  margin-top: 12px;
  padding-left: 18px;
  font-size: 13px;
  color: rgba(255, 255, 255, 0.88);
}

.login__intro-points li::before {
  position: absolute;
  top: 8px;
  left: 0;
  width: 5px;
  height: 5px;
  background: #7dd3fc;
  border-radius: 50%;
  content: '';
}

.login__intro-bottom {
  margin: 0;
  font-size: 11px;
  letter-spacing: 1px;
  color: rgba(255, 255, 255, 0.5);
}

/* ---------- 右侧登录表单区 ---------- */
.login__main {
  display: flex;
  flex: 1 1 48%;
  align-items: center;
  justify-content: center;
  min-width: 0;
  padding: 40px 32px;
}

.login__panel {
  width: 100%;
  max-width: 420px;
}

.login__welcome {
  margin: 0 0 6px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 2.5px;
  color: var(--acc-color-primary);
}

.login__title {
  margin: 0;
  font-size: 30px;
  font-weight: 700;
  color: var(--acc-text-primary);
}

.login__subtitle {
  margin: 8px 0 30px;
  font-size: 13px;
  color: var(--acc-text-secondary);
}

.login__label {
  display: block;
  margin-bottom: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--acc-text-regular);
}

.login__label span {
  margin-right: 2px;
  color: #f56c6c;
}

.login__demo {
  margin: 4px 0 22px;
}

.login__demo-hint {
  margin: 0 0 10px;
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.login__demo-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.login__demo-card {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 11px 12px;
  font-family: inherit;
  text-align: left;
  background: var(--acc-bg-card);
  border: 1px solid var(--acc-border-light);
  border-radius: 8px;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s, background 0.15s;
}

.login__demo-card:hover {
  border-color: var(--acc-color-primary);
}

.login__demo-card.is-active {
  background: rgba(22, 119, 255, 0.05);
  border-color: var(--acc-color-primary);
  box-shadow: 0 0 0 2px rgba(22, 119, 255, 0.1);
}

.login__demo-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--acc-text-primary);
}

.login__demo-account {
  font-size: 12px;
  color: var(--acc-color-primary);
}

.login__demo-desc {
  font-size: 11px;
  color: var(--acc-text-secondary);
}

.login__submit {
  width: 100%;
  height: 44px;
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 1px;
}

.login__footer {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: center;
  margin-top: 18px;
  font-size: 12px;
}

.login__footer-text {
  color: var(--acc-text-regular);
}

.login__footer-tip {
  width: 100%;
  color: var(--acc-text-secondary);
}

/* ---------- 窄屏：品牌区收起为顶部条 ---------- */
@media (max-width: 900px) {
  .login {
    flex-direction: column;
  }

  .login__intro {
    flex: none;
    padding: 24px 28px;
  }

  .login__intro-body,
  .login__intro-bottom {
    display: none;
  }

  .login__main {
    flex: 1;
    align-items: flex-start;
  }
}
</style>
