<script setup>
import { computed, onMounted, ref } from 'vue'

import { poolApi } from '@/api'
import BarChart from '@/components/charts/BarChart.vue'
import PageCard from '@/components/PageCard.vue'

/** 利用率监控：柱状图对比各资源池 GPU / CPU 利用率 */
const points = ref([])
const loading = ref(false)

const xData = computed(() => points.value.map((item) => item.pool_name))
const series = computed(() => [
  { name: 'GPU 利用率(%)', data: points.value.map((item) => Number(item.gpu_usage_rate)) },
  { name: 'CPU 利用率(%)', data: points.value.map((item) => Number(item.cpu_usage_rate)) },
])

async function load() {
  loading.value = true
  try {
    points.value = await poolApi.utilization()
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="利用率监控" subtitle="柱状图：各资源池 GPU / CPU 利用率对比">
      <template #extra>
        <el-button @click="load">刷新</el-button>
      </template>
      <BarChart :x-data="xData" :series="series" y-name="%" :y-max="100" height="380px" />
    </PageCard>

    <PageCard title="明细" subtitle="GET /pools/utilization 只返回池名与两个利用率">
      <el-table :data="points" border stripe>
        <el-table-column prop="pool_id" label="池 ID" width="90" />
        <el-table-column prop="pool_name" label="池名称" min-width="180" />
        <el-table-column label="GPU 利用率" min-width="160">
          <template #default="{ row }">
            <el-progress :percentage="Number(row.gpu_usage_rate)" />
          </template>
        </el-table-column>
        <el-table-column label="CPU 利用率" min-width="160">
          <template #default="{ row }">
            <el-progress :percentage="Number(row.cpu_usage_rate)" status="success" />
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!points.length" description="暂无资源池数据" />
      <p class="utilization__note">
        总量与占用明细请看「资源池列表」：利用率接口是给图表用的窄口径，不返回 total/used 列。
      </p>
    </PageCard>
  </div>
</template>

<style scoped>
.utilization__note {
  margin: var(--acc-gap-sm) 0 0;
  font-size: 12px;
  color: var(--acc-text-secondary);
}
</style>
