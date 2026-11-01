import { http } from './request'

/**
 * 对话助手接口：会话增删改查 + 历史消息 + 提问。
 *
 * 提问要给单独的超时：一轮要走完"检索 + qwen-plus 生成"，后端 LLM_TIMEOUT_SECONDS=120，
 * 全局 20s 会先掐断连接——那次请求其实已经发出并计费，界面却显示失败，
 * 用户重问就是第二笔钱。前端宁可多等 10 秒。
 */
const ASK_TIMEOUT_MS = 130_000

export const chatApi = {
  listSessions(params) {
    return http.get('/chat/sessions', params)
  },
  createSession(data = {}) {
    return http.post('/chat/sessions', data)
  },
  rename(id, title) {
    return http.patch(`/chat/sessions/${id}`, { title })
  },
  remove(id) {
    return http.delete(`/chat/sessions/${id}`)
  },
  /** 历史消息按 id 正序分页；首屏要看最近的一页，所以由调用方算末页码 */
  listMessages(id, params) {
    return http.get(`/chat/sessions/${id}/messages`, params)
  },
  ask(id, data) {
    return http.post(`/chat/sessions/${id}/messages`, data, { timeout: ASK_TIMEOUT_MS })
  },
}
