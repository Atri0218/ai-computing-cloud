<script setup>
import { computed } from 'vue'

import { useEcharts } from '@/composables/useEcharts'

/**
 * 热力图组件（机柜负载分布）。
 * 数据格式约定：[xIndex, yIndex, value]，与 ECharts heatmap 的 data 一致，
 * 父组件负责把业务对象拍平，组件保持"纯渲染"。
 */
const props = defineProps({
  // 横轴类目（如机柜编号）
  xData: { type: Array, required: true },
  // 纵轴类目（如 GPU/CPU/温度）
  yData: { type: Array, required: true },
  // [xIndex, yIndex, value]
  data: { type: Array, required: true },
  height: { type: String, default: '100%' },
})

const option = computed(() => ({
  tooltip: { position: 'top' },
  grid: { left: 8, right: 16, top: 24, bottom: 48, containLabel: true },
  xAxis: { type: 'category', data: props.xData, splitArea: { show: true } },
  yAxis: { type: 'category', data: props.yData, splitArea: { show: true } },
  visualMap: {
    min: 0,
    max: 100,
    calculable: true,
    orient: 'horizontal',
    left: 'center',
    bottom: 0,
    inRange: { color: ['#E6F4FF', '#1677FF', '#0958D9'] },
  },
  series: [
    {
      name: '负载',
      type: 'heatmap',
      data: props.data,
      label: { show: true, formatter: (params) => `${params.value[2]}%` },
      emphasis: { itemStyle: { shadowBlur: 8, shadowColor: 'rgba(0,0,0,0.3)' } },
    },
  ],
}))

const { chartRef } = useEcharts(option)
</script>

<template>
  <div ref="chartRef" class="heatmap-chart" :style="{ height }" />
</template>

<style scoped>
.heatmap-chart {
  width: 100%;
  min-height: 320px;
}
</style>
