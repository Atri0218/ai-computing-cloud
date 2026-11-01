import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { authApi } from '@/api'
import { cacheUser, clearToken, getToken, readCachedUser, setToken } from '@/utils/storage'

export const useUserStore = defineStore('user', () => {
  const token = ref(getToken())
  const profile = ref(readCachedUser())

  const isLogin = computed(() => Boolean(token.value))
  const role = computed(() => profile.value?.role ?? null)
  /**
   * 当前账号能用的权限码：由 ``GET /auth/me`` 下发，数据源是后端的 t_role_permission。
   * 这里曾经写过一份 role→码 的镜像常量，改矩阵要动三处代码、重启两个服务才能生效，
   * 而且镜像和真矩阵漂移过一次（客户多出一个看不见的入口）。镜像删掉之后，
   * 管理员在角色管理页勾选保存，下一个请求就已经按新矩阵鉴权了。
   */
  const permissions = computed(() => profile.value?.permissions ?? [])
  /**
   * 本次页面加载有没有用服务端数据覆盖过 localStorage 缓存。
   * 缓存里的 permissions 是"上一次登录那一刻"的矩阵，管理员改了授权之后它是错的，
   * 所以路由守卫在第一次导航前会先向 /auth/me 核对一次（见 router 守卫）。
   */
  const profileVerified = ref(false)

  /** 登录：拿 token -> 拉取用户信息（权限判断依赖 role） */
  async function login(payload) {
    const tokens = await authApi.login(payload)
    await loginWithToken(tokens)
  }

  /** 注册即登录：后端 register 直接返回 token，复用同一套初始化流程 */
  async function register(payload) {
    const tokens = await authApi.register(payload)
    await loginWithToken(tokens)
  }

  /**
   * 写入 token 并加载用户信息。
   * 抽成独立方法的原因：登录、注册、后续的 SSO / 验证码登录都要走同一套流程。
   */
  async function loginWithToken(tokens) {
    // 防御性校验：曾经因为 http 层返回了整个 AxiosResponse，导致 access_token 为 undefined
    // 并被当成字符串 "undefined" 写进 localStorage，最终所有请求 401。
    // 这里直接 fail fast，把问题暴露在登录那一刻，而不是变成难以定位的 401。
    if (!tokens || typeof tokens.access_token !== 'string' || !tokens.access_token) {
      throw new Error('登录响应缺少 access_token，请联系管理员')
    }
    setToken(tokens.access_token, tokens.refresh_token)
    token.value = tokens.access_token
    await fetchProfile()
  }

  async function fetchProfile() {
    profile.value = await authApi.me()
    cacheUser(profile.value)
    profileVerified.value = true
  }

  function hasPermission(code) {
    // 未声明 permission 的路由只需登录即可访问
    if (!code) return true
    return permissions.value.includes(code)
  }

  function logout() {
    clearToken()
    token.value = ''
    profile.value = null
    profileVerified.value = false
  }

  return {
    token,
    profile,
    isLogin,
    role,
    permissions,
    profileVerified,
    login,
    register,
    loginWithToken,
    fetchProfile,
    hasPermission,
    logout,
  }
})
