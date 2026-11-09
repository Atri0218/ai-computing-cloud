import { http } from './request'

export const logApi = {
  audit(params) {
    return http.get('/system/logs/audit', params)
  },
  system(params) {
    return http.get('/system/logs/system', params)
  },
}
