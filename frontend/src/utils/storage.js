/**
 * Token 存储封装。
 * 为什么用 localStorage 而不是 Pinia 持久化插件：
 * 1. 刷新页面后 token 必须立即可用（路由守卫在 store 初始化前就会读）；
 * 2. 关注点分离：storage 只管存取，状态同步交给 store。
 */
const ACCESS_TOKEN_KEY = 'acc_access_token'
const REFRESH_TOKEN_KEY = 'acc_refresh_token'
const USER_KEY = 'acc_user'

export function getToken() {
  return localStorage.getItem(ACCESS_TOKEN_KEY) ?? ''
}

export function setToken(accessToken, refreshToken) {
  // 兜底防护：localStorage.setItem(key, undefined) 会存入字符串 "undefined"，
  // 之后所有请求都会带着 Bearer undefined 被服务端 401。宁可报错也不要写脏数据。
  if (typeof accessToken !== 'string' || accessToken === '' || accessToken === 'undefined') {
    throw new TypeError(`拒绝写入无效的 access_token: ${String(accessToken)}`)
  }
  localStorage.setItem(ACCESS_TOKEN_KEY, accessToken)
  localStorage.setItem(REFRESH_TOKEN_KEY, refreshToken)
}

export function getRefreshToken() {
  return localStorage.getItem(REFRESH_TOKEN_KEY) ?? ''
}

export function clearToken() {
  localStorage.removeItem(ACCESS_TOKEN_KEY)
  localStorage.removeItem(REFRESH_TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export function cacheUser(user) {
  localStorage.setItem(USER_KEY, JSON.stringify(user))
}

export function readCachedUser() {
  const raw = localStorage.getItem(USER_KEY)
  if (!raw) return null
  try {
    return JSON.parse(raw)
  } catch {
    // 缓存损坏时静默清理，避免解析异常导致白屏
    localStorage.removeItem(USER_KEY)
    return null
  }
}
