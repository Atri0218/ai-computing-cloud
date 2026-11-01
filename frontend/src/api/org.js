import { http } from './request'

/**
 * 系统管理：机构档案。
 * 列表不分页且带 member_count，机构下拉（用户表单）和机构管理页共用这一个接口。
 * 成员归属本身记在用户的 org_id 上，改人属于哪个机构走 userApi.update。
 */
export const orgApi = {
  list(params) {
    return http.get('/orgs', params)
  },
  create(payload) {
    return http.post('/orgs', payload)
  },
  update(id, payload) {
    return http.patch(`/orgs/${id}`, payload)
  },
  remove(id) {
    return http.delete(`/orgs/${id}`)
  },
}
