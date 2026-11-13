import { http, streamPost } from './request'

/** 业务智能体 API。Agent 一次执行可能跨越多次外部工具，单独放宽超时。 */
export const agentApi = {
  catalog() {
    return http.get('/agents/catalog')
  },
  async run(agentKey, data) {
    return http.post(`/agents/${agentKey}/runs`, data, { timeout: 200_000 })
  },
  streamRun(agentKey, data, handlers) {
    return streamPost(`/agents/${agentKey}/runs/stream`, data, handlers)
  },
  listRuns(params) {
    return http.get('/agents/runs', params)
  },
  getRun(id) {
    return http.get(`/agents/runs/${id}`)
  },
  pendingActions() {
    return http.get('/agent-actions/pending')
  },
  actions(params) {
    return http.get('/agent-actions', params)
  },
  confirmAction(id, actionNo) {
    return http.post(`/agent-actions/${id}/confirm`, {
      action_no: actionNo,
      confirm: true,
    })
  },
  rejectAction(id, actionNo) {
    return http.post(`/agent-actions/${id}/reject`, { action_no: actionNo })
  },
  downloadActionDocument(id) {
    return http.get(`/agent-actions/${id}/document.md`, undefined, { responseType: 'blob' })
  },
}
