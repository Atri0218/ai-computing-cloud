import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { loadEcharts } from '@/utils/echarts'

/**
 * ECharts 生命周期 composable：统一 init / setOption / resize / dispose。
 *
 * 为什么抽 composable 而不是每个页面各自 new echarts：
 * 1. dispose 是最容易漏写的一步，漏了会内存泄漏；
 * 2. 大屏/看板图表尺寸随容器变化，用 ResizeObserver 自适应；
 * 3. Option 变化后自动重绘，页面里少写一堆 watch。
 *
 * 实例保存在调用方的闭包里，一张图一份。之前的版本把实例放在 utils 的模块级
 * 变量上，同页第二张图 init 时会顶掉第一张，且任一图表组件卸载都会 dispose
 * 掉「当前那一个」——切页后留下的那张图直接空白。
 *
 * @param option Ref 形式的图表配置，或返回配置的函数
 */
export function useEcharts(option) {
  const chartRef = ref(null)
  const readOption = () => (typeof option === 'function' ? option() : option.value)

  let instance = null
  let disposed = false
  const observer = new ResizeObserver(() => instance?.resize())

  onMounted(async () => {
    const dom = chartRef.value
    if (!dom) return
    instance = (await loadEcharts()).init(dom)
    // await 期间组件可能已经卸载（快速切页），此时不能再渲染，否则会留下无人 dispose 的实例
    if (disposed) {
      instance.dispose()
      instance = null
      return
    }
    instance.setOption(readOption(), { notMerge: true })
    observer.observe(dom)
  })

  // 传 Ref 才需要 watch；传函数时由调用方自己触发重绘
  if (typeof option !== 'function') {
    watch(option, (value) => instance?.setOption(value, { notMerge: true }), { deep: true })
  }

  onBeforeUnmount(() => {
    disposed = true
    observer.disconnect()
    instance?.dispose()
    instance = null
  })

  return { chartRef }
}
