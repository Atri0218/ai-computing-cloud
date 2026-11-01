/**
 * 枚举取值与中文文案的唯一来源。
 *
 * 值集严格对齐 app/schemas/*.py 与《设计文档》4.x 的列注释——
 * 视图层过去把选项硬编码在 <el-option> 里，出现了 device_type="cpu"、
 * status="online" 这类后端根本不认的取值（筛选永远查不出数据）。
 * 现在所有下拉、表格标签、标签色都从这里取，改口径只需改这一处。
 *
 * tagType 供 el-tag 使用：Element Plus 只认 primary/success/warning/danger/info。
 */

/** 把后端元组映射成 { code: 中文 } 的表，选项数组与标签色都由它派生 */
function toMeta(pairs) {
  const labels = {}
  for (const [code, label] of pairs) labels[code] = label
  return labels
}

/** 生成 el-select 需要的 [{ value, label }] */
export function toOptions(labels) {
  return Object.entries(labels).map(([value, label]) => ({ value, label }))
}

/** 取中文名：未知取值原样返回，避免列表出现空白单元格 */
export function labelOf(labels, code) {
  if (code === null || code === undefined || code === '') return '-'
  return labels[code] ?? String(code)
}

export const DEVICE_TYPES = toMeta([
  ['server', '服务器'],
  ['gpu', 'GPU 卡'],
  ['storage', '存储'],
  ['network', '网络设备'],
])

export const DEVICE_STATUSES = toMeta([
  ['idle', '空闲'],
  ['running', '运行'],
  ['fault', '故障'],
  ['maintenance', '维护'],
])

export const DEVICE_STATUS_TAGS = {
  idle: 'info',
  running: 'success',
  fault: 'danger',
  maintenance: 'warning',
}

export const METRIC_TYPES = toMeta([
  ['cpu', 'CPU'],
  ['gpu', 'GPU'],
  ['memory', '内存'],
  ['temp', '温度'],
])

export const POOL_TYPES = toMeta([
  ['gpu', 'GPU 池'],
  ['cpu', 'CPU 池'],
  ['hybrid', '混合池'],
])

export const POOL_STATUSES = toMeta([
  ['active', '启用'],
  ['disabled', '停用'],
])

export const JOB_TYPES = toMeta([
  ['training', '训练'],
  ['inference', '推理'],
  ['data', '数据作业'],
])

export const JOB_STATUSES = toMeta([
  ['queued', '排队中'],
  ['running', '运行中'],
  ['succeeded', '已完成'],
  ['failed', '已失败'],
  ['canceled', '已取消'],
])

export const JOB_STATUS_TAGS = {
  queued: 'info',
  running: 'primary',
  succeeded: 'success',
  failed: 'danger',
  canceled: 'warning',
}

/** 设计文档 4.4：1 低 / 2 中 / 3 高，数值越大越优先 */
export const JOB_PRIORITIES = { 1: '低', 2: '中', 3: '高' }

export const PRIORITY_OPTIONS = toOptions(JOB_PRIORITIES)

export const ALERT_TYPES = toMeta([
  ['temp', '温度越限'],
  ['load', '负载过高'],
  ['offline', '设备离线'],
  ['network', '网络异常'],
])

export const ALERT_LEVELS = toMeta([
  ['info', '提示'],
  ['warning', '一般'],
  ['critical', '严重'],
])

export const ALERT_LEVEL_TAGS = {
  info: 'info',
  warning: 'warning',
  critical: 'danger',
}

export const ALERT_STATUSES = toMeta([
  ['open', '未处理'],
  ['resolved', '已闭环'],
])

/** 报障工单自己的状态机，与后端 schemas/alert_report.py 的 ReportStatus 一致 */
export const REPORT_STATUSES = toMeta([
  ['pending', '待分诊'],
  ['triaged', '已转告警'],
  ['rejected', '已驳回'],
])

export const REPORT_STATUS_TAGS = {
  pending: 'warning',
  triaged: 'primary',
  rejected: 'info',
}

export const BILLING_TYPES = toMeta([
  ['hourly', '包时'],
  ['metered', '按量'],
  ['package', '套餐'],
])

export const ORDER_STATUSES = toMeta([
  ['unpaid', '待支付'],
  ['paid', '已支付'],
  ['settled', '已结算'],
])

export const ORDER_STATUS_TAGS = {
  unpaid: 'danger',
  paid: 'warning',
  settled: 'success',
}

/** 订单来源：任务提交自动出单并预付的单已经没有"待支付"这一步，不再给支付按钮 */
export const ORDER_SOURCES = toMeta([
  ['manual', '后台补录'],
  ['job_prepay', '任务预付'],
])

/** 钱包流水类型，与后端 schemas/wallet.py 的 WalletTxnKind 一致 */
export const WALLET_TXN_KINDS = toMeta([
  ['recharge', '充值'],
  ['pay', '支付'],
  ['refund', '退差额'],
])

export const WALLET_TXN_KIND_TAGS = {
  recharge: 'success',
  pay: 'warning',
  refund: 'primary',
}

/** 知识库台账状态机，与后端 schemas/kb.py 的 KbDocStatus 一致：pending→processing→ready，任一步异常→failed */
export const KB_DOC_STATUSES = toMeta([
  ['pending', '待处理'],
  ['processing', '入库中'],
  ['ready', '已就绪'],
  ['failed', '入库失败'],
])

export const KB_DOC_STATUS_TAGS = {
  pending: 'info',
  processing: 'primary',
  ready: 'success',
  failed: 'danger',
}

/** 评估题类型，与后端 services/kb_eval.py 的 _QUESTION_KIND_LABELS 同一套文案 */
export const KB_EVAL_KINDS = toMeta([
  ['direct', '直接回答'],
  ['paraphrase', '同义改写'],
  ['uncovered', '资料未覆盖'],
])

/** 关键词命中口径，与后端 schemas/kb.py 的 KbEvalExpectMode 一致 */
export const KB_EVAL_EXPECT_MODES = toMeta([
  ['any', '任一命中'],
  ['all', '全部命中'],
])

export const USER_ROLES = toMeta([
  ['admin', '平台管理员'],
  ['operator', '运维工程师'],
  ['scheduler', '调度员'],
  ['customer', '客户'],
])

export const USER_STATUSES = toMeta([
  ['enabled', '正常'],
  ['disabled', '停用'],
])

/** 终态任务不可再取消/流转，与后端 schemas/job.py FINAL_STATUSES 一致 */
export const JOB_FINAL_STATUSES = ['succeeded', 'failed', 'canceled']

/** 可主动取消的任务状态，与后端 CANCELABLE_STATUSES 一致 */
export const JOB_CANCELABLE_STATUSES = ['queued', 'running']
