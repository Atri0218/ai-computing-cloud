/**
 * ECharts 按需加载：把 ~1MB 的图表库留给图表页，不进首屏。
 *
 * 实例本身不在这里持有——业务页一屏可能有折线+柱状两张图，
 * 模块级单例会让后挂载的图覆盖前一张，且任一组件卸载时 dispose 掉的是
 * 别人正在用的实例（表现为图表"点进去空白"或"切页面后整块消失"）。
 * 实例的生命周期归 useEcharts，按容器各持一份。
 */
let loader = null

export function loadEcharts() {
  // 缓存 promise：并发调用只会真正 import 一次
  loader ??= import('echarts')
  return loader
}
