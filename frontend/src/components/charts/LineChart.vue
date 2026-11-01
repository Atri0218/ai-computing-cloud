<script setup>
import { computed } from 'vue'

import { useEcharts } from '@/composables/useEcharts'

/**
 * 折线图组件（PUE 趋势、能耗趋势）。
 * 设计决策：option 由父组件以 ref 传入，组件只负责渲染与生命周期，
 * 这样"数据形状"与"图表外观"解耦，父页面可以自由拼装 series。
 */
const props = defineProps({
  // 分类轴数据（通常是日期）
  xData: { type: Array, required: true },
  // 系列名（图例显示）
  name: { type: String, required: true },
  // 系列数值，与 xData 等长
  data: { type: Array, required: true },
  yName: { type: String, default: '' },
  height: { type: String, default: '100%' },
})

const option = computed(() => ({
  tooltip: { trigger: 'axis' },
  legend: { data: [props.name], top: 0 },
  grid: { left: 8, right: 16, top: 32, bottom: 8, containLabel: true },
  xAxis: { type: 'category', data: props.xData, boundaryGap: false },
  yAxis: { type: 'value', name: props.yName, splitLine: { lineStyle: { type: 'dashed' } } },
  series: [
    {
      name: props.name,
      type: 'line',
      data: props.data,
      smooth: true,
      showSymbol: false,
      areaStyle: { opacity: 0.15 },
      lineStyle: { width: 2 },
      itemStyle: { color: '#1677FF' },
    },
  ],
}))

const { chartRef } = useEcharts(option)
</script>

<template>
  <div ref="chartRef" class="line-chart" :style="{ height }" />
</template>

<style scoped>
.line-chart {
  width: 100%;
  min-height: 240px;
}
</style>
