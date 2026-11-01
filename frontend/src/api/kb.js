import { http } from './request'

/**
 * 知识库接口：文档台账、分块预览、入库/删除、评估跑批、用例维护与人工评价。
 *
 * 入库要单独给超时：一次请求要把整篇文档切块、逐块调本地 Ollama 向量化再写 Chroma，
 * 大文件必然超过全局 20s。不能为此放大全局超时——那会让所有接口一起失去保护。
 *
 * 评估是"发起 + 轮询"而不是一个同步接口：跑完 10 题带生成要 40–70 秒，
 * 同步等只会在前端先超时，而后端的任务还在继续花钱。
 */
const INGEST_TIMEOUT_MS = 180_000
/** 10009 = 内容与库里另一篇逐字节相同。两个入库入口都把它留给调用方弹决策框处理 */
const CONFLICT_CODE = 10009

export const kbApi = {
  /** 体检面板：台账统计 + 向量库状态 + 嵌入/生成端可达性 */
  stats() {
    return http.get('/kb/stats')
  },
  listDocuments(params) {
    return http.get('/kb/documents', params)
  },
  /** 分块正文（t_kb_chunk）与向量库条数——人工核对切块质量、看三处有没有漂移 */
  chunks(id) {
    return http.get(`/kb/documents/${id}/chunks`)
  },
  /** 按服务器绝对路径入库（大文件先在服务器上备好） */
  ingest(payload) {
    return http.post('/kb/documents', payload, {
      timeout: INGEST_TIMEOUT_MS,
      silentCodes: [CONFLICT_CODE],
    })
  },
  /** onConflict：error 拒绝 / skip 沿用旧记录 / overwrite 覆盖旧记录（后端默认 error） */
  upload(file, onConflict) {
    const form = new FormData()
    form.append('file', file)
    if (onConflict) form.append('on_conflict', onConflict)
    return http.post('/kb/documents/upload', form, {
      timeout: INGEST_TIMEOUT_MS,
      headers: { 'Content-Type': 'multipart/form-data' },
      silentCodes: [CONFLICT_CODE],
    })
  },
  remove(id) {
    return http.delete(`/kb/documents/${id}`)
  },
  /** 按台账原路径重灌：改了分块口径或语料正文之后，存量向量不会自己变 */
  reprocess(id) {
    return http.post(`/kb/documents/${id}/reprocess`, undefined, { timeout: INGEST_TIMEOUT_MS })
  },
  startEvaluation(payload) {
    return http.post('/kb/evaluate', payload)
  },
  listEvaluations(params) {
    return http.get('/kb/evaluate', params)
  },
  evaluation(runId) {
    return http.get(`/kb/evaluate/${runId}`)
  },
  // ------------------------------ 评估用例与人工评价 ------------------------------
  /** 用例是按建号顺序出题的，跑批就照这个顺序，所以列表不给分页：一屏看完才知道会考什么 */
  evalCases(params) {
    return http.get('/kb/eval/cases', params)
  },
  createEvalCase(payload) {
    return http.post('/kb/eval/cases', payload)
  },
  /** 整体替换一道题。题号带上但改不得：后端会用 10002 说明为什么 */
  updateEvalCase(id, payload) {
    return http.put(`/kb/eval/cases/${id}`, payload)
  },
  deleteEvalCase(id) {
    return http.delete(`/kb/eval/cases/${id}`)
  },
  /**
   * 回填人工评价（review_ok 传 null 表示撤销、退回待评）。
   *
   * 返回值只有这一题：后端会顺手重算那一次的指标与报表，所以调用方拿到成功
   * 必须重新取整份 run 快照，只把本地这一行改掉会让页面上的命中率停在评价前的数字。
   */
  reviewEvalItem(itemId, payload) {
    return http.put(`/kb/eval/items/${itemId}/review`, payload)
  },
  compareEvaluations(left, right) {
    return http.get('/kb/eval/compare', { left, right })
  },
}
