<script setup>
import { computed, onMounted, ref } from 'vue'

import { DEVICE_STATUSES, DEVICE_STATUS_TAGS, deviceApi, labelOf } from '@/api'
import HeatmapChart from '@/components/charts/HeatmapChart.vue'
import PageCard from '@/components/PageCard.vue'

/**
 * 机柜视图：热力图展示「机柜 × 指标」的分布。
 * t_device（设计文档 4.2）没有实时负载列，实时读数在 t_device_metric 里
 * 且只能按设备逐台取；一屏机柜 × 3 指标若逐台请求就是 N+1，
 * 所以这里按配置量折算成 0-100 的相对值，保证图表可用可读。
 */
const METRICS = ['GPU 配置', 'CPU 核数', '内存容量']

const rackId = ref('R01')
const devices = ref([])
const loading = ref(false)

/** 机柜去重后作为横轴 */
const rackCodes = computed(() => [
  ...new Set(devices.value.map((item) => item.rack_id ?? rackId.value)),
])

/** 单台设备在某维度上的相对值（0-100） */
function weightOf(device, metricIndex, maxCpu, maxMem) {
  if (metricIndex === 0) return device.gpu_model ? 100 : 0
  if (metricIndex === 1) return Math.round((device.cpu_cores / maxCpu) * 100)
  return Math.round((device.memory_gb / maxMem) * 100)
}

const heatData = computed(() => {
  if (!devices.value.length) return []
  const maxCpu = Math.max(...devices.value.map((item) => item.cpu_cores), 1)
  const maxMem = Math.max(...devices.value.map((item) => item.memory_gb), 1)

  const rows = []
  rackCodes.value.forEach((rack, xIndex) => {
    const group = devices.value.filter((item) => (item.rack_id ?? rackId.value) === rack)
    METRICS.forEach((_, yIndex) => {
      // 同一机柜内取平均，避免出现「后一台覆盖前一台」的空格子
      const total = group.reduce((sum, item) => sum + weightOf(item, yIndex, maxCpu, maxMem), 0)
      rows.push([xIndex, yIndex, Math.round(total / group.length)])
    })
  })
  return rows
})

async function load() {
  loading.value = true
  try {
    devices.value = await deviceApi.rack(rackId.value)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="机柜负载分布" subtitle="热力图：机柜 × 配置相对占比">
      <template #extra>
        <el-input v-model="rackId" placeholder="机柜编号" style="width: 160px" @keyup.enter="load" />
        <el-button type="primary" style="margin-left: 8px" @click="load">查询</el-button>
      </template>

      <HeatmapChart :x-data="rackCodes" :y-data="METRICS" :data="heatData" height="360px" />
    </PageCard>

    <PageCard title="设备清单">
      <div class="rack">
        <div v-for="device in devices" :key="device.id" class="rack__slot">
          <p class="rack__code">{{ device.device_code }}</p>
          <p class="rack__meta">{{ device.gpu_model ?? device.model ?? '-' }}</p>
          <el-tag :type="DEVICE_STATUS_TAGS[device.status] ?? 'info'" size="small">
            {{ labelOf(DEVICE_STATUSES, device.status) }}
          </el-tag>
        </div>
        <el-empty v-if="!devices.length" description="该机柜暂无设备" />
      </div>
    </PageCard>
  </div>
</template>

<style scoped>
.rack {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
  gap: var(--acc-gap-base);
}

.rack__slot {
  padding: var(--acc-gap-base);
  background-color: var(--acc-bg-layout);
  border: 1px solid var(--acc-border-color);
  border-radius: var(--acc-radius-base);
}

.rack__code {
  margin: 0;
  font-weight: 600;
}

.rack__meta {
  margin: var(--acc-gap-xs) 0 var(--acc-gap-sm);
  font-size: 12px;
  color: var(--acc-text-secondary);
}
</style>
