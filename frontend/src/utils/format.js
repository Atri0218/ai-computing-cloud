/** 展示层格式化工具：金额、百分比、日期，统一入口避免各页面写法不一 */

/** 金额格式化（分位 + 固定两位小数） */
export function formatAmount(value) {
  if (value === null || value === undefined || value === '') return '-'
  return Number(value).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

/** 百分比格式化（后端已返回 0-100 的数值；Decimal 经 JSON 序列化成字符串，这里统一 Number） */
export function formatPercent(value, digits = 2) {
  if (value === null || value === undefined || value === '') return '-'
  return `${Number(value).toFixed(digits)}%`
}

/** 日期时间格式化：YYYY-MM-DD HH:mm:ss */
export function formatDateTime(value) {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '-'
  const pad = (n) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

/** 秒转可读时长（队列等待时间） */
export function formatDuration(seconds) {
  const value = Number(seconds) || 0
  if (value < 60) return `${value} 秒`
  if (value < 3600) return `${Math.floor(value / 60)} 分钟`
  return `${Math.floor(value / 3600)} 小时 ${Math.floor((value % 3600) / 60)} 分钟`
}
