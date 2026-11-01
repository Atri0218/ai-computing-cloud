import { http } from './request'

/**
 * 报障工单接口：客户提交、列表回显、运维分诊转告警 / 驳回。
 *
 * 入参里没有 alert_type / level / device_id：那是 triage 那一刻由运维认定的三件事。
 * 分诊人由后端取当前登录用户，前端不传 handler_id。
 */
export const alertReportApi = {
  list(params) {
    return http.get('/alert-reports', params)
  },
  create(payload) {
    return http.post('/alert-reports', payload)
  },
  triage(id, payload) {
    return http.patch(`/alert-reports/${id}/triage`, payload)
  },
  reject(id, reason) {
    return http.patch(`/alert-reports/${id}/reject`, { reason })
  },
}
