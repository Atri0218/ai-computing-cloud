import { http, streamPost } from './request'

/**
 * 对话助手接口：会话增删改查 + 历史消息 + 提问。
 *
 * 提问走 SSE 流式，逐字下发。这里不再有超时：一轮要走完「改写 + 检索 + 生成」，
 * 后端 LLM_TIMEOUT_SECONDS=120，而 axios 那层的全局 20s 会先掐断连接——
 * 那次请求其实已经发出并计费，界面却显示失败，用户重问就是第二笔钱。
 * 改成流式之后连接是服务端生成完才关的，浏览器这边不需要一个更长的死超时；
 * 要中止由用户按「停止生成」，或者删掉那个会话，切换页面不会断流（见 stores/chatStream）。
 */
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
  /**
   * 提问：onEvent(name, data) 收到 delta（正文增量），
   * Promise 在 done 事件时兑现整轮结果（闸门清洗并落库后的定稿），失败时 reject。
   */
  askStream(id, data, handlers) {
    return streamPost(`/chat/sessions/${id}/messages`, data, handlers)
  },
}
