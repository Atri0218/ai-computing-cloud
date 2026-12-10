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

let reqSeq = 0

/**
 * 给每条请求分配一个稳定 id（401 续期重放会复用同一个 config，所以 id 也复用）。
 * 全局 loading 用 id 记账而不是计数器：重复收尾不会误扣别人的请求，
 * 也不会因为漏扣一次就把整个界面永久锁在遮罩下面。
 */
function reqIdOf(config) {
  if (!config.__reqId) {
    reqSeq += 1
    config.__reqId = reqSeq
  }
  return config.__reqId
}

service.interceptors.request.use(
  (config) => {
    // 全局 loading：按请求 id 记账，避免并发请求互相覆盖导致 loading 提前消失
    useAppStore().startRequest(reqIdOf(config))
    const token = getToken()
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => {
    useAppStore().endRequest(error?.config?.__reqId)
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
    // 无论成功失败都要收尾，保证 loading 记账配对
    const finish = () => {
      useAppStore().endRequest(response.config?.__reqId)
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
    useAppStore().endRequest(error.config?.__reqId)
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

/**
 * SSE 流式 POST（对话助手逐字回答用）。
 *
 * 为什么不能用 EventSource：它带不了 Authorization 头，而这里的 access token 就在头里
 * （平台不是 cookie 会话）。所以自己用 fetch + ReadableStream 读，并在这里补完
 * 401 静默续期重放、把错误信封拆成一句可读文案 —— 与 axios 拦截器同一套口径，
 * 否则流式接口会在 token 到期那天变成"每次都得重新登录"。
 *
 * 失败一律 reject，文案就是该显示给用户的那句；这一层不弹 toast：
 * 流式路上有两个失败来源（HTTP 错误、流内 error 事件），层里弹一次、
 * 调用方再弹一次就会出现同一句话顶两遍。
 *
 * resolve 的是 `done` 事件的数据（闸门清洗并落库后的定稿）；
 * onEvent 收到 done/error 之外的事件（目前只有 delta 正文增量）。
 */
export async function streamPost(url, data, { onEvent, signal } = {}) {
  const send = () =>
    fetch(`${baseURL}${url}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        ...(getToken() ? { Authorization: `Bearer ${getToken()}` } : {}),
      },
      body: JSON.stringify(data),
      signal,
    })

  let response = await send()
  if (response.status === 401) {
    try {
      await refreshAccessToken()
    } catch {
      ElMessage.error('登录已失效，请重新登录')
      dropSessionAndRedirect()
      throw new Error('登录已失效，请重新登录')
    }
    response = await send()
  }
  if (!response.ok) throw new Error(await readErrorMessage(response))
  if (!response.body) throw new Error('浏览器未提供流式响应体，无法逐字显示')

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  const state = { result: null, failure: null }
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (value) buffer += decoder.decode(value, { stream: true })
    if (done) break
    let index = buffer.indexOf('\n\n')
    while (index !== -1) {
      readFrame(buffer.slice(0, index))
      buffer = buffer.slice(index + 2)
      if (state.failure) break
      index = buffer.indexOf('\n\n')
    }
    if (state.failure) {
      // 服务端已经报了错，后面不会再有正文：主动关掉响应体，别让连接挂着
      await reader.cancel()
      throw state.failure
    }
  }
  buffer += decoder.decode()
  if (buffer.trim()) readFrame(buffer)
  if (state.failure) throw state.failure
  if (!state.result) {
    // 流断了却没收到 done：答案只生成了一半，半截话不能当结论显示
    throw new Error('回答中断，本轮没有落库，请重新提问')
  }
  return state.result

  function readFrame(frame) {
    const lines = frame.split('\n')
    const head = lines.find((line) => line.startsWith('event:'))
    const name = (head ? head.slice(6) : 'message').trim()
    const payload = lines
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n')
    if (!payload) return
    let event
    try {
      event = JSON.parse(payload)
    } catch {
      state.failure = new Error('回答数据异常，本轮没有落库，请重新提问')
      return
    }
    if (name === 'done') state.result = event
    else if (name === 'error') state.failure = new Error(event.message || '回答失败，请稍后重试')
    else onEvent?.(name, event)
  }
}

/** 与拦截器同一套取值口径：有信封读 message，没信封（网关/未捕获异常）给兜底文案。 */
async function readErrorMessage(response) {
  let message = ''
  try {
    message = (await response.json())?.message ?? ''
  } catch {
    /* 非 JSON 错误体：网关或未捕获异常，只能按状态码说 */
  }
  if (message) return message
  if (response.status === 401) return '登录已失效，请重新登录'
  if (response.status >= 500) return '服务异常，请稍后重试'
  return `请求失败（${response.status}）`
}
