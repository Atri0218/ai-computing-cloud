<script setup>
import { computed } from 'vue'

import { useEcharts } from '@/composables/useEcharts'

/**
 * 柱状图组件（设备/资源池利用率、任务吞吐）。
 * 支持多系列对比（如 GPU 与 CPU 并列），父组件传 series 数组即可。
 */
const props = defineProps({
  xData: { type: Array, required: true },
  // [{ name, data }]
  series: { type: Array, required: true },
  yName: { type: String, default: '' },
  // 百分比类图表传 100 锁死量程；能耗/吞吐这类量纲不定的必须留 auto，否则柱子上限被截
  yMax: { type: Number, default: undefined },
  height: { type: String, default: '100%' },
})

const option = computed(() => ({
  tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
  legend: { top: 0 },
  grid: { left: 8, right: 16, top: 32, bottom: 8, containLabel: true },
  xAxis: { type: 'category', data: props.xData },
  yAxis: {
    type: 'value',
    name: props.yName,
    max: props.yMax,
    splitLine: { lineStyle: { type: 'dashed' } },
  },
  series: props.series.map((item) => ({
    name: item.name,
    type: 'bar',
    data: item.data,
    barMaxWidth: 28,
    itemStyle: { borderRadius: [4, 4, 0, 0] },
  })),
}))

const { chartRef } = useEcharts(option)
</script>

<template>
  <div ref="chartRef" class="bar-chart" :style="{ height }" />
</template>

<style scoped>
.bar-chart {
  width: 100%;
  min-height: 260px;
}
</style>
