import { http } from './request'

/** 资源池：台账 CRUD、配额分配、利用率监控 */
export const poolApi = {
  list(params) {
    return http.get('/pools', params)
  },
  create(payload) {
    return http.post('/pools', payload)
  },
  update(id, payload) {
    return http.patch(`/pools/${id}`, payload)
  },
  remove(id) {
    return http.delete(`/pools/${id}`)
  },
  /**
   * 配额：一行 = 某客户在某池的算力上限。
   * 注意 allocate 不再改池的 used_gpu——它是"设上限"，不是"扣余量"。
   */
  quotaList(params) {
    return http.get('/pools/quota', params)
  },
  allocateQuota(payload) {
    return http.post('/pools/quota', payload)
  },
  updateQuota(id, payload) {
    return http.patch(`/pools/quota/${id}`, payload)
  },
  removeQuota(id) {
    return http.delete(`/pools/quota/${id}`)
  },
  utilization() {
    return http.get('/pools/utilization')
  },
}
