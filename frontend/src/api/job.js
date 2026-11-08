import { http } from './request'

/** 任务调度：提交、队列、详情与取消 */
export const jobApi = {
  list(params) {
    return http.get('/jobs', params)
  },
  queue(params = {}) {
    return http.get('/jobs/queue', params)
  },
  /** 设计文档 3.3.1：返回分配到的池、开始时间与预估费用 */
  submit(payload) {
    return http.post('/jobs', payload)
  },
  detail(id) {
    return http.get(`/jobs/${id}`)
  },
  /**
   * 调度动作：手动推进单个任务的状态（queued -> running -> succeeded/failed）。
   * 后端 PATCH /jobs/{job_id}/status 需要 job:manage，且终态不可再流转。
   * 平时用不上：``AUTO_SCHEDULE=true`` 时提交即起调、到期自动结单，
   * 这里只留给运维纠偏（比如任务实际失败了要提前置 failed）。
   */
  updateStatus(id, status) {
    return http.patch(`/jobs/${id}/status`, { status })
  },
  /**
   * 立即跑一轮调度扫描（到期结单 + 排队起调），返回 {finished, started}。
   * 后台每 SCHEDULER_TICK_SECONDS 秒自动扫一次，这个入口用于不想等下一个周期的场合。
   */
  runScheduler() {
    return http.post('/jobs/scheduler/run')
  },
  cancel(id) {
    return http.post(`/jobs/${id}/cancel`)
  },
  hold(id, reason) {
    return http.post(`/jobs/${id}/hold`, { reason })
  },
  resume(id) {
    return http.post(`/jobs/${id}/resume`)
  },
}
