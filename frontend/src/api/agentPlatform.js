import { http } from './request'

export const agentPlatformApi = {
  listModels() {
    return http.get('/agent-platform/model-services')
  },
  createModel(data) {
    return http.post('/agent-platform/model-services', data)
  },
  updateModel(id, data) {
    return http.patch(`/agent-platform/model-services/${id}`, data)
  },
  removeModel(id) {
    return http.delete(`/agent-platform/model-services/${id}`)
  },
  testModel(id) {
    return http.post(`/agent-platform/model-services/${id}/test`, {}, { timeout: 60_000 })
  },
  setDefault(id) {
    return http.post(`/agent-platform/model-services/${id}/default`, {})
  },
  importQwenFromEnv() {
    return http.post('/agent-platform/model-services/from-env', {})
  },
  listAgentConfigs() {
    return http.get('/agent-platform/agent-configs')
  },
  updateAgentConfig(agentKey, data) {
    return http.put(`/agent-platform/agent-configs/${agentKey}`, data)
  },
}
