import { http } from './request'

/** 绿色能效：PUE、能耗对比、碳排核算 */
export const energyApi = {
  /** 设计文档 3.2：GET /energy/pue?date=，单日读数 + 近 N 天趋势 */
  pue(targetDate, trendDays = 30) {
    return http.get('/energy/pue', { date: targetDate, trend_days: trendDays })
  },
  metrics(start, end) {
    return http.get('/energy/metrics', { start, end })
  },
  pueTrend(days = 30) {
    return http.get('/energy/pue-trend', { days })
  },
  carbon(year) {
    return http.get('/energy/carbon', { year })
  },
}
