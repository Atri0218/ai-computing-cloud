import axios from 'axios'
import { ElMessage } from 'element-plus'

import { useAppStore } from '@/stores/app'
import { clearToken, getRefreshToken, getToken, setToken } from '@/utils/storage'

const baseURL = import.meta.env.VITE_API_BASE_URL ?? '/api/v1'

/**
 * 单例 Axios：拦截器、默认头、超时策略只配置一次，避免各模块行为不一致。
 * 这里只 import app store（不 import user store），从而避免
 * request -> user store -> api -> request 的循环依赖。
 */
const service = axios.create({
  baseURL,
  timeout: 20_000,
  headers: { 'Content-Type': 'application/json' },
})

function redirectToLogin() {
  // 直接跳转而不用 router：避免 request 层反向依赖 router 造成循环
  if (!window.location.pathname.startsWith('/login')) {
    window.location.replace('/login')
  }
}

function dropSessionAndRedirect() {
  clearToken()
  redirectToLogin()
}

service.interceptors.request.use(
  (config) => {
    // 全局 loading：用计数器而非布尔，避免并发请求互相覆盖导致 loading 提前消失
    useAppStore().startRequest()
    const token = getToken()
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => {
    useAppStore().endRequest()
    return Promise.reject(error)
  },
)

/**
 * access token 过期后的续期。
 *
 * 设计文档 3.2 给了 POST /auth/refresh，但前端此前只把 refresh_token 存进
 * localStorage 却从没用过——token 一到期就只能被踢回登录页重输密码。
 *
 * 要点：
 * 1. 用裸 axios 发续期请求，绕开上面的拦截器，否则 loading 计数会多扣一次、
 *    且续期请求自己 401 时会无限递归；
 * 2. 并发请求共享同一个 promise（refreshPromise），避免 5 个请求同时打到
 *    /auth/refresh 触发 5 次轮换、把后面的 refresh_token 作废。
 */
let refreshPromise = null

function refreshAccessToken() {
  const refreshToken = getRefreshToken()
  if (!refreshToken) return Promise.reject(new Error('没有可用的 refresh_token'))

  refreshPromise ??= axios
    .post(`${baseURL}/auth/refresh`, { refresh_token: refreshToken })
    .then((response) => {
      // 裸实例不走拆信封的拦截器，所以要自己剥一层
      const body = response.data
      const tokens = body && body.data !== undefined ? body.data : body
      if (!tokens || typeof tokens.access_token !== 'string' || !tokens.access_token) {
        throw new TypeError('续期响应缺少 access_token')
      }
      setToken(tokens.access_token, tokens.refresh_token)
      return tokens.access_token
    })
    .finally(() => {
      refreshPromise = null
    })

  return refreshPromise
}

/**
 * 判断是否是"再续期一次也没用"的请求，防止续期接口自身 401 造成死循环。
 * logout 也在这里：它 401 说明会话本来就死了，若走续期会先换出一对新 token
 * 写进 localStorage，再把它们的版本号作废，留下一对必死的残留。
 */
function isAuthEndpoint(url) {
  const path = String(url ?? '')
  return (
    path.includes('/auth/login') ||
    path.includes('/auth/refresh') ||
    path.includes('/auth/logout')
  )
}

service.interceptors.response.use(
  (response) => {
    // 无论成功失败都要收尾，保证 loading 计数配对
    const finish = () => {
      useAppStore().endRequest()
      return response
    }

    const body = response.data
    // 非信封结构（文件下载等）原样放行
    if (!body || typeof body !== 'object' || !('code' in body)) {
      return finish()
    }
    if (body.code === 0) {
      // 把 data 提升为 response.data；调用方通过 http.xxx 再取一次 data
      response.data = body.data
      return finish()
    }

    finish()
    ElMessage.error(body.message || '请求失败')
    if (body.code === 401) dropSessionAndRedirect()
    // 业务错误必须 reject，否则组件会拿着错误数据继续往下走
    return Promise.reject(new Error(body.message || '请求失败'))
  },
  async (error) => {
    useAppStore().endRequest()
    const status = error.response?.status
    const config = error.config

    // token 过期：静默续期后重放原请求，只有续期也失败才要求重新登录
    if (status === 401 && config && !config._retried && !isAuthEndpoint(config.url)) {
      config._retried = true
      try {
        const accessToken = await refreshAccessToken()
        config.headers.Authorization = `Bearer ${accessToken}`
        return await service.request(config)
      } catch {
        /* 落到下面统一处理 */
      }
    }

    const message = error.response?.data?.message ?? error.message ?? '网络异常'

    // 调用方在 config.silentCodes 里点名的业务码不再顶红色 Toast：
    // 「内容重复」这类冲突是要由调用方弹决策框的，同一件事说两遍会让人以为
    // 先弹的错误和后弹的对话框是两个问题。401 续期那条路不受影响。
    const envelope = error.response?.data
    const businessCode =
      envelope && typeof envelope === 'object' && 'code' in envelope ? envelope.code : undefined
    const silent = Array.isArray(config?.silentCodes) && config.silentCodes.includes(businessCode)

    if (silent) {
      return Promise.reject(error)
    }

    if (status === 401 && isAuthEndpoint(config?.url)) {
      // 登录/续期接口自己 401，说的是"账号或密码不对"，不是"会话过期"。
      // 统一提示"登录已失效"会把真实原因盖掉，让人以为是 token 问题。
      ElMessage.error(message)
    } else if (status === 401) {
      ElMessage.error('登录已失效，请重新登录')
      dropSessionAndRedirect()
    } else if (status === 403) {
      ElMessage.error('没有访问该资源的权限')
    } else if (status && status >= 500) {
      // 5xx 分两种：网关或未捕获异常没有信封体，只能给一句通用提示；
      // 依赖外部服务的接口（知识库检索撞上 Ollama 没启动）后端已经写清了可操作的原因，
      // 一律盖成"服务异常"就把线索抹掉了。
      const serverMessage = error.response?.data?.message
      ElMessage.error(
        typeof serverMessage === 'string' && serverMessage ? serverMessage : '服务异常，请稍后重试',
      )
    } else {
      ElMessage.error(message)
    }
    return Promise.reject(error)
  },
)

/**
 * 对外暴露的极简请求方法。
 *
 * 关键设计（踩坑记录）：拦截器只负责把 response.data 换成信封里的 data，
 * **不会**替调用方拆掉 response —— axios 响应拦截器的返回值就是 Promise 的解决值，
 * 而拦截器这里返回的是「响应对象」本身。
 * 早期版本直接 `return service.post(...)`，调用方于是拿到整个 AxiosResponse，
 * `tokens.access_token` 为 undefined，token 被写成字符串 "undefined"，
 * 表现为“登录成功但紧接着 401 登录已失效”。
 * 所以这里统一 `await ... 再取 res.data` 显式拿到业务数据。
 */
export const http = {
  async get(url, params, config) {
    const res = await service.get(url, { params, ...config })
    return res.data
  },
  async post(url, data, config) {
    const res = await service.post(url, data, config)
    return res.data
  },
  /** 整体替换（评估用例就是 PUT：入参与表结构同形，题号也在里面，改号由后端拒绝） */
  async put(url, data, config) {
    const res = await service.put(url, data, config)
    return res.data
  },
  async patch(url, data, config) {
    const res = await service.patch(url, data, config)
    return res.data
  },
  async delete(url, config) {
    const res = await service.delete(url, config)
    return res.data
  },
}

export default service
