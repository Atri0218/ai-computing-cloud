import { http } from './request'

/** 告警接口：查询、统计与闭环处理 */
export const alertApi = {
  list(params) {
    return http.get('/alerts', params)
  },
  stats() {
    return http.get('/alerts/stats')
  },
  /**
   * 闭环告警。处理人由后端取当前登录用户，前端不传 handler_id。
   * 也没有 remark：t_alert（设计文档 4.8）没有备注列，
   * 后端 AlertHandleIn 已删掉该字段，多发一次只会被拒。
   */
  handle(id, status) {
    return http.patch(`/alerts/${id}/handle`, { status })
  },
}
