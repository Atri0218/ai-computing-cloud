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
  allocate(payload) {
    return http.post('/pools/quota', payload)
  },
  utilization() {
    return http.get('/pools/utilization')
  },
}
