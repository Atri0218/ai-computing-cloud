import { http } from './request'

/** 设备管理：台账、机柜、指标采集与实时状态 */
export const deviceApi = {
  list(params) {
    return http.get('/devices', params)
  },
  create(payload) {
    return http.post('/devices', payload)
  },
  update(id, payload) {
    return http.patch(`/devices/${id}`, payload)
  },
  remove(id) {
    return http.delete(`/devices/${id}`)
  },
  rack(rackId) {
    return http.get(`/devices/rack/${rackId}`)
  },
  metrics(id, metricType, limit = 100) {
    return http.get(`/devices/${id}/metrics`, { metric_type: metricType, limit })
  },
  /** 设计文档 3.2：GET /devices/{id}/status，状态 + 最新读数 + 最近序列 + 未闭环告警数 */
  status(id, recent = 20) {
    return http.get(`/devices/${id}/status`, { recent })
  },
}
