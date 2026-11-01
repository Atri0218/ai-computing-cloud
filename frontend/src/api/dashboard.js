import { http } from './request'

export const dashboardApi = {
  /** 大屏首屏聚合：一次请求拿齐，避免多请求抖动 */
  overview() {
    return http.get('/dashboard/overview')
  },
}
