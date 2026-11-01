import { http } from './request'

/**
 * 认证相关接口（组件层禁止直接写 axios，统一走这里）。
 * 续期不在这里暴露：/auth/refresh 由 request.js 的 401 拦截器静默调用，
 * 页面不该、也没有理由自己决定什么时候换 token。
 */
export const authApi = {
  login(payload) {
    return http.post('/auth/login', payload)
  },
  /** 客户自助注册：后端直接返回 token，前端免二次登录 */
  register(payload) {
    return http.post('/auth/register', payload)
  },
  me() {
    return http.get('/auth/me')
  },
  /** 登出：后端自增 token 版本号，让已签发的 token 立即失效。401 时由拦截器兜底，调用方不必特判 */
  logout() {
    return http.post('/auth/logout')
  },
}
