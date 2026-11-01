import { http } from './request'

/** 系统管理：用户台账。机构档案见 org.js，这里的 org_id 是成员归属的落点 */
export const userApi = {
  list(params) {
    return http.get('/users', params)
  },
  /** 客户下拉（id + 展示名）：建订单、分配配额、筛账单共用，不含手机号 */
  customerOptions() {
    return http.get('/users/customer-options')
  },
  create(payload) {
    return http.post('/users', payload)
  },
  update(id, payload) {
    return http.patch(`/users/${id}`, payload)
  },
  remove(id) {
    return http.delete(`/users/${id}`)
  },
}
